"""Reconcile a live editor after an outage, concurrent edits and a lost acknowledgement."""
import argparse
from contextlib import contextmanager
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import subprocess

from api_matrix import SLUG, audit, send
from auth_support import Client, call as request
from check_shell import Observe, TRACE, held, run
from check_workspace import PROFILES, ROOT
import boundaries


class Disconnect(Observe):
    """Compare only the operation and body. Never retain authentication headers."""
    def relay(self, data=None):
        if self.command == "PUT" and self.path.partition("?")[0] == SLUG:
            assert self.headers.get("Idempotency-Key")
            self.server.edits.append((self.headers["Article-Version"], sha256(
                self.headers["Idempotency-Key"].encode() + b"\0" + data).digest()))
        super().relay(data)

    def forward_response(self, status, headers, raw):
        if self.path == SLUG + "/edit":
            self.server.read_codes.append(status)
        if self.command == "PUT" and self.path.partition("?")[0] == SLUG:
            self.server.statuses.append(status)
            if self.server.lose:
                self.server.lose = False
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                return
        super().forward_response(status, headers, raw)


@contextmanager
def unavailable(db):
    # database() built this cluster with a private socket. Neither the gateway
    # nor Native is restarted, so stale connections must recover in place.
    folder = Path(db.env["PGHOST"])
    data = folder / "data"
    assert data.samefile(db.sql("SHOW data_directory"))
    assert db.sql("SHOW listen_addresses") == ""
    control = ["pg_ctl", "-D", data, "-w"]
    subprocess.run([*control, "-m", "fast", "stop"], env=db.env, check=True)
    try:
        yield
    finally:
        subprocess.run([*control, "-l", folder / "server.log", "start"], env=db.env, check=True)


