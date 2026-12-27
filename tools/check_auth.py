"""Exercise the local login flow, including the boundary between headers and body."""
import json
import socket
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from check_create_article import CALLBACK, SESSION, fetch, wire
from check_edit_article import run_checks
from check_tags import Delay, MIME, observe_abort
from check_workspace import PROFILES, ROOT, copy_transport_fixture
from tags_server import Gateway, gateway, native

LOGIN = "/api/auth/login/google"
CONSENT = "/api/auth/local-consent"
LOGOUT = "/api/auth/logout"
REFERENCE = json.loads((ROOT / "tools/fixtures/auth.json").read_text())
GUEST = wire(REFERENCE["init"])
MEMBER = wire(REFERENCE["session"])
SUCCESS = wire(REFERENCE["logout"])
CSRF, XSRF = "csrf-session-id", "XSRF-TOKEN"
ACCESS, REFRESH, PENDING = "access-token", "refresh-token", "pending-registration"


class NativeSession:
    """Check each response and retain only the fixture cookies for this run."""
    def __init__(self, port, scoped, fixtures):
        self.port, self.scoped, self.fixtures = port, scoped, fixtures
        self.count, self.jar = 0, {}

    def __call__(self, path, status=200, *, data=None, expected=None, mime=MIME, fields=(XSRF,),
                 send=None, token=True, method="GET", location=None):
        self.count += 1
        count, jar = self.count, self.jar
        headers = {}
        cookies = send if send is not None else jar
        if cookies:
            headers["Cookie"] = "; ".join(k+"="+v for k, v in cookies.items())
        if method == "POST":
            if token:
                headers["x-Xsrf-token"] = jar[XSRF] if token is True else token
            if mime and data is not None:
                headers["Content-Type"] = mime
        code, pairs, raw = fetch(self.port, method, path, data, headers)
        assert code == status, (count, path, code, status, raw[:250])
        assert [v for k, v in pairs if k.lower() == "location"] == ([location] if location else [])
        seen = []
        for key, val in pairs:
            if key.lower() != "set-cookie":
                continue
            pair, *attrs = val.split("; ")
            name, value = pair.split("=", 1)
            seen.append(name if value else "-" + name)
            wanted = {"SameSite=Lax", "Path=/api/auth" if name == REFRESH else "Path=/"}
            if self.scoped:
                wanted.update(("Domain=example.invalid", "Secure"))
            if name != XSRF:
                wanted.add("HttpOnly")
            if value:
                if name != XSRF:
                    wanted.add("Max-Age=" + {CSRF: "31536000", ACCESS: "900", REFRESH: "1209600", PENDING: "3600"}[name])
                jar[name] = value
            else:
                wanted.update(("Max-Age=0", "Expires=Thu, 01 Jan 1970 00:00:00 GMT"))
                jar.pop(name, None)
            assert set(attrs) == wanted and len(attrs) == len(wanted), (name, attrs)
        assert seen == list(fields), (count, seen, fields)
        if path == CONSENT or method == "HEAD":
            return raw
        if location or (path == "/api/auth/pending-registration" and not expected):
            assert not raw and dict(pairs)["Content-Length"] == "0"
            assert not any(k.lower() == "content-type" for k, _ in pairs)
            return
        assert dict(pairs)["Content-Type"].split(";")[0] == "application/json"
        result = json.loads(raw)
        if expected:
            actual = result.copy()
            if "id" in self.fixtures[expected]:
                assert isinstance(actual["id"], str) and actual["id"]
                actual["id"] = ":id"
            assert actual == self.fixtures[expected], (count, expected, actual)
        return result


