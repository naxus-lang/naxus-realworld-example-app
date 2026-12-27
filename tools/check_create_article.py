"""POST /api/articles with the pinned 2a8ad33 responses, real Native, and an isolated browser."""
import argparse
from copy import deepcopy
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import runpy
import socket
import sys
from tempfile import TemporaryDirectory

import boundaries
from check_tags import Delay, MIME, hold, observe_abort
from check_workspace import PROFILES, ROOT, build, copy_transport_fixture
from tags_server import Gateway, gateway, native

POST = "/api/articles"
SESSION = "/api/auth/check-session"
REFERENCE = json.loads((ROOT / "tools/fixtures/article-create.json").read_text())
DRAFT = {k: REFERENCE["create"]["response"]["article"][k] for k in ("title", "description", "body", "tagList")}


def wire(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def fetch(port, method, path, data=None, headers=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        conn.request(method, path, data, headers or {})
        response = conn.getresponse()
        return response.status, response.getheaders(), response.read()
    finally:
        conn.close()


CALLBACK = "/api/auth/callback?code=local"


def session(port):
    # Start from an explicit local login. Only copy cookies scoped to articles.
    status, headers, raw = fetch(port, "GET", CALLBACK)
    assert status == 302 and dict(headers)["Location"] == "/" and not raw
    lines = [v.split("; ") for k, v in headers if k.lower() == "set-cookie"]
    cookies = dict(line[0].split("=", 1) for line in lines if "Path=/" in line)
    assert len(lines) == 4 and set(cookies) == {"XSRF-TOKEN", "csrf-session-id", "access-token"}
    for pair, *attrs in lines:
        assert "SameSite=Lax" in attrs
        assert ("HttpOnly" in attrs) == (not pair.startswith("XSRF-TOKEN="))
    return cookies


def prepare_editor(ev, until):
    # Exercise XSRF bootstrap independently of how the writer signed in.
    until(lambda: ev("document.querySelector('.session-name')?.textContent === 'local_writer'"))
    ev("document.cookie='XSRF-TOKEN=; Max-Age=0; Path=/'")


def native_cases(port, profile):
    jar = session(port)
    count = 0

    def send(payload, expected, *, mime=MIME, omit=None, token=jar["XSRF-TOKEN"], extra="", path=None):
        nonlocal count
        data = payload if isinstance(payload, bytes) else wire(payload)
        headers = {"Cookie": "; ".join(k + "=" + v for k, v in jar.items() if k != omit) + extra}
        if mime is not None:
            headers["Content-Type"] = mime
        if token is not None:
            headers["X-Xsrf-Token"] = token
        status, fields, raw = fetch(port, "POST", POST, data, headers)
        assert status == expected and dict(fields)["Content-Type"].split(";")[0] == "application/json", (count, status)
        result = json.loads(raw)
        if not data and status == 400:
            assert result["message"] == "Missing body"
        if status == 201:
            assert set(result) == {"article"} and result["article"]["slug"]
            assert sum(k.lower() == "set-cookie" for k, _ in fields) == 1
        elif status == 422:
            assert result["errorCode"] == "VALIDATION_ERROR" and result["errors"]
            if path:
                assert result["errors"][0]["field"] == path, (path, result)
        else:
            assert isinstance(result["errorCode"], str) and result["message"]
        count += 1
        return result

    for case in ("create", "no-tags", "null-tags"):
        article = deepcopy(DRAFT)
        if case != "create":
            article = {"title": "No tags" if case == "no-tags" else "Null tags", "description": "d", "body": "b"}
            if case == "null-tags":
                article["tagList"] = None
        result = send({"article": dict(article, ignored=True), "unused": 17}, 201)
        # Fixed fixture identity differs from the generated public ID and dates only.
        result["article"].update(slug=":slug", createdAt=":date", updatedAt=":date")
        assert result == REFERENCE[case]["response"] and REFERENCE[case]["status"] == 201
    good = {"article": DRAFT}
    for tags in [[], ["", "a", "a", "𠮷"], ["a"] * 512]:
        article = dict(DRAFT, tagList=tags)
        assert send({"article": article}, 201, mime="Application/JSON; charset=\"UTF-8\"")["article"]["tagList"] == tags
    escaped = json.dumps({"article": dict(DRAFT, title="𠮷")}).encode()
    assert send(escaped, 201)["article"]["title"] == "𠮷"
    for key in ("title", "description", "body"):
        partial = dict(DRAFT)
        del partial[key]
        send({"article": partial}, 422, path="article." + key)
        for value in (None, False, 4, "", [], {}):
            send({"article": dict(DRAFT, **{key: value})}, 422, path="article." + key)
    for value in ({}, {"title": "x"}, {"article": None}, {"article": []}, [], None, {"article": True}):
        send(value, 422, path="article")
    for tags in (1, "wrong", {}, [None, "a"], ["a", False, "b"], ["a", 8], [["a"]]):
        send({"article": dict(DRAFT, tagList=tags)}, 422, path="article.tagList")
    errors = send({"article": {"title": "", "description": "", "body": ""}}, 422)["errors"]
    assert [r["code"] for r in errors] == ["TITLE_REQUIRED", "DESCRIPTION_REQUIRED", "BODY_REQUIRED"]
    for raw in (b'', b' ', b'{"article":', b'{}suffix', b'{"article":{},"article":{}}',
                br'{"article":{"title":1,"\u0074itle":"x"}}', b'{"article":{"body":"a\nb"}}',
                b'{"article":{"title":"\xff"}}', b'{}\x00', br'{"article":{"title":"\ud800"}}',
                br'{"article":{"title":"\u0000"}}', b'[' * 33 + b']' * 33):
        send(raw, 400)
    for mime in (None, "text/plain", "application/jsonp", "application/json; charset=latin1"):
        send(good, 415, mime=mime)
    exact = wire(good).ljust(102400, b" ")
    send(exact, 201)
    send(exact + b" ", 413)
    for key in ("csrf-session-id", "XSRF-TOKEN"):
        send(good, 403, omit=key)
    for token in (None, "", "invalid"):
        send(good, 403, token=token)
    send(good, 403, extra="; XSRF-TOKEN=" + jar["XSRF-TOKEN"])
    assert send(good, 401, omit="access-token") == REFERENCE["anonymous"]["response"]
    for key in ("Cookie", "X-Xsrf-Token", "Content-Type"):
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.putrequest("POST", POST)
            conn.putheader(key, "a")
            conn.putheader(key.lower(), "b")
            conn.putheader("Content-Length", "0")
            conn.endheaders()
            assert conn.getresponse().status == 400
        finally:
            conn.close()
    send(good, 201)
    print(profile, count, "Native POST cases, 3 duplicate header rejections and session initialization OK", flush=True)


class CreationGateway(Gateway):
    def relay(self, data=None):
        if self.command == "POST":
            assert self.headers.get("Content-Type") == "application/json"
            assert self.headers.get("Accept") == "application/json"
            assert self.headers.get("X-Xsrf-Token")
            assert "access-token=" in self.headers.get("Cookie", "")
            self.server.sent.append(json.loads(data))
        else:
            self.server.bootstrap += 1
            assert not self.headers.get("X-Xsrf-Token")
        return super().relay(data)

    def forward_response(self, status, headers, raw):
        if self.command == "GET":
            if self.server.init_fault:
                return self.server.init_fault.reply(self)
            return super().forward_response(status, headers, raw)
        self.server.accepted.append(status)
        fault = self.server.fault
        if fault is None:
            return super().forward_response(status, headers, raw)
        if isinstance(fault, Delay):
            return fault.reply(self)
        if fault == "disconnect":
            return self.connection.shutdown(socket.SHUT_RDWR)
        if fault == "redirect":
            return super().forward_response(307, [("Location", "/unexpected")], b"")
        self.reply(*fault)

    def do_POST(self):
        if self.path != POST:
            self.server.followed += 1
        super().do_POST()


def malformed(base=REFERENCE["create"]["response"]):
    for level in ["root", "article", "author"]:
        def target(v):
            if level == "root":
                return v
            return v["article"] if level == "article" else v["article"]["author"]
        for key in target(base):
            v = deepcopy(base)
            del target(v)[key]
            yield wire(v)
            v = deepcopy(base)
            target(v)[key] = {}
            yield wire(v)
        v = deepcopy(base)
        target(v)["extra"] = True
        yield wire(v)
    for key, invalid in [("slug", ""), ("author", None), ("title", None), ("tagList", [None]),
                         ("tagList", ["a", False]), ("favoritesCount", -1), ("favoritesCount", 2**63)]:
        v = deepcopy(base)
        v["article"][key] = invalid
        yield wire(v)
    yield wire(base).replace(b'"title":', b'"title":"other","title":')
    yield b'{"article":'
    yield b""


def browser(root, profile, port, tab, until, chrome):
    with gateway(root, profile, port, CreationGateway) as web:
        web.fault, web.init_fault = None, None
        web.sent, web.accepted, web.followed, web.bootstrap = [], [], 0, 0
        with tab(chrome, root / "chrome", web.origin + CALLBACK) as ev:
            def wait(condition, seconds=8):
                try:
                    until(lambda: ev("Boolean(" + condition + ")"), seconds)
                except AssertionError:
                    print(profile, condition, ev("document.body.innerText"), flush=True)
                    raise

            def click(label):
                ev(f"[...document.querySelectorAll('button')].find(b=>b.textContent==={json.dumps(label)}).click()")

            def change(key, value):
                ev(f"""(()=>{{const el=document.getElementById({json.dumps(key)});
                    el.value={json.dumps(value)}; el.dispatchEvent(new Event('input',{{bubbles:true}}))}})()""")

            def complete():
                wait("document.querySelector('.editor .submit')")
                return ev("document.querySelector('.editor [role=status]').textContent")

            def submit():
                count = len(web.sent)
                click("記事を送信")
                until(lambda: len(web.sent) > count)
                result = complete()
                assert len(web.sent) == count + 1
                return result

            def settle():
                ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
                wait("window.settled")

            def shown():
                return ev("document.querySelector('.editor article')?.innerText")

            wait("document.querySelectorAll('app-tags li').length===3")
            prepare_editor(ev, until)
            web.bootstrap = 0
            click("記事を書く")
            wait("document.querySelector('#title')")
            observe_abort(ev)
            for key in ("title", "description", "body"):
                change(key, DRAFT[key])
            for tag in DRAFT["tagList"]:
                change("newTag", tag)
                click("タグを追加")
            # A cancelled initialization must never enqueue a POST.
            web.init_fault = Delay(False, b"{}")
            click("記事を送信")
            assert web.init_fault.started.wait(5)
            click("送信取消")
            wait("aborts===1")
            web.init_fault.finish.set()
            assert web.init_fault.done.wait(5)
            web.init_fault = None
            settle()
            assert not web.sent and "準備を取り消し" in complete()
            assert submit().startswith("HTTP 201 ")
            assert web.bootstrap == 2 and web.sent == [{"article": DRAFT}] and web.accepted == [201]
            assert ev("document.cookie.split('; ').map(x=>x.split('=')[0])") == ["XSRF-TOKEN"]
            assert ev("document.querySelector('.editor .body').textContent") == DRAFT["body"]
            assert ev("document.querySelector('.editor .tags').textContent") == "a · b · a"
            old = shown()
            change("title", "")
            assert submit().startswith("HTTP 422 ")
            assert "TITLE_REQUIRED" in ev("document.querySelector('.editor .issue').textContent")
            assert shown() == old
            change("title", "次の題")
            click("タグをクリア")
            for case in ("missing-fields", "null-root", "wrong-tag", "broken", "anonymous",
                         "forbidden", "no-xsrf", "unwrapped", "plain", "no-content-type", "large", "empty"):
                pinned = REFERENCE[case]
                web.fault = (pinned["status"], MIME, wire(pinned["response"]))
                message = submit()
                assert message.startswith("HTTP " + str(pinned["status"]) + " ") and "応答形式" not in message
                assert shown() == old
            invalid = list(malformed())
            for data in invalid:
                web.fault = 201, MIME, data
                assert "応答形式" in submit() and shown() == old
            for fault in [(200, MIME, wire(REFERENCE["create"]["response"])), (204, MIME, b""),
                          (201, "text/plain", b"{}"), (422, MIME, b"{}"), (500, MIME, b"{")]:
                web.fault = fault
                assert "応答形式" in submit() and shown() == old
            for fault in ["redirect", "disconnect"]:
                web.fault = fault
                assert "結果は未確認" in submit() and shown() == old
            assert web.followed == 0 and web.bootstrap == 2
            web.fault = None
            print(profile, "Chrome session, POST, 422, 12 pinned errors,", len(invalid),
                  "invalid 201s, 5 format/status errors, redirect and disconnect OK", flush=True)

            late = wire(REFERENCE["create"]["response"]).replace(b"Transport", b"STALE")
            for aborts, partial in [(2, False), (3, True)]:
                count = len(web.sent)
                with hold(web, partial, late, 201) as delay:
                    click("記事を送信")
                    assert delay.started.wait(5) and web.accepted[-1] == 201
                    if partial:
                        wait("window.reading")
                    ev("""(()=>{const b=[...document.querySelectorAll('button')].find(b=>b.textContent==='送信取消');
                       b.click(); b.click()})()""")
                    wait(f"aborts==={aborts}")
                    assert "結果は未確認" in complete()
                settle()
                assert len(web.sent) == count + 1 and shown() == old and "結果は未確認" in complete()

            with hold(web, True, late, 201) as delay:
                click("記事を送信")
                assert delay.started.wait(5)
                wait("window.reading")
                click("一覧に戻る")
                wait("!document.querySelector('app-create-article') && aborts===4")
            settle()
            assert not shown()
            until(lambda: ev("!!document.querySelector('.session-name')"))
            assert web.bootstrap == 3
            click("記事を書く")
            wait("document.querySelector('#title')")
            for key in ("title", "description", "body"):
                change(key, DRAFT[key])
            count = len(web.sent)
            with hold(web, True, late, 201) as delay:
                click("記事を送信")
                assert delay.started.wait(5)
                wait("window.reading")
                wait("aborts===5", 20)
                assert "結果は未確認" in complete()
            settle()
            assert not shown() and len(web.sent) == count + 1
            assert submit().startswith("HTTP 201 ") and "Transport" in shown()
            assert web.sent[-1]["article"]["tagList"] == []
            assert len(web.sent) == len(web.accepted) and web.bootstrap == 3
            print(profile, "bootstrap, before headers, body, repeated cancellation, disposal, timeout, no replay, recovery OK", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT.parent / "naxus/compiler")
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--native-only", action="store_true")
    args = parser.parse_args()
    bootstrap = args.compiler.resolve() / "scripts/bootstrap"
    sys.path.insert(0, str(bootstrap))
    dev = runpy.run_path(str(bootstrap / "test-dev.py"))
    boundaries.check(ROOT)
    for profile in PROFILES:
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            copy_transport_fixture(root)
            if not args.native_only:
                build(root, "client", profile)
            with native(root, profile) as port:
                native_cases(port, profile)
                if not args.native_only:
                    browser(root, profile, port, dev["tab"], dev["until"], args.chrome)


if __name__ == "__main__":
    main()
