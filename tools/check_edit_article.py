"""PUT and DELETE against the Native service and the 2a8ad33 article-edit contract."""
import argparse
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import runpy
import socket
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

import boundaries
from check_create_article import CALLBACK, prepare_editor, POST, SESSION, fetch, malformed, session, wire
from check_tags import Delay, MIME, hold, observe_abort
from check_workspace import PROFILES, ROOT, build, copy_transport_fixture
from tags_server import Gateway, gateway, native

REFERENCE = json.loads((ROOT / "tools/fixtures/article-edit.json").read_text())
KEY = "created-fixture"
SPECIAL = "日本語 +/a%2F?#"
PATH = POST + "/" + KEY
URL = POST + "/" + quote(SPECIAL, safe="")
EMPTY = wire({"article": {}})


def native_cases(port, profile):
    jar = session(port)
    auth = {"Cookie": "; ".join(k + "=" + v for k, v in jar.items()), "X-xSrF-ToKeN": jar["XSRF-TOKEN"]}
    count = 0

    def send(method, status, *, body=None, path=PATH, mime=MIME, headers=auth, field=None):
        nonlocal count
        h = dict(headers)
        if method == "PUT":
            if body is None:
                body = EMPTY
            if mime:
                h["content-TYPE"] = mime
        code, lines, raw = fetch(port, method, path, body, h)
        assert code == status, (method, path, status, code, raw[:180])
        count += 1
        if status == 204:
            assert not raw
            assert not {k.lower() for k, _ in lines} & {"content-length", "content-type", "transfer-encoding"}
            assert sum(k.lower() == "set-cookie" for k, _ in lines) == 1
            return
        if status == 404 and not raw:
            return
        assert any(k.lower() == "content-type" and v.startswith("application/json") for k, v in lines)
        result = json.loads(raw)
        if method == "PUT" and body == b"" and status == 400:
            assert result["message"] == "Missing body"
        if field:
            assert result["errorCode"] == "VALIDATION_ERROR" and result["errors"][0]["field"] == field
        if status >= 400:
            assert isinstance(result["errorCode"], str) and result["message"]
        return result

    def update(values, **options):
        return send("PUT", 200, body=wire({"article": values}), **options)["article"]

    for key, patch in [("edit", {"slug": "ignored", "body": "変更", "tagList": ["other"], "version": 8}),
                       ("put-empty", {}), ("put-blank", {"description": "", "body": ""}),
                       ("put-null", {"body": "", "description": None})]:
        result = update(patch)
        assert result["slug"] == KEY
        result.update(slug=":slug", createdAt=":date", updatedAt=":date")
        assert result == REFERENCE[key]["response"]["article"], result
    for name in ("title", "description", "body"):
        patch = {name: '日本語\n"𠮷"'}
        assert update(patch)[name] == patch[name]
        for value in [True, 1, [], {}] + ([None] if name != "description" else []):
            send("PUT", 422, body=wire({"article": {name: value}}), field="article." + name)
    send("PUT", 422, body=wire({"article": {"title": ""}}), field="article.title")
    for invalid in [{}, None, [], {"article": []}, {"article": 0}, {"article": None}, {"article": False}]:
        send("PUT", 422, body=wire(invalid), field="article")
    for invalid in (b"", b" ", b'{"article":', b'{} trailing', b'{"article":{},"article":{}}',
                    br'{"article":{"body":"1","\u0062ody":"2"}}', b'{"article":{"body":"\xff"}}',
                    br'{"article":{"title":"\ud800"}}', br'{"article":{"description":"\u0000"}}'):
        send("PUT", 400, body=invalid)
    for mime in (None, "application/jsonp", "text/plain", "application/json; charset=latin1"):
        send("PUT", 415, mime=mime)
    send("PUT", 200, body=EMPTY.ljust(102400))
    send("PUT", 413, body=EMPTY.ljust(102401))
    assert send("DELETE", 400, body=b"{}")["message"] == "Unexpected body"
    assert update({}, path=URL)["slug"] == SPECIAL
    assert update({}, path=URL.replace("%2B", "+"))["slug"] == SPECIAL
    assert update({}, path=PATH.replace("created", "%63reated") + "?slug=first")["slug"] == KEY
    for method in ("PUT", "DELETE"):
        assert send(method, 403, path=POST + "/first")["errorCode"] == "FORBIDDEN"
        assert send(method, 404, path=POST + "/missing") == REFERENCE["remove-again"]["response"]
        for slug in ("", ".", "..", "%2E", "%2e.", "%00", "%FF", "%", "%GG", KEY + "/", KEY + "/unknown"):
            assert send(method, 404, path=POST + "/" + slug) is None
        for bad in [{}, {"Cookie": auth["Cookie"]}, dict(auth, **{"X-xSrF-ToKeN": "bad"}),
                    dict(auth, Cookie=auth["Cookie"] + "; XSRF-TOKEN=" + jar["XSRF-TOKEN"])]:
            send(method, 403, headers=bad)
        anonymous = dict(auth, Cookie="; ".join(k+"="+v for k, v in jar.items() if k != "access-token"))
        assert send(method, 401, headers=anonymous)["errorCode"] == "UNAUTHORIZED"
        for name in ["Cookie", "X-XSRF-Token", "Content-Type"]:
            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.putrequest(method, PATH)
                conn.putheader(name, "a")
                conn.putheader(name.lower(), "b")
                conn.putheader("Content-Length", "0")
                conn.endheaders()
                assert conn.getresponse().status == 400
            finally:
                conn.close()
    send("DELETE", 204, path=URL)
    # HTTPConnection and fetch both hide bytes after a 204. Inspect the raw wire as well.
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        request = [f"DELETE {PATH} HTTP/1.1", "Host: localhost", "Connection: close"]
        request.extend(f"{k}: {v}" for k, v in auth.items())
        conn.sendall(("\r\n".join(request) + "\r\n\r\n").encode())
        with conn.makefile("rb") as stream:
            headers, rest = stream.read().split(b"\r\n\r\n", 1)
        assert headers.startswith(b"HTTP/1.1 204 ") and not rest
        assert not any(n in headers.lower() for n in [b"content-type:", b"content-length:", b"transfer-encoding:"])
    print(profile, count, "Native PUT/DELETE cases, 6 duplicate header rejections, raw 204 OK", flush=True)


