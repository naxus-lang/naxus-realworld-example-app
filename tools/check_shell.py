"""M27.7. Exercise the shipped Web entry in Chrome with a disposable DB and issuer."""
import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time

from article_db import COMPILER, database
from auth_support import authenticated, issuer
from check_article_replay import workers
from check_workspace import ROOT, PROFILES, build, copy_workspace
from tags_server import Gateway, gateway, get
import boundaries


class Pause:
    def __init__(self):
        self.started, self.release, self.finished = Event(), Event(), Event()


class Observe(Gateway):
    def observe_initial(self, paths):
        self.server.initial.extend(paths)

    def reply(self, status, mime, data):
        if mime.startswith("text/html") and self.server.damage:
            data = self.server.damage(data)
        super().reply(status, mime, data)

    def do_GET(self):
        if self.path == "/en/main.mjs":
            return self.respond(200, "text/javascript; charset=utf-8", self.server.english.script)
        if self.path == "/ja/main.mjs":
            return self.respond(200, "text/javascript; charset=utf-8", self.server.script)
        if self.path == "/api/tags":
            self.server.traffic.append(("GET", self.path))
            return self.respond(*get(self.server.api, self.path))
        super().do_GET()

    def relay(self, data=None):
        path = self.path.partition("?")[0]
        self.server.traffic.append((self.command, path))
        if path in self.server.faults:
            status, raw = self.server.faults.pop(path)
            return self.reply(status, "application/json", raw)
        return super().relay(data)

    def respond(self, status, mime, raw):
        self.forward_response(status, [("Content-Type", mime)], raw)

    def forward_response(self, status, headers, raw):
        key = (self.command, self.path.partition("?")[0])
        pause = self.server.pause.pop(key, None)
        try:
            if pause:
                pause.started.set()
                if not pause.release.wait(15):
                    self.server.timeouts += 1
                    return
            super().forward_response(status, headers, raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if pause:
                pause.finished.set()


@contextmanager
def held(web, path, method="GET"):
    pause = Pause()
    key = method, path
    web.pause[key] = pause
    try:
        yield pause.started
        assert pause.started.is_set(), key
    finally:
        web.pause.pop(key, None)
        pause.release.set()
        if pause.started.is_set():
            assert pause.finished.wait(5)


# The existing SDK hook reports ownership without needing generated symbol names.
# Keep only counts. No bodies, credentials, URLs with queries, or user input.
TRACE = """
window.audit = {active:0,sub:0,off:0,late:0,aborts:0,errors:0}
const hook = () => {}
hook.state = (phase, token) => {
  if (phase === "store") return {}
  if (phase === "subscribe") { audit.sub++;audit.active++;return {live:true} }
  if (phase === "unsubscribe") { audit.off++;audit.active--;token.live=false }
  if (phase === "notify" && !token.live) audit.late++
}
window[Symbol.for("naxus.components")] = hook
window.addEventListener('error', () => audit.errors++)
window.addEventListener('unhandledrejection', () => audit.errors++)
const send = window.fetch
window.fetch = (url, opts) => {
  opts?.signal?.addEventListener("abort", () => audit.aborts++, {once:true})
  return send(url,opts)
}
"""


def exercises(web, db, ev, call, until, capture):
    def wait(expr):
        try:
            until(lambda: ev("Boolean(" + expr + ")"), 7)
        except AssertionError:
            print("Timeout", expr, ev("window.audit"), ev("document.querySelector('#busy')?.textContent || '-'"),
                  web.traffic[-6:], flush=True)
            raise

    def see(text):
        wait("document.body?.innerText.includes(" + json.dumps(text) + ")")

    def select(css):
        return "document.querySelector(" + json.dumps(css) + ")"

    def click(css):
        wait(select(css))
        ev(select(css) + ".click()")

    def route(path):
        wait("location.pathname===" + json.dumps("/ja" + ("" if path == "/" else path)))

    def idle():
        wait("document.querySelector('footer') && !document.querySelector('#busy')")
        assert ev("audit.errors===0 && audit.late===0"), ev("audit")

    def direct(path):
        loads = ev("Number(sessionStorage.loads||0)")
        call("Page.navigate", url=web.origin + "/ja" + ("" if path == "/" else path))
        wait(f"Number(sessionStorage.loads)>{loads} && document.querySelector('footer')")
        idle()

    def snapshot(name):
        if capture:
            png = call("Page.captureScreenshot", format="png")["result"]["data"]
            (capture / (name + ".png")).write_bytes(base64.b64decode(png))

    def count(method, path):
        return web.traffic.count((method, path))

    def session(name):
        wait("document.querySelector('.session-name')?.textContent===" + json.dumps(name))
        idle()

    def input_value(field, value):
        ev("(()=>{const n=" + select(field) + ";n.value=" + json.dumps(value) +
           ";n.dispatchEvent(new Event('input',{bubbles:true}))})()")

    call("Emulation.setDeviceMetricsOverride", width=1140, height=850, deviceScaleFactor=1, mobile=False)
    call("Page.addScriptToEvaluateOnNewDocument", source=TRACE)
    wait("document.querySelector('.article-link') && !document.querySelector('#busy')")
    with held(web, "/api/articles") as articles, held(web, "/api/tags") as tags:
        # Missing state exercises a fresh mount and both real browser GETs.
        web.damage = lambda h: h.replace(b'id="rw-seed"', b'id="removed"')
        call("Page.navigate", url=web.origin + "/ja?case=overlap")
        assert articles.wait(6) and tags.wait(6)
        web.damage = None
        assert ev("document.querySelector('#app').dataset.start") == "recovered"
        see("未ログイン")
        see("通信中　2 件")
        click(".heading button")
        see("通信中　1 件")
        wait("audit.aborts===1")
        click("footer a[href='/ja/privacy-policy']")
        route("/privacy-policy")
        wait("audit.aborts===2")
        idle()
    baseline = ev("audit.active")
    assert baseline == 4
    assert not ev("!!document.querySelector('article,.feed,#busy')")
    print("parallel 2 -> 1 -> 0, two aborts, discarded late responses, shell subscriptions", baseline, flush=True)
    ev("history.back()")
    route("/")
    wait("location.search==='?case=overlap' && document.querySelector('.article-link')")
    idle()
    snapshot("home")
    loads = ev("sessionStorage.loads")
    for i in range(3):
        click(".article-link")
        route("/article/first")
        see("本文")
        idle()
        assert ev("audit.active") == baseline + 6, ev("audit")
        ev("history.back()")
        route("/")
        wait("document.querySelector('.article-link')")
        idle()
        assert ev("audit.active") == baseline + 5, ev("audit")
        ev("history.forward()")
        route("/article/first")
        see("本文")
        click(".brand")
        route("/")
        idle()
    assert ev("sessionStorage.loads") == loads
    assert ev("audit.active") == baseline + 5, ev("audit")
    click("footer a[href='/ja/privacy-policy']")
    idle()
    assert ev("audit.active") == baseline
    ev("history.back()")
    wait("document.querySelector('.article-link')")
    idle()
    totals = ev("audit")
    assert totals["off"] >= 6 and totals["sub"] - totals["off"] == baseline + 5
    print("history 3 cycles, no document reload", totals, flush=True)

    click(".author")
    route("/profile/local_peer")
    wait("document.querySelector('.reader h1')?.textContent==='local_peer'")
    idle()
    click(".brand")
    with held(web, "/api/articles/first") as delayed:
        click(".article-link")
        assert delayed.wait(6)
        aborts = ev("audit.aborts")
        click(".brand")
        wait("document.querySelector('.article-link')")
        idle()
        assert ev("audit.aborts") == aborts + 1
        assert ev("audit.active") == baseline + 5, ev("audit")
    reads = count("GET", "/api/articles/first")
    click("#recheck")
    see("未ログイン")
    idle()
    assert reads == count("GET", "/api/articles/first")
    assert not ev("!!document.querySelector('.reader')")
    print("aborted detail, no re-fetch or delivery after unsubscribe", flush=True)

    for path, expected in (("/editor",401), ("/editor/first",401), ("/settings",401),
                           ("/error/401",401), ("/error/403",403), ("/error/404",404),
                           ("/profile/nobody",404), ("/article/missing",404),
                           ("/not-a-route",404), ("/article/a%2Fb",404), ("/article/%ZZ",404)):
        direct(path)
        route(path)
        see(str(expected))
        assert not ev("!!document.querySelector('.editor')")
    assert count("GET", "/api/articles/first/edit") == 0
    assert get(web.server_port, "/api/no-such-route")[0] == 404
    web.faults["/api/auth/check-session"] = (503, b"{}")
    direct("/settings")
    see("データを確認できませんでした")
    click("#recheck")
    see("401")
    web.faults["/api/articles/first"] = (200, b'{"unexpected":"do not render"}')
    web.damage = lambda h: h.replace(b'data-state="', b'data-state="!')
    direct("/article/first?source=direct#read")
    web.damage = None
    see("データを確認できませんでした")
    assert not ev("document.body.innerText.includes('do not render')")
    click("app-reader button")
    see("本文")
    idle()
    assert ev("location.search==='?source=direct' && location.hash==='#read'")
    print("11 deep links, guarded before render, no API fallback, unknown session, malformed detail and retry", flush=True)

    direct("/login?error=arbitrary")
    see("ログインは完了しませんでした")
    assert not ev("document.body.innerText.includes('arbitrary')")
    click(".login .primary")
    click("#writer")
    session("local_writer")
    click(".session-name")
    route("/profile/local_writer")
    see("日本語")
    idle()
    with held(web, "/api/auth/me") as checking:
        click("a[href='/ja/settings']")
        route("/settings")
        assert checking.wait(6)
        assert not ev("document.querySelector('main').innerText.includes('local_writer')")
        click(".brand")
        route("/")
        idle()
    assert not ev("!!document.querySelector('app-protected')")
    click("a[href='/ja/settings']")
    route("/settings")
    see("ログイン中のアカウント")
    idle()
    snapshot("settings")
    direct("/login")
    route("/")
    session("local_writer")
    direct("/editor/first")
    see("403")
    snapshot("forbidden")
    db.sql("""UPDATE realworld."Article" SET "userId"=1 WHERE slug='first'""")
    click("app-edit-article button")
    see("最新版を取得しました")
    assert ev("document.querySelector('.version')?.textContent.endsWith('1')")
    db.sql("""UPDATE realworld."Article" SET "userId"=2 WHERE slug='first'""")
    click(".latest")
    see("403")
    print("login replacement, profile/settings, edit GET 403 -> owner 200 -> revoked 403", flush=True)

    click("a[href='/ja/editor']")
    wait("document.querySelector('#title')")
    input_value("#title", "画面を離れた投稿")
    input_value("#body", "本文")
    input_value("#description", "概要")
    before = count("GET", "/api/articles")
    writes = count("POST", "/api/articles")
    with held(web, "/api/articles", "POST") as posted:
        click(".submit")
        assert posted.wait(6)
        click("footer a[href='/ja/privacy-policy']")
        route("/privacy-policy")
        see("一覧を再照会しました")
        idle()
    assert count("GET", "/api/articles") == before + 1
    assert count("POST", "/api/articles") == writes + 1
    assert db.sql("""SELECT count(*) FROM realworld."Article" WHERE title='画面を離れた投稿'""") == "1"
    assert ev("!!sessionStorage.getItem('rw.create.1.fixture-writer-id')")
    click(".notice button")
    wait("!document.querySelector('.notice')")
    ev("history.back()")
    wait("document.querySelector('.retry')")
    idle()
    assert count("POST", "/api/articles") == writes + 1
    click(".discard")
    input_value("#title", "引き継がない下書き")
    print("leave after commit, GET review, one POST and DB row, no automatic retry on back", flush=True)

    # Use a second Chrome target with real cookies and a separate DOM.
    other = call("Target.createTarget", url=web.origin + "/api/auth/login/google")["result"]["targetId"]
    try:
        channel = call("Target.attachToTarget", targetId=other, flatten=False)["result"]["sessionId"]
        def peer(script):
            message = json.dumps(dict(id=1, method="Runtime.evaluate", params={"expression":script}))
            assert "error" not in call("Target.sendMessageToTarget", sessionId=channel, message=message)
        logins = count("GET", "/api/auth/callback")
        until(lambda: (peer("document.getElementById('peer')?.click()") or
                       count("GET", "/api/auth/callback") > logins), 6)
        until(lambda: db.sql("""SELECT count(*) FROM realworld."RefreshToken" WHERE "userId"=2""") == "1")
    finally:
        call("Target.closeTarget", targetId=other)
    call("Page.bringToFront")
    session("local_peer")
    see("403")
    assert not ev("!!document.querySelector('#title')")
    assert count("POST", "/api/articles") == writes + 1
    print("second Chrome tab switched identity, stale draft removed, no write", flush=True)

    click(".brand")
    click("a[href='/ja/settings']")
    see("ログイン中のアカウント")
    with held(web, "/api/auth/check-session") as old:
        click("#recheck")
        assert old.wait(6)
        db.sql("""UPDATE realworld."RefreshToken" SET "expiresAt"=now() - interval '1 day'""")
        ev("window.dispatchEvent(new Event('focus'))")
        see("未ログイン")
        idle()
    time.sleep(.15)
    see("未ログイン")
    see("401")
    idle()
    assert not ev("!!document.querySelector('.session-name')")
    call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    wait("document.documentElement.scrollWidth<=innerWidth")
    snapshot("mobile")
    assert not web.timeouts
    print("late authenticated read ignored, expired session clears protected page, 390px layout, final counters", ev("audit"), flush=True)


def run(profile, args, exercise=exercises, title="shell", on_event=None, *, handler=Observe):
    sys.path.insert(0, str(COMPILER / "scripts/bootstrap"))
    dev = run_path(str(COMPILER / "scripts/bootstrap/test-dev.py"))
    with TemporaryDirectory() as tmp, database() as (db, env), issuer(browser=True) as keys:
        root = Path(tmp)
        copy_workspace(root, fixture=False)
        workers(root, COMPILER, 4)
        build(root, "client", profile)
        with authenticated(root, profile, env, keys) as port, gateway(root, profile, port, handler, web_port=keys.web_port, consent=keys.consent) as web:
            assert keys.provider.origin == web.origin
            web.pause, web.faults, web.traffic, web.timeouts = {}, {}, [], 0
            web.initial, web.damage = [], None
            capture = args.screenshots if profile == "release" else None
            if capture:
                capture.mkdir()
            with dev["tab"](args.chrome, root / "shell", web.origin + "/ja", commands=True, on_event=on_event) as (ev, call):
                exercise(web, db, ev, call, dev["until"], capture)
    print(profile, title, "PASS", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    boundaries.check(ROOT)
    for mode in PROFILES:
        run(mode, args)
        if args.quick:
            break
