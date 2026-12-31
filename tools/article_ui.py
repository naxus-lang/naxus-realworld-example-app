"""Observe actual browser requests, rendered results and the committed rows."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import base64
import json
from runpy import run_path
import socket
import sys
from threading import Event

from article_locks import WRITERS, PAUSE, RESUME, eventually, hold
from check_workspace import build
from tags_server import Gateway, gateway


class Faults(Gateway):
    def relay(self, data=None):
        if self.command != "GET":
            self.server.writes.append((self.command, self.path, self.headers.get("Idempotency-Key"),
                                       self.headers.get("Article-Version"), data))
        return super().relay(data)

    def forward_response(self, status, headers, raw):
        if self.command != "GET":
            self.server.results.append((status,raw))
            fault, self.server.fault = self.server.fault, None
            if fault == "lose":
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            if fault == "hold":
                self.server.arrived.set()
                assert self.server.release.wait(8)
            if fault == "401":
                return self.reply(401,"application/json",b'{"errorCode":"UNAUTHORIZED","message":"retry"}')
        try:
            return super().forward_response(status,headers,raw)
        except (BrokenPipeError, ConnectionResetError):
            pass


@contextmanager
def browser(root, profile, api, db, args, keys):
    path = args.compiler/"scripts/bootstrap"
    sys.path.insert(0, str(path))
    dev = run_path(str(path/"test-dev.py"))
    until = dev["until"]
    build(root,"client",profile)
    with gateway(root,profile,api.port,Faults,web_port=keys.web_port, consent=keys.consent) as web:
        assert keys.provider.origin == web.origin
        web.writes, web.results, web.fault = [], [], None
        web.arrived, web.release = Event(),Event()
        with dev["tab"](args.chrome,root/"chrome",web.origin+"/ja/login",commands=True) as (ev,call):
            capture = profile == "release" and args.screenshots is not None
            if capture:
                args.screenshots.mkdir()
                call("Emulation.setDeviceMetricsOverride", width=960, height=800, deviceScaleFactor=1, mobile=False)

            def screenshot(name):
                if capture:
                    size = call("Page.getLayoutMetrics")["result"]["cssContentSize"]
                    image = call("Page.captureScreenshot", format="png", captureBeyondViewport=True,
                                 clip=dict(size, scale=1))["result"]["data"]
                    (args.screenshots / (name + ".png")).write_bytes(base64.b64decode(image))

            def wait(expr):
                try:
                    until(lambda: ev("Boolean("+expr+")"), 6)
                except AssertionError:
                    print("Browser assertion timed out", expr, len(web.writes), flush=True)
                    raise

            def click(label):
                selector = f"[...document.querySelectorAll('button,a')].find(b=>b.textContent==={json.dumps(label)})"
                wait(selector)
                ev(selector + ".click()")

            def field(name,value):
                ev(f"""(()=>{{let n=document.getElementById({json.dumps(name)}); n.value={json.dumps(value)};
                    n.dispatchEvent(new Event('input',{{bubbles:true}}))}})()""")

            def see(text):
                wait("document.querySelector('.editor [role=status]')?.textContent.includes("+json.dumps(text)+")")
                if "未確認" in text or "401" in text or "503" in text:
                    wait("document.querySelector('.retry')")

            def enter(label, selector):
                wait("document.querySelector('.session-name')?.textContent==='local_writer'")
                click(label)
                wait("document.querySelector("+json.dumps(selector)+")")

            def stored(key):
                assert len(key)==36
                return db.sql(f"""SELECT count(*) FROM realworld."IdempotencyRecord" WHERE "requestKey"='{key}'""")

            def settle():
                ev("window.waited=false;setTimeout(()=>window.waited=true,200)")
                wait("window.waited")

            click("ログイン")
            wait("document.querySelector('#writer')")
            ev("document.querySelector('#writer').click()")
            enter("記事を書く","#title")
            for k,v in [("title","画面の投稿"),("body","本文"),("description","比較")]:
                field(k,v)
            web.fault = "lose"
            ev("(()=>{const b=document.querySelector('.submit');b.click();b.click()})()")
            see("未確認")
            screenshot("retry")
            assert len(web.writes)==1 and web.results[0][0]==201
            first = web.writes[0]
            original = web.results[0]
            slug = json.loads(original[1])["article"]["slug"]
            assert stored(first[2])=="1" and first[1] == "/api/articles?expectedActor=fixture-writer-id"
            assert ev("sessionStorage.getItem('rw.create.1.fixture-writer-id').includes('publicId')")
            assert not ev("/access-token|refresh-token|csrf-session-id|XSRF-TOKEN/.test(sessionStorage.getItem('rw.create.1.fixture-writer-id'))")
            # Simulate the pre-upgrade slot without extending its expiry.
            ev("""sessionStorage.setItem('rw.create.1',sessionStorage.getItem('rw.create.1.fixture-writer-id'));
                  sessionStorage.removeItem('rw.create.1.fixture-writer-id');true""")
            # Reload the page. No pending operation is sent by mounting a component.
            call("Page.reload",ignoreCache=True)
            wait("Number(sessionStorage.loads)>=2")
            enter("記事を書く",".retry")
            settle()
            assert len(web.writes)==1
            field("title","別の下書き")
            click("同じ操作を再送")
            see("HTTP 201")
            assert web.writes[-1]==first and web.results[-1]==original
            assert not ev("!!sessionStorage.getItem('rw.create.1')")
            assert ev("document.querySelector('.editor .slug').textContent")==slug
            assert ev("document.querySelector('#title').value")=="別の下書き"
            for k,v in [("title","画面の投稿"),("body","本文"),("description","比較")]:
                field(k,v)
            web.fault="hold"
            click("記事を送信")
            assert web.arrived.wait(6)
            try:
                click("送信取消")
                see("未確認")
            finally:
                web.release.set()
            settle()
            assert len(web.writes)==3 and web.writes[-1][2]!=first[2] and web.writes[-1][-1]==first[-1]
            click("同じ操作を再送")
            see("HTTP 201")
            assert web.writes[-1]==web.writes[-2] and web.results[-1]==web.results[-2]
            assert db.sql("""SELECT count(*) FROM realworld."Article" WHERE title='画面の投稿'""")=="2"
            print(profile,"Chrome double click, lost HTTP response, reload, explicit replay, cancel and second key OK",flush=True)

            click("一覧に戻る")
            wait("document.querySelector('#total')")
            wait("Array.from(document.querySelectorAll('article .slug')).some(n=>n.textContent==="+json.dumps(slug)+")")
            click("更新・削除")
            wait("document.querySelector('#editSlug')")
            field("editSlug",slug)
            click("最新版を取得")
            see("最新版を取得しました")
            assert ev("document.querySelector('.version').innerText").endswith("1")
            field("editTitle","保持する下書き")
            api.expect(200,"PUT","other-tab",slug,1,dict(title="別の編集者",body="新しい本文"))
            click("記事を更新")
            see("HTTP 409")
            screenshot("conflict")
            rejected = web.writes[-1]
            assert rejected[3]=="1" and stored(rejected[2])=="0"
            click("最新版を取得")
            see("最新版を取得しました")
            screenshot("latest")
            assert ev("document.querySelector('#editTitle').value")=="保持する下書き"
            assert ev("document.querySelector('.edit h2').innerText")=="別の編集者"
            web.fault="lose"
            click("記事を更新")
            see("未確認")
            assert web.writes[-1][2]!=rejected[2] and web.writes[-1][3]=="2"
            field("editTitle","後から入力")
            click("同じ操作を再送")
            see("最新版を取得しました")
            assert web.writes[-1]==web.writes[-2] and web.results[-1]==web.results[-2]
            assert ev("document.querySelector('.edit h2').innerText")=="保持する下書き"
            assert ev("document.querySelector('.edit .body').innerText")=="新しい本文"
            screenshot("saved")
            assert api.expect(200,"GET",slug=slug)["version"]==3
            api.expect(200,"PUT","third-tab",slug,3,dict(body="さらに更新"))
            click("記事を削除")
            see("HTTP 409")
            assert web.writes[-1][3]=="3"
            click("最新版を取得")
            see("最新版を取得しました")
            assert ev("document.querySelector('#editTitle').value")=="後から入力"
            web.fault="lose"
            click("記事を削除")
            see("未確認")
            api.expect(404,"GET",slug=slug)
            click("同じ操作を再送")
            see("HTTP 204")
            assert web.writes[-1]==web.writes[-2] and web.writes[-1][3]=="4"
            assert web.results[-2:]==[(204,b""),(204,b"")]
            assert stored(web.writes[-1][2])=="1"
            print(profile,"Chrome real list, draft kept on update/delete 409, rebase and identical PUT/DELETE replay OK",flush=True)

            click("一覧に戻る")
            enter("記事を書く","#title")
            for k,v in [("title","期限の確認"),("body","本文"),("description","概要")]:
                field(k,v)
            web.fault="lose"
            click("記事を送信")
            see("未確認")
            key=web.writes[-1][2]
            db.sql(f"""UPDATE realworld."IdempotencyRecord" SET "resultExpiresAt"=clock_timestamp() AT TIME ZONE 'UTC'
                       WHERE "requestKey"='{key}'""")
            click("同じ操作を再送")
            see("RESULT_EXPIRED")
            assert db.sql("""SELECT count(*) FROM realworld."Article" WHERE title='期限の確認'""")=="1"
            web.fault="401"
            n=len(web.writes)
            click("記事を送信")
            see("HTTP 401")
            settle()
            assert len(web.writes)==n+1
            click("同じ操作を再送")
            see("HTTP 201")
            assert web.writes[-1]==web.writes[-2] and web.results[-1]==web.results[-2]
            print(profile,"Chrome expired record rejected; arbitrary 401 produced no automatic replay OK",flush=True)

            def actor(jar):
                for name, value in jar.items():
                    path = "/api/auth" if name == "refresh-token" else "/"
                    result = call("Network.setCookie",name=name,value=value,url=web.origin+path,path=path,
                                  httpOnly=name!="XSRF-TOKEN",sameSite="Lax")
                    assert result["result"]["success"]

            # A different logged-in user must not inherit a pending POST,
            # even if its UUID is a valid key in the other user's namespace.
            web.fault="lose"
            click("記事を送信")
            see("未確認")
            n=len(web.writes)
            # Reuse the old display name on the other account.
            db.sql("""UPDATE realworld."User" SET username='renamed' WHERE id=1;
                      UPDATE realworld."User" SET username='local_writer' WHERE id=2""")
            actor(api.peer.jar)
            click("同じ操作を再送")
            see("同じ利用者")
            assert len(web.writes)==n
            actor(api.writer.jar)
            click("同じ操作を再送")
            see("HTTP 201")
            assert web.writes[-1]==web.writes[-2]
            db.sql("""UPDATE realworld."User" SET username='local_peer' WHERE id=2;
                      UPDATE realworld."User" SET username='local_writer' WHERE id=1""")
            print(profile,"Chrome renamed writer allowed, peer reusing former name refused before POST OK",flush=True)

            # The browser initiates the operation. While it is blocked on
            # publication, submit an independent API request with the exact
            # key captured on the wire. Also try conflicting and aborted leaders.
            sql=db.sql
            sql(PAUSE)
            try:
                with ThreadPoolExecutor(1) as pool:
                    for case in ("match","mismatch","rollback"):
                        field("title","同時投稿-"+case)
                        n=len(web.writes)
                        with hold(db):
                            click("記事を送信")
                            pid=eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event='advisory'"))
                            assert len(web.writes)==n+1
                            key,_,raw=web.writes[-1][2:]
                            if case=="mismatch":
                                body=json.loads(raw)
                                body["article"]["description"]="競合"
                                raw=json.dumps(body).encode()
                            other=pool.submit(api.send,"POST",key,raw=raw)
                            eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event<>'advisory'"))
                            if case=="rollback":
                                assert sql("SELECT pg_terminate_backend("+pid+")")=="t"
                                see("HTTP 503")
                                assert len(web.writes)==n+1
                        status,reply=other.result()
                        if case=="rollback":
                            click("同じ操作を再送")
                            assert status==201
                        if case=="mismatch":
                            assert status==409 and json.loads(reply)["errorCode"]=="IDEMPOTENCY_CONFLICT"
                        see("HTTP 201")
                        assert web.writes[-1][2]==key and stored(key)=="1"
                        assert web.results[-1][0]==201
                        if case!="mismatch":
                            assert web.results[-1][1]==reply
                        assert ev("document.querySelector('.editor article h2').textContent")=="同時投稿-"+case
                        assert sql(f"""SELECT count(*) FROM realworld."Article" WHERE title='同時投稿-{case}'""")=="1"
            finally:
                sql(RESUME)
            print(profile,"Chrome + concurrent Native request: replay / input conflict / rollback -> 1 row each OK",flush=True)

            # Keep this page and its origin alive while both the Native server
            # and PostgreSQL are replaced. No devtools injection of a saved key.
            def interrupted(port, name):
                web.api = port
                field("title", name)
                n = len(web.writes)
                click("記事を送信")
                see("HTTP 503")
                assert len(web.writes) == n + 1
                assert json.loads(web.results[-1][1])["errorCode"] == "RESULT_UNKNOWN"
                method, path, key, version, raw = web.writes[-1]
                assert (method, path, version) == ("POST", "/api/articles?expectedActor=fixture-writer-id", None)
                assert len(key) == 36
                return key, raw

            def recovered(port):
                web.api = port
                n = len(web.writes)
                settle()
                assert len(web.writes) == n
                click("同じ操作を再送")
                see("HTTP 201")
                assert len(web.writes) == n + 1 and web.writes[-2] == web.writes[-1]
                status, raw = web.results[-1]
                assert status == 201
                assert ev("document.querySelector('.editor .slug').textContent") == json.loads(raw)["article"]["slug"]
                return raw

            yield interrupted, recovered