class MutationGateway(Gateway):
    def relay(self, data=None):
        if self.command != "GET":
            assert self.headers.get("Accept") == "application/json" and self.headers.get("X-Xsrf-Token")
            assert "access-token=" in self.headers.get("Cookie", "")
            if self.command == "DELETE":
                assert not data and "Content-Type" not in self.headers
            else:
                assert self.headers.get("Content-Type") == "application/json"
            self.server.sent.append((self.command, self.path, json.loads(data) if data else None))
        return super().relay(data)

    def forward_response(self, status, headers, raw):
        if self.path == CALLBACK:
            return super().forward_response(status, headers, raw)
        if self.path == SESSION:
            if self.server.init_fault:
                delay = self.server.init_fault
                if not self.server.real_init:
                    return delay.reply(self)
                delay.started.set()
                assert delay.finish.wait(5)
            return super().forward_response(status, headers, raw)
        self.server.accepted.append(status)
        fault = self.server.fault
        if fault is None:
            return super().forward_response(status, headers, raw)
        if isinstance(fault, Delay):
            return fault.reply(self)
        if fault == "disconnect":
            return self.connection.shutdown(socket.SHUT_RDWR)
        if isinstance(fault, int):
            return super().forward_response(fault, [("Location", "/unexpected")], b"")
        self.reply(*fault)

    def parse_request(self):
        ok = super().parse_request()
        if ok and self.path == "/unexpected":
            self.server.followed += 1
        return ok