def recovery(web, db, ev, call, until, capture, *, fail_latest):
    def wait(expr):
        try:
            until(lambda: ev("Boolean(" + expr + ")"), 9)
        except AssertionError:
            print("Timeout", expr, web.traffic[-5:], web.statuses, flush=True)
            raise

    def idle():
        wait("document.querySelector('footer') && !document.querySelector('#busy')")
        assert ev("audit.errors===0 && audit.late===0")

    def click(css):
        node = "document.querySelector(" + json.dumps(css) + ")"
        wait(node + " && !" + node + ".disabled")
        ev(node + ".click()")

    def enter(path):
        loads = ev("Number(sessionStorage.loads||0)")
        call("Page.navigate", url=web.origin + "/ja" + path)
        wait(f"Number(sessionStorage.loads)>{loads} && document.querySelector('footer')")
        idle()

    def login(who):
        call("Page.navigate", url=web.origin + "/api/auth/login/google")
        click("#" + who)
        wait("document.querySelector('.session-name')?.textContent==='local_" + who + "'")
        idle()

    def title(value):
        ev("(()=>{const n=document.querySelector('#editTitle');n.value=" + json.dumps(value) +
           ";n.dispatchEvent(new Event('input',{bubbles:true}))})()")

    def check(version, name, *, rendered=True):
        api = send(owner, 200, "GET", SLUG + "/edit")
        assert api["version"] == version and api["article"]["title"] == name
        assert db.sql('SELECT version,title FROM realworld."Article"') == f"{version}|{name}"
        assert db.sql('SELECT count(*) FROM realworld."IdempotencyRecord"') == str(version-1)
        assert db.sql("SELECT count(*) FROM realworld.actions WHERE event='Article UPDATE'") == str(version-1)
        if rendered:
            idle()
            assert ev("document.querySelector('.version')?.innerText.endsWith(" + json.dumps(str(version)) + ")")
            assert ev("document.querySelector('.edit h2')?.innerText") == name

    def reconnect():
        # After a restart the next read can encounter a stale pooled connection.
        # Use the visible retry action, never a programmatic write.
        click("#recheck")
        idle()
        for _ in range(4):
            if ev("!!document.querySelector('.edit h2')"):
                return
            if ev("!!document.querySelector('app-edit-article .error')"):
                assert web.read_codes[-1] == 503, web.read_codes
                click("app-edit-article button")
            else:
                assert ev("!!document.querySelector('app-protected .error')")
                click("#recheck")
            idle()
        raise AssertionError(("no recovery", web.read_codes))

    web.read_codes = []
    web.edits, web.statuses, web.lose = [], [], False
    call("Page.addScriptToEvaluateOnNewDocument", source=TRACE)
    audit(db.sql)
    owner = Client(web.server_port).login("peer")
    other = Client(web.server_port).login()
    send(other, 403, "GET", SLUG + "/edit")
    send(other, 403, "PUT", SLUG, {"article": {"title": "denied"}}, "denied", 1)
    # API traffic goes through the same site. Count the UI separately below.
    assert web.statuses == [403]
    web.edits.clear()
    web.statuses.clear()
    login("writer")
    enter("/editor/first")
    wait("document.body.innerText.includes('403')")
    assert not ev("!!document.querySelector('#editTitle')")
    check(1, "First", rendered=False)
    login("peer")
    enter("/editor/first")
    check(1, "First")
    with unavailable(db):
        assert owner.request("/api/auth/check-session", 503)["errorCode"] == "RESULT_UNKNOWN"
        click("#recheck")
        wait("document.body.innerText.includes('データを確認できませんでした')")
        idle()
        assert not ev("!!document.querySelector('#editTitle,.session-name')")
    reconnect()
    check(1, "First")
    assert not web.edits
    print("403 denied, DB stopped: 503, protected UI cleared, same processes reconnected at v1, zero writes")

    # Commit another writer between the browser preflight and its PUT.
    title("保持する下書き")
    owner.port = web.api
    with held(web, "/api/auth/me") as verified:
        click(".edit .submit")
        assert verified.wait(6)
        # The write pool can still hold a pre-restart connection. A 503
        # requires a new GET and an explicit decision with the same key.
        patch = {"article": {"title": "先行更新"}}
        headers = owner.headers(articles=True)
        headers.update({"Content-Type": "application/json", "Article-Version": "1", "Idempotency-Key": "other"})
        status, _, raw = request(owner.port, "PUT", SLUG, headers, json.dumps(patch).encode())
        if status == 503:
            assert json.loads(raw)["errorCode"] == "RESULT_UNKNOWN"
            check(1, "First", rendered=False)
            send(owner, 200, "PUT", SLUG, patch, "other", 1)
            print("stale writer 503, GET v1, explicit same-key PUT")
        else:
            assert status == 200 and json.loads(raw)["version"] == 2
    wait("document.body.innerText.includes('HTTP 409')")
    assert ev("document.querySelector('#editTitle').value==='保持する下書き'")
    assert not ev("!!document.querySelector('.edit .submit,.edit .retry')")
    click(".edit .latest")
    wait("document.querySelector('.edit h2')?.innerText==='先行更新'")
    check(2, "先行更新")
    assert web.statuses == [409]
    print("v1 conflict, 409, retained draft, GET v2; one update and record")

    reads = web.traffic.count(("GET", SLUG))
    web.lose = True
    click(".edit .submit")
    wait("document.querySelector('.edit .retry')")
    idle()
    assert web.statuses == [409, 200] and not web.lose
    assert web.traffic.count(("GET", SLUG)) == reads + 1
    check(3, "保持する下書き", rendered=False)
    send(owner, 200, "PUT", SLUG, {"article": {"title": "後続更新"}}, "later", 3)
    with unavailable(db):
        click("#recheck")
        wait("document.body.innerText.includes('データを確認できませんでした')")
        idle()
    reconnect()
    wait("document.querySelector('.edit .retry')")
    check(4, "後続更新")
    assert len(web.edits) == 2
    print("lost v3 acknowledgement, one GET, concurrent v4, DB restart, restored v4; no automatic retry")

    login("writer")
    enter("/manage")
    wait("document.querySelector('#editSlug')")
    idle()
    assert not ev("!!document.querySelector('.edit .retry,.edit .discard')"), "other viewer sees pending edit"
    login("peer")
    enter("/editor/first")
    check(4, "後続更新")
    assert len(web.edits) == 2
    title("別の入力")
    if fail_latest:
        # Distinguish a failed *read* after the acknowledgement from an
        # unknown write. Only the former should be repeated here.
        web.faults[SLUG + "/edit"] = (503, b'{"errorCode":"RESULT_UNKNOWN","message":""}')
    reads = web.traffic.count(("GET", SLUG + "/edit"))
    click(".edit .retry")
    until(lambda: len(web.statuses) == 3, 7)
    idle()
    if web.statuses[-1] == 503:
        assert web.edits[-1] == web.edits[-2]
        check(4, "後続更新")
        assert ev("!!document.querySelector('.edit .retry')")
        click(".edit .retry")
        print("stale writer 503 after replay, GET v4, repeated manual confirmation")
    if fail_latest:
        wait("document.querySelector('app-edit-article .error')")
        idle()
        assert not web.faults and web.traffic.count(("GET", SLUG + "/edit")) == reads + 1
        assert not ev("document.querySelector('.retry,.edit .submit,.edit .remove,.version')")
        assert not ev("Object.keys(sessionStorage).some(k=>k.startsWith('rw.edit.'))")
        reads += 1
        click("app-edit-article button")
        print("acknowledged PUT, edit GET 503, manual GET only, no pending write")
    wait("!document.querySelector('.edit .retry') && document.querySelector('.edit .submit')")
    idle()
    assert web.statuses in ([409, 200, 200], [409, 200, 503, 200])
    assert web.edits[-1] == web.edits[-2] and web.edits[-1][0] == "2"
    assert web.traffic.count(("GET", SLUG + "/edit")) == reads + 1
    assert not ev("Object.keys(sessionStorage).some(k=>k.startsWith('rw.edit.'))")
    assert ev("document.querySelector('#editTitle').value==='別の入力'")
    check(4, "後続更新")
    assert db.sql("""SELECT count(*) FROM realworld."IdempotencyRecord"
                     WHERE "responseVersion"=1 AND "responseBody"::json->>'version'='3'""") == "1"
    print("actor isolated, explicit same v2 PUT replay acknowledged v3, latest GET v4, 3 updates, 3 records")

    attempts = len(web.edits)
    db.sql('UPDATE realworld."RefreshToken" SET "expiresAt"=now() - interval \'1 day\'')
    click("#recheck")
    wait("document.body.innerText.includes('401')")
    idle()
    send(owner, 401, "GET", SLUG + "/edit")
    assert not ev("!!document.querySelector('#editTitle,.retry,.session-name')")
    assert len(web.edits) == len(web.statuses) == attempts and not web.timeouts
    assert send(other, 200, "GET", SLUG)["version"] == 4
    assert db.sql('SELECT version FROM realworld."Article"') == "4"
    print("edit GET statuses", web.read_codes)
    print("expired, 401, protected UI cleared, public version 4 unchanged, no retry")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--quick", action="store_true")
    options = parser.parse_args()
    options.screenshots = None
    boundaries.check(ROOT)
    for profile in PROFILES:
        run(profile, options, partial(recovery, fail_latest=profile == "release"), "recovery", handler=Disconnect)
        if options.quick:
            break