def native_cases(port, profile, *, scoped=False):
    call = NativeSession(port, scoped, REFERENCE)
    jar = call.jar
    assert call(SESSION, fields=[CSRF, XSRF]) == REFERENCE["init"]
    assert not call(SESSION, method="HEAD")
    assert call(SESSION) == REFERENCE["init"]
    assert set(jar) == {CSRF, XSRF}
    call(LOGIN, 302, location=CONSENT)
    assert CALLBACK.encode() in call(CONSENT, fields=())
    for suffix, error in [("", "no_code"), ("?code=unknown", "invalid_token"),
                          ("?code=local&code=local", "invalid_request"),
                          ("?code=local%00", "invalid_request"), ("?code=%ff", "invalid_request"),
                          ("?error=denied&code=local", "denied"), ("?code=", "no_code"),
                          ("?code=empty", "no_id_token"), ("?code=incomplete", "invalid_token"),
                          ("?error=access_denied+%26+%E6%97%A5%2B%23", "access_denied%20%26%20%E6%97%A5%2B%23"),
                          ("?error=a%252Fb%3D1", "a%252Fb%3D1"), ("?error=x&error=y", "invalid_request"),
                          ("?error=x%00", "invalid_request"), ("?error=" + "a"*679, "invalid_request")]:
        call("/api/auth/callback" + suffix, 302, location="/login?error=" + error)
    assert call(SESSION) == REFERENCE["init"]
    call(CALLBACK, 302, location="/", fields=[XSRF, ACCESS, REFRESH])
    assert call(SESSION) == REFERENCE["session"]
    for key in [ACCESS, REFRESH]:
        assert call(SESSION, send={k:v for k,v in jar.items() if k != key}) == REFERENCE["session"]
    call("/api/auth/callback?error=access_denied", 302, location="/login?error=access_denied")
    assert call(SESSION) == REFERENCE["session"]
    for token in [False, "invalid"]:
        assert call(LOGOUT, 403, method="POST", fields=(), data=b"{}", token=token)["errorCode"] == "FORBIDDEN"
    for key in [CSRF, XSRF]:
        call(LOGOUT, 403, method="POST", fields=(), data=b"{}", send={k:v for k,v in jar.items() if k != key})
        call(LOGOUT, 403, method="POST", fields=(), data=b"{}", send=dict(jar, **{key:jar[key]+"; "+key+"="+jar[key]}))
    for bad in [b"{", b"null", b" ", b"{} trailing", b"\xff"]:
        call(LOGOUT, 400, method="POST", fields=(), data=bad)
    for mime in [None, "text/plain", "application/jsonp"]:
        call(LOGOUT, 415, method="POST", fields=(), data=b"{}", mime=mime)
    call(LOGOUT, 413, method="POST", fields=(), data=b"{}".ljust(102401))
    assert call(SESSION) == REFERENCE["session"]
    jar[PENDING] = "sample"
    for body in [b"{}", None]:
        result = call(LOGOUT, method="POST", data=body, fields=[XSRF, "-"+ACCESS, "-"+REFRESH, "-"+PENDING])
        assert result == REFERENCE["logout"] and set(jar) == {CSRF, XSRF}
        assert call(SESSION) == REFERENCE["init"]
    print(profile, "Domain+Secure" if scoped else "host-only", call.count, "Native requests, redirects, cookie attributes, failures and deletion OK", flush=True)


def scoped_cases(cases):
    # Inspect raw fields in a disposable build. Do not connect to the domain
    # or rely on a browser accepting Secure cookies over loopback HTTP.
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        copy_transport_fixture(root)
        config = root / "apps/server/auth/session-cookies.nx"
        source = config.read_text()
        assert source.count('domain: ""') == source.count("secure: false") == 1
        config.write_text(source.replace('domain: ""', 'domain: "example.invalid"')
                          .replace("secure: false", "secure: true"))
        for profile in PROFILES:
            with native(root, profile) as port:
                cases(port, profile, scoped=True)


