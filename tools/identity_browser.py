"""Real app and signed local provider with controlled loss of browser responses."""
import json
from runpy import run_path
import socket
import sys
from threading import Event

from article_db import COMPILER
from check_workspace import build
from check_tags import observe_abort
from tags_server import Gateway, gateway
from session_fixture import ACCESS, REFRESH, PENDING, XSRF
from auth_support import LOGIN


class Observe(Gateway):
    def relay(self, data=None):
        self.server.traffic.append((self.command, self.path.partition("?")[0]))
        return super().relay(data)

    def forward_response(self, status, headers, raw):
        route, fault = self.server.fault
        if route == self.path:
            self.server.fault = (None, None)
            if status != self.server.expected:
                self.server.unexpected = status
            if fault == "lost":
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            if fault == "after":
                self.send_response(status)
                for name, value in headers:
                    if name.lower() in ("content-type", "set-cookie"):
                        self.send_header(name, value)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw[:1])
            self.server.arrived.set()
            if not self.server.release.wait(10):
                return
            if fault == "after":
                try:
                    self.wfile.write(raw[1:])
                except OSError:
                    pass
                return
        try:
            super().forward_response(status, headers, raw)
        except OSError:
            pass


def browser(root, profile, db, keys, port, chrome):
    sys.path.insert(0, str(COMPILER / "scripts/bootstrap"))
    dev = run_path(str(COMPILER / "scripts/bootstrap/test-dev.py"))
    build(root, "client", profile)
    provider = keys.provider
    provider.people = dict(provider.people, browser=("browser-sub", "browser@example.invalid"),
                           lost=("lost-sub","lost@example.invalid"))
    with gateway(root, profile, port, Observe, web_port=keys.web_port, consent=keys.consent) as web:
        assert provider.origin == web.origin
        web.traffic, web.fault, web.unexpected = [], (None, None), None
        web.arrived, web.release = Event(), Event()
        with dev["tab"](chrome, root/"identity-browser", web.origin + "/ja", commands=True) as (ev, command):
            def wait(expr):
                dev["until"](lambda: ev("Boolean(" + expr + ")"), 10)

            def see(text):
                wait("document.body?.innerText.includes("+json.dumps(text)+")")

            def user(name):
                wait("document.querySelector('.session-name')?.textContent===" + json.dumps(name))

            def click(label):
                expr = "[...document.querySelectorAll('button,a')].find(b=>b.textContent===" + json.dumps(label) + ")"
                wait(expr)
                ev(expr + ".click()")

            def authorize(who):
                if not ev("location.pathname==='/ja/login'"):
                    click("ログイン・新規登録")
                click("ログイン")
                wait("document.querySelector('#writer')")
                ev("document.querySelector('#"+who+"').click()")

            def count(method, uri):
                return web.traffic.count((method, "/api/auth/" + uri))

            def names():
                # Retain only names and flags, never serialize credentials to diagnostics.
                entries = command("Network.getCookies",urls=[web.origin+"/api/auth/me"])["result"]["cookies"]
                for item in entries:
                    assert item["httpOnly"] == (item["name"] != XSRF)
                    assert item["sameSite"] == "Lax"
                    assert item["path"] == ("/api/auth" if item["name"] == REFRESH else "/")
                return {item["name"] for item in entries}

            def fault(uri, mode, status=200):
                web.arrived.clear()
                web.release.clear()
                web.expected = status
                web.fault = ("/api/auth/" + uri, mode)

            def register(name):
                wait("document.querySelector('#username')")
                ev("(()=>{let n=document.querySelector('#username');n.value="+json.dumps(name)+
                   ";n.dispatchEvent(new Event('input',{bubbles:true}))})()")
                click("登録する")

            see("未ログイン")
            authorize("deny")
            see("ログインは完了しませんでした")
            see("未ログイン")
            authorize("writer")
            user("local_writer")
            assert {ACCESS, REFRESH, XSRF} <= names()
            assert ev("document.cookie.split('; ').map(c=>c.split('=')[0])") == [XSRF]
            command("Network.deleteCookies", name=ACCESS, url=web.origin + "/")
            click("状態を再確認")
            user("local_writer")
            assert ACCESS not in names()
            click("利用者を照会")
            user("local_writer")
            see("名前が一致しました")
            assert ACCESS in names()
            print(profile, "Chrome signed login, refusal, cookie path and JS isolation, passive read and guard OK")

            observe_abort(ev)
            for mode in ("before", "after", "lost"):
                aborts = ev("window.aborts")
                command("Network.deleteCookies", name=ACCESS, url=web.origin + "/")
                reads = count("GET", "check-session")
                writes = count("POST", "refresh")
                fault("refresh", mode)
                click("セッションを更新")
                if mode != "lost":
                    assert web.arrived.wait(7)
                    try:
                        if mode == "after":
                            wait("window.reading")
                            dev["until"](lambda: ACCESS in names())
                        else:
                            assert ACCESS not in names() and not ev("window.reading")
                        click("セッション更新通信を取消")
                        # Do not race the network service by releasing the old
                        # response before the passive read has finished.
                        user("local_writer")
                        assert ev("window.aborts") == aborts + 1
                    finally:
                        web.release.set()
                see("結果は未確認")
                user("local_writer")
                assert count("GET", "check-session") == reads + 1
                assert count("POST", "refresh") == writes + 1
                assert (ACCESS in names()) == (mode == "after"), mode
            click("セッションを更新")
            see("セッション更新応答を確認しました")
            user("local_writer")
            assert ACCESS in names()
            reads = count("GET","check-session")
            fault("logout","lost")
            click("ログアウト")
            see("未ログイン")
            assert count("GET","check-session") == reads + 1 and count("POST","logout") == 1
            assert {ACCESS,REFRESH} <= names()
            print(profile, "Chrome cancel before headers and during body, refresh loss and revoked logout loss, "
                  "one recheck, no automatic POST OK")

            provider.people["new"] = provider.people["browser"]
            authorize("new")
            see("browser@example.invalid")
            assert PENDING in names() and ACCESS not in names()
            register("local_writer")
            see("USERNAME_ALREADY_EXISTS")
            register("browser_user")
            user("browser_user")
            assert PENDING not in names() and {ACCESS, REFRESH} <= names()
            click("ログアウト")
            see("未ログイン")
            assert ACCESS not in names() and REFRESH not in names()
            provider.people["new"] = provider.people["lost"]
            authorize("new")
            see("lost@example.invalid")
            reads = count("GET","check-session")
            writes = count("POST","register")
            fault("register", "lost", 201)
            register("lost_user")
            see("登録結果は未確認")
            see("保留中の登録はありません")
            assert count("GET","check-session") == reads + 1 and count("POST","register") == writes + 1
            assert db.sql("""SELECT count(*) FROM realworld."User" WHERE username='lost_user'""") == "1"
            click("ホームに戻る")
            see("未ログイン")
            authorize("new")
            user("lost_user")
            assert not web.unexpected
            print(profile, "Chrome pending, 409, 201, deletion, lost registration confirmation, "
                  "one DB user and explicit login recovery OK")