def browser(root, profile, port, tab, until, chrome):
    with gateway(root, profile, port, MutationGateway) as web:
        web.fault, web.init_fault, web.real_init = None, None, False
        web.sent, web.accepted, web.followed = [], [], 0
        with tab(chrome, root / "chrome", web.origin + CALLBACK) as ev:
            def wait(test, seconds=8):
                try:
                    until(lambda: ev("Boolean(" + test + ")"), seconds)
                except AssertionError:
                    print(test, ev("document.body.innerText"), flush=True)
                    raise

            def click(label):
                ev(f"[...document.querySelectorAll('button')].find(b=>b.textContent==={json.dumps(label)}).click()")

            def change(key, value):
                ev(f"""(()=>{{const el=document.getElementById('edit{key}');el.value={json.dumps(value)};
                   el.dispatchEvent(new Event('input',{{bubbles:true}}))}})()""")

            def settle():
                ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
                wait("window.settled")

            def shown():
                return ev("document.querySelector('.edit article')?.innerText")

            def complete():
                wait("document.querySelector('.edit .submit')")
                return ev("document.querySelector('.edit [role=status]').textContent")

            def send(label, expected):
                count = len(web.sent)
                click(label)
                until(lambda: len(web.sent) > count)
                result = complete()
                assert expected in result and len(web.sent) == count + 1, (label, result, expected)
                return result

            put, delete = "記事を更新", "記事を削除"
            wait("document.querySelector('app-tags li')")
            prepare_editor(ev, until)
            click("更新・削除")
            wait("document.querySelector('#editSlug')")
            observe_abort(ev)
            for value in ("", ".", "..", "a\0b", "\ud800"):
                change("Slug", value)
                click(put)
                assert "識別子" in complete()
                click(delete)
                assert "識別子" in complete()
            change("Slug", KEY)
            for label in (put, delete):
                web.init_fault = Delay(False, b"{}")
                click(label)
                assert web.init_fault.started.wait(5)
                click("送信取消")
                web.init_fault.finish.set()
                assert web.init_fault.done.wait(5)
                web.init_fault = None
                settle()
                assert not web.sent and "準備を取り消し" in complete()
                ev("document.cookie='XSRF-TOKEN=; Max-Age=0; Path=/'")
            # The initial GET is delayed while the user changes the target and text.
            change("Slug", SPECIAL)
            change("Title", '新しい"題')
            change("Body", '本文\n"引用"')
            click("概要を消去")
            web.init_fault = Delay(False, b'{"authenticated":true}')
            click(put)
            assert web.init_fault.started.wait(5)
            change("Slug", "first")
            change("Body", "次の本文")
            # A 200 initialization without a cookie must not send the pending mutation.
            web.init_fault.finish.set()
            assert web.init_fault.done.wait(5)
            web.init_fault = None
            assert "準備に失敗" in complete() and not web.sent
            change("Slug", SPECIAL)
            change("Body", '本文\n"引用"')
            web.real_init = True
            web.init_fault = Delay(False, b"")
            click(put)
            assert web.init_fault.started.wait(5)
            change("Slug", "first")
            change("Body", "次の本文")
            web.init_fault.finish.set()
            assert "HTTP 200 更新" in complete()
            web.init_fault = None
            assert len(web.sent) == 1
            assert web.sent[-1] == ("PUT", URL, {"article": {"title": '新しい"題', "description": None, "body": '本文\n"引用"'}})
            assert "（概要なし）" in shown()
            click("タイトルを維持")
            click("本文を維持")
            click("概要を維持")
            change("Slug", KEY)
            send(put, "HTTP 200 更新")
            assert web.sent[-1] == ("PUT", PATH, {"article": {}})
            click("概要を空文字に")
            click("本文を空文字に")
            send(put, "HTTP 200 更新")
            assert web.sent[-1][2] == {"article": {"body": "", "description": ""}}
            old = shown()
            change("Title", "")
            send(put, "HTTP 422 入力")
            assert "TITLE_REQUIRED" in ev("document.querySelector('.issue').innerText")
            change("Title", "次の題")
            for label in (put, delete):
                web.fault = None
                for key, expected in [("first", "FORBIDDEN"), ("unknown", "ARTICLE_NOT_FOUND")]:
                    change("Slug", key)
                    send(label, expected)
                    assert old == shown()
                change("Slug", KEY)
                for fault in (301, 302, 303, 307, 308, "disconnect"):
                    web.fault = fault
                    send(label, "結果は未確認")
                    assert old == shown()
                for status, data in [(401, {"errorCode": "UNAUTHORIZED", "message": "login"}),
                                     (500, {"errorCode": "", "message": "error"}), (404, REFERENCE["remove-again"]["response"])]:
                    web.fault = status, MIME, wire(data)
                    send(label, f"HTTP {status} 処理")
                for fault in [(422, MIME, b"{}"), (400, MIME, b"{"), (500, "text/plain", b"error"),
                              (204, MIME, b""), (200, MIME, b""), (201, MIME, b"{}")]:
                    web.fault = fault
                    send(label, "応答形式")
                    assert shown() == old
            assert web.followed == 0
            web.fault = 422, MIME, wire(REFERENCE["put-no-title"]["response"])
            send(put, "HTTP 422 入力")
            valid = wire(REFERENCE["put-empty"]["response"]).replace(b":slug", KEY.encode())
            web.fault = 200, MIME, valid
            send(delete, "応答形式")
            bad = [v.replace(b":slug", KEY.encode()) for v in malformed()] + [valid.replace(KEY.encode(), b"other")]
            for invalid in bad:
                web.fault = 200, MIME, invalid
                send(put, "応答形式")
                assert old == shown()
            web.fault = None
            assert ev("document.getElementById('editTitle').value") == "次の題"
            print(profile, "Chrome PUT/DELETE, path, omission/null/empty, 3xx, disconnect,",
                  len(bad), "invalid update responses and error forms OK", flush=True)

            for label in (put, delete):
                for partial in (False, True):
                    count = len(web.sent)
                    aborts = ev("aborts")
                    # A 204 has no body. Interrupt a partially received DELETE error instead.
                    if label == delete and partial:
                        change("Slug", "missing")
                    status = 200 if label == put else (404 if partial else 204)
                    late = valid if label == put else (wire(REFERENCE["remove-again"]["response"]) if partial else b"")
                    with hold(web, partial, late, status) as delay:
                        click(label)
                        assert delay.started.wait(5) and web.accepted[-1] == status
                        if partial:
                            wait("window.reading")
                        ev("""(()=>{const b=[...document.querySelectorAll('button')].find(b=>b.textContent==='送信取消');
                            b.click(); b.click()})()""")
                        wait(f"aborts==={aborts+1}")
                        assert "結果は未確認" in complete()
                    settle()
                    assert len(web.sent) == count + 1 and old == shown() and "結果は未確認" in complete()
                    change("Slug", KEY)
                aborts = ev("aborts")
                count = len(web.sent)
                with hold(web, label == put, valid if label == put else b"", 200 if label == put else 204) as delay:
                    click(label)
                    assert delay.started.wait(5)
                    click("一覧に戻る")
                    wait(f"!document.querySelector('app-edit-article') && aborts==={aborts+1}")
                settle()
                assert not shown() and len(web.sent) == count+1
                click("更新・削除")
                wait("document.querySelector('#editSlug')")
                count = len(web.sent)
                with hold(web, label == put, valid if label == put else b"", 200 if label == put else 204) as delay:
                    click(label)
                    assert delay.started.wait(5)
                    if label == put:
                        wait("window.reading")
                    wait(f"aborts==={aborts+2}", 20)
                    assert "結果は未確認" in complete()
                settle()
                assert len(web.sent) == count+1 and not shown()
                send(put, "HTTP 200 更新")
                old = shown()
            send(delete, "HTTP 204 削除")
            assert web.sent[-1] == ("DELETE", PATH, None) and not shown()
            assert len(web.sent) == len(web.accepted) and web.followed == 0
            print(profile, "bootstrap, headers, body, double cancellation, disposal, timeouts, recovery and no replay OK",
                  flush=True)


def run_checks(description, native_cases, browser):
    parser = argparse.ArgumentParser(description=description)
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
    run_checks(__doc__, native_cases, browser)