class AuthGateway(Gateway):
    delayed_write = LOGOUT
    accepted = 200

    def do_GET(self):
        # 4c8d0dc served its denial notice from the fixture gateway.
        # The current application handles this route in LoginComponent.
        if self.path.partition("?")[0] == "/login":
            notice = '<p role="alert">ログインは完了しませんでした。</p>'.encode()
            host = b'<main id="app">'
            return self.reply(200, "text/html; charset=utf-8", self.server.index.replace(host, notice + host))
        super().do_GET()

    def verify_write(self, data):
        if self.path == LOGOUT:
            assert data == b"{}"
        else:
            assert self.path == "/api/articles" and json.loads(data)["article"]["title"] == "test"

    def parse_request(self):
        ok = super().parse_request()
        if ok and self.path == "/unexpected":
            self.server.followed += 1
        return ok

    def relay(self, data=None):
        names = [pair.split("=", 1)[0] for pair in self.headers.get("Cookie", "").split("; ") if pair]
        self.server.requests.append((self.command, self.path, sorted(names)))
        if self.command == "POST":
            self.verify_write(data)
            assert self.headers.get("Content-Type") == "application/json"
            assert self.headers.get("Accept") == "application/json"
            assert self.headers.get("X-Xsrf-Token")
        else:
            assert not self.headers.get("X-Xsrf-Token")
        return super().relay(data)

    def forward_response(self, status, headers, raw):
        self.server.results.append((self.path, status))
        fault = self.server.faults.get(self.path)
        if not fault:
            return super().forward_response(status, headers, raw)
        if isinstance(fault, Delay):
            if self.path != self.delayed_write:
                return fault.reply(self)
            # Native has finished. Delay the real headers, or flush them (including
            # all Set-Cookie lines) and withhold all but the first byte of JSON.
            try:
                assert status == self.accepted and len(raw) > 1
                if fault.partial:
                    self.send_response(status)
                    for key, value in headers:
                        if key.lower() in ("content-type", "set-cookie"):
                            self.send_header(key, value)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw[:1])
                    self.wfile.flush()
                fault.started.set()
                assert fault.finish.wait(25)
                if fault.partial:
                    self.wfile.write(raw[1:])
                else:
                    super().forward_response(status, headers, raw)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                fault.done.set()
            return
        if fault == "disconnect":
            return self.connection.shutdown(socket.SHUT_RDWR)
        if isinstance(fault, int):
            return super().forward_response(fault, [("Location", "/unexpected")], b"")
        self.reply(*fault)


@contextmanager
def pause(web, path, partial=False, raw=GUEST):
    delay = Delay(partial, raw)
    web.faults[path] = delay
    try:
        yield delay
    finally:
        web.faults.pop(path, None)
        delay.finish.set()
        assert delay.done.wait(5)


def invalid_sessions():
    yield from (b"", b"{", b"null", b"[]", b"{}", b'{"authenticated":1}', b'{"authenticated":true}',
                b'{"authenticated":false,"authenticated":true}', b'{"authenticated":false,"user":null}',
                b'{"authenticated":false,"extra":false}', MEMBER.replace(b"true", b"false"),
                MEMBER.replace(b"local_writer", b""), MEMBER.replace(b'"bio":', b'"bio":"x","bio":'))
    for field in ["username", "email", "bio", "image"]:
        for value in [None, 1, False]:
            session = deepcopy(REFERENCE["session"])
            session["user"][field] = value
            yield wire(session)
        session = deepcopy(REFERENCE["session"])
        del session["user"][field]
        yield wire(session)


def submit_article(click, wait, ev, expected):
    click("記事を書く")
    wait("document.querySelector('#title')")
    ev("""['title','description','body'].forEach(id=>{
      const el=document.getElementById(id); el.value='test';
      el.dispatchEvent(new Event('input',{bubbles:true}));
    })""")
    click("記事を送信")
    wait(f"document.querySelector('.editor [role=status]')?.textContent.startsWith('HTTP {expected} ')")


def browser(root, profile, port, tab, until, chrome):
    with gateway(root, profile, port, AuthGateway) as web:
        web.faults, web.requests, web.results, web.followed = {}, [], [], 0
        with tab(chrome, root / "auth-chrome", web.origin) as ev:
            def wait(expr, seconds=7):
                try:
                    until(lambda: ev("Boolean(" + expr + ")"), seconds)
                except AssertionError:
                    print(expr, ev("document.body?.innerText"), web.results[-4:], flush=True)
                    raise

            def click(text):
                ev(f"[...document.querySelectorAll('button,a')].find(b=>b.textContent==={json.dumps(text)}).click()")

            def settle():
                ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
                wait("window.settled")

            def current():
                return ev("document.querySelector('.session-state')?.textContent")

            def outcome():
                return ev("document.querySelector('.session-result')?.textContent")

            def done():
                wait("[...document.querySelectorAll('.session button')].some(b=>b.textContent==='状態を再確認')")

            def check(signed):
                done()
                assert current() == ("ログイン中" if signed else "未ログイン"), current()
                assert ev("document.querySelector('.session-name')?.textContent") == ("local_writer" if signed else None)
                assert ev("!!document.querySelector('.session a')") != signed
                assert ev("document.cookie.split('; ').map(x=>x.split('=')[0])") == [XSRF]

            def paths(before):
                return [path for _, path, _ in web.requests[before:]]

            def login(deny=False):
                before = len(web.requests)
                click("試験用ログイン")
                wait("location.pathname==='/api/auth/local-consent' && document.links.length===3")
                click("キャンセル" if deny else "ログインする")
                wait("location.pathname==='/login' && !!document.querySelector('app-session')" if deny else
                     "location.pathname==='/' && !!document.querySelector('app-session')")
                check(not deny)
                callback = "/api/auth/callback?error=access_denied" if deny else CALLBACK
                assert paths(before) == [LOGIN, CONSENT, callback, SESSION], paths(before)
                assert web.results[-4:] == [(LOGIN, 302), (CONSENT, 200), (callback, 302), (SESSION, 200)]
                if deny:
                    assert ev("location.search") == "?error=access_denied"
                    assert ev("!!document.querySelector('[role=alert]')")
                else:
                    assert set(web.requests[-1][2]) == {CSRF, XSRF, ACCESS, REFRESH}

            def logout():
                before = len(web.requests)
                click("ログアウト")
                until(lambda: len(web.requests) >= before + 2)
                done()
                assert paths(before) == [LOGOUT, SESSION]
                return outcome()

            check(False)
            assert paths(0) == [SESSION] and not web.requests[0][2]
            login(True)
            login()
            assert "応答を確認" in logout()
            check(False)
            assert set(web.requests[-1][2]) == {CSRF, XSRF}
            login()
            invalid = list(invalid_sessions())
            for fault in [(200, MIME, data) for data in invalid] + [
                (200, "text/plain", MEMBER), (201, MIME, MEMBER), (500, MIME, b"{}"), "disconnect", 302
            ]:
                web.faults[SESSION] = fault
                before = len(web.requests)
                click("状態を再確認")
                until(lambda: len(web.requests) > before)
                done()
                assert not ev("document.querySelector('.session-name,.session a')!=null")
                assert current() not in ("ログイン中", "未ログイン")
            web.faults.clear()
            click("状態を再確認")
            check(True)
            # No readable token: do not send or retry the POST.
            ev("document.cookie='XSRF-TOKEN=; Max-Age=0; Path=/'")
            before = len(web.requests)
            click("ログアウト")
            check(True)
            assert "送信できません" in outcome() and paths(before) == [SESSION]
            ev("document.cookie='XSRF-TOKEN=bad; Path=/'")
            assert "HTTP 403" in logout()
            check(True)

            for fault in [(200, MIME, b""), (200, MIME, b"{"), (200, MIME, b'{"success":false}'),
                          (200, MIME, b'{"success":true,"extra":1}'), (200, MIME, b'{"success":null}'),
                          (200, "text/plain", SUCCESS), (201, MIME, SUCCESS), (204, "", b""), (500, MIME, b"{}")]:
                web.faults[LOGOUT] = fault
                assert "応答形式" in logout()
                check(True)
            for status in [400, 401, 403, 413, 415, 500]:
                web.faults[LOGOUT] = (status, MIME, wire({"errorCode": "", "message": "error"}))
                assert f"HTTP {status} ログアウトに失敗" in logout()
                check(True)
            for fault in [301, 302, 303, 307, 308, "disconnect"]:
                web.faults[LOGOUT] = fault
                assert "未確認" in logout()
                check(True)
            assert web.followed == 0
            web.faults[SESSION] = "disconnect"
            assert "未確認" in logout()
            assert "確認できません" in current() and not ev("!!document.querySelector('.session-name')")
            web.faults.clear()
            click("状態を再確認")
            check(True)
            print(profile, "Chrome login, refusal, 302, logout,", len(invalid),
                  "bad sessions, status, XSRF, failed recheck, no redirect/replay OK", flush=True)

            observe_abort(ev)
            before = len(web.requests)
            with pause(web, SESSION, True) as d:
                click("状態を再確認")
                assert d.started.wait(5)
                wait("window.reading")
                click("照会取消")
                done()
                assert "未確認" in current() and ev("aborts") == 1
                web.faults.pop(SESSION)
                click("状態を再確認")
                check(True)
            settle()
            assert paths(before) == [SESSION, SESSION]
            check(True)
            for partial in (False, True):
                before, aborts = len(web.requests), ev("aborts")
                with pause(web, LOGOUT, partial) as d:
                    click("ログアウト")
                    assert d.started.wait(5)
                    if partial:
                        wait("window.reading")
                    assert not ev("!!document.querySelector('.session-name')")
                    ev("""(()=>{const b=document.querySelector('.session button'); b.click(); b.click()})()""")
                    wait(f"aborts==={aborts+1}")
                    check(not partial)
                    assert "結果は未確認" in outcome()
                settle()
                assert paths(before) == [LOGOUT, SESSION]
                check(not partial)
                assert (ACCESS in web.requests[-1][2]) != partial
            login()
            observe_abort(ev)
            before = len(web.requests)
            with pause(web, LOGOUT, True) as d:
                click("ログアウト")
                assert d.started.wait(5)
                wait("window.reading")
                click("記事を書く")
                wait("!document.querySelector('app-session') && aborts===1")
            settle()
            assert paths(before) == [LOGOUT]
            click("一覧に戻る")
            check(False)
            assert paths(before) == [LOGOUT, SESSION]
            login()
            observe_abort(ev)
            before = len(web.requests)
            with pause(web, LOGOUT, False) as d:
                click("ログアウト")
                assert d.started.wait(5)
                wait("aborts===1", 20)
                check(True)
                assert "未確認" in outcome()
            settle()
            assert paths(before) == [LOGOUT, SESSION]
            assert "応答を確認" in logout()
            check(False)
            # Exercise a real protected write on both sides of the session change.
            for signed, expected in [(False, 401), (True, 201)]:
                if signed:
                    login()
                before = len(web.requests)
                submit_article(click, wait, ev, expected)
                assert web.results[-1] == ("/api/articles", expected)
                assert set(web.requests[-1][2]) == ({CSRF, XSRF, ACCESS} if signed else {CSRF, XSRF})
                click("一覧に戻る")
                check(signed)
                assert paths(before) == ["/api/articles", SESSION]
            # Only the '/' pending cookie is in the logout scope. The narrower
            # one is still sent to check-session and never visible from '/'.
            ev("document.cookie='pending-registration=wide; Path=/'")
            ev("document.cookie='pending-registration=narrow; Path=/api/auth'")
            assert "応答を確認" in logout()
            check(False)
            assert web.requests[-2][2].count(PENDING) == 2
            assert web.requests[-1][2].count(PENDING) == 1
            ev("document.cookie='pending-registration=; Max-Age=0; Path=/api/auth'")
            click("状態を再確認")
            check(False)
            assert set(web.requests[-1][2]) == {CSRF, XSRF}
            assert sum(path == "/api/articles" for _, path, _ in web.requests) == 2
            print(profile, "Chrome protected article 401/201, no replay and scoped cookie deletion OK", flush=True)
            assert not web.followed and len(web.requests) == len(web.results)
            print(profile, "Chrome stale read, double cancel before headers / mid-body, disposal,",
                  "15s timeout, recovery and request counts OK", flush=True)


if __name__ == "__main__":
    run_checks(__doc__, native_cases, browser)
    scoped_cases(native_cases)
