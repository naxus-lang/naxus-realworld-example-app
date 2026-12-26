"""Exercise the local pending-registration protocol, including uncertain writes."""
from contextlib import contextmanager
import json

from check_auth import AuthGateway, NativeSession, pause, scoped_cases
from check_auth import ACCESS, CONSENT, CSRF, LOGIN, LOGOUT, PENDING, REFRESH, XSRF
from check_create_article import SESSION, wire
from check_edit_article import run_checks
from check_tags import Delay, MIME, observe_abort
from check_workspace import ROOT
from tags_server import Gateway, gateway

LOOKUP = "/api/auth/pending-registration"
REGISTER = "/api/auth/register"
BEGIN = "/api/auth/callback?code=new"
FIXED = json.loads((ROOT / "tools/fixtures/registration.json").read_text())
ACCOUNT = {"username": "new_writer"}
SUCCESS = wire(FIXED["register"])
EMAIL = wire(FIXED["pending"])


def native_cases(port, profile, *, scoped=False):
    call = NativeSession(port, scoped, FIXED)
    jar = call.jar

    def post(body, status, expected=None, **kwargs):
        raw = body if isinstance(body, bytes) or body is None else wire(body)
        return call(REGISTER, status, data=raw, method="POST", expected=expected, **kwargs)

    def begin():
        call(BEGIN, 302, fields=(XSRF, PENDING), location="/register")
        call(LOOKUP, expected="pending")

    call(SESSION, expected="anon", fields=(CSRF, XSRF))
    call(LOOKUP)
    post(ACCOUNT, 400, "no-cookie")
    invalid = dict(jar, **{PENDING: "invalid"})
    call(LOOKUP, send=invalid)
    post(ACCOUNT, 401, "invalid-cookie", send=invalid)
    begin()
    call(SESSION, expected="anon")
    pending = jar[PENDING]
    duplicate = dict(jar, **{PENDING: pending+"; "+PENDING+"="+pending})
    call(LOOKUP, send=duplicate)
    post(ACCOUNT, 400, "no-cookie", send=duplicate)
    for token in [False, "wrong"]:
        assert post(ACCOUNT, 403, token=token, fields=())["errorCode"] == "FORBIDDEN"
    for key in [CSRF, XSRF]:
        post(ACCOUNT, 403, send={k:v for k,v in jar.items() if k != key}, fields=())
    for value, case in [("", "blank"), ("x", "short"), ("ab!", "bad"), ("!", "both"), (4, "num"),
                        (None, "nul"), ([], "num"), ({}, "num"), (False, "num"), ("日本語", "bad"),
                        ("𠮷𠮷", "both"), (" abc ", "bad"), ("abc\n", "bad")]:
        post({"username": value}, 422, case)
    for body in [{}, [], None, {"other": "x"}]:
        post(body, 422, "absent")
    for name in ["reader", "writer", "local_writer"]:
        post({"username": name}, 409, "dup")
    for body in [b"{", b"null", b"3", b'"value"', b"{} trailing", b"\xff", b'{"username":"a\x00b"}',
                 br'{"username":"bad\u0000"}', br'{"username":"a","\u0075sername":"b"}',
                 br'{"username":"\ud800"}', b"[" * 33 + b"]" * 33]:
        post(body, 400, fields=())
    for mime in [None, "application/jsonp", "text/plain"]:
        post(ACCOUNT, 415, mime=mime, fields=())
    post(b"{}".ljust(102401), 413, fields=())
    post({"username": "a"*2039}, 413)
    assert jar[PENDING] == pending
    call(LOOKUP, expected="pending")
    call(SESSION, expected="anon")
    issued = (XSRF, "-"+PENDING, ACCESS, REFRESH)
    post(dict(ACCOUNT, extra=1), 201, "register", fields=issued)
    assert set(jar) == {CSRF, XSRF, ACCESS, REFRESH}
    call(LOOKUP)
    call(SESSION, expected="session")
    for key in [ACCESS, REFRESH]:
        call(SESSION, expected="session", send={k:v for k,v in jar.items() if k != key})
    post(ACCOUNT, 400, "no-cookie")
    replay = dict(jar, **{PENDING: pending})
    post(ACCOUNT, 409, "dup", send=replay)
    post({"username": "other"}, 409, "taken-email", send=replay)
    for name in ["a_2", "A1_b", "a"*2038]:
        call(LOGOUT, method="POST", data=b"{}", fields=(XSRF, "-"+ACCESS, "-"+REFRESH, "-"+PENDING))
        call(SESSION, expected="anon")
        begin()
        result = post({"username": name}, 201, fields=issued)
        assert result["username"] == call(SESSION)["user"]["username"] == name
    print(profile, "Domain+Secure" if scoped else "host-only", call.count,
          "Native pending, validation order, conflicts, register, attributes, logout and session OK", flush=True)


class RegistrationGateway(AuthGateway):
    delayed_write = REGISTER
    accepted = 201

    def forward_response(self, status, headers, raw):
        if self.server.faults.get(self.path) == "corrupt-after-commit":
            assert self.path == REGISTER and status == 201
            self.server.results.append((self.path, status))
            return Gateway.forward_response(self, status, headers, b"{")
        return super().forward_response(status, headers, raw)

    def verify_write(self, data):
        if self.path != REGISTER:
            return super().verify_write(data)
        obj = json.loads(data)
        assert list(obj) == ["username"] and isinstance(obj["username"], str)
        self.server.submissions.append(obj["username"])


class Page:
    def __init__(self, web, ev, until):
        self.web, self.ev, self.until = web, ev, until

    def wait(self, expr, seconds=8):
        try:
            self.until(lambda: self.ev("Boolean(" + expr + ")"), seconds)
        except AssertionError:
            print(expr, self.ev("document.body?.innerText"), self.web.results[-6:], flush=True)
            raise

    def click(self, label):
        self.ev(f"[...document.querySelectorAll('button,a')].find(b=>b.textContent==={json.dumps(label)}).click()")

    def settle(self):
        self.ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
        self.wait("window.settled")

    def paths(self, start):
        return [p for _, p, _ in self.web.requests[start:]]

    def home(self, name=None):
        state = "ログイン中" if name else "未ログイン"
        self.wait(f"location.pathname==='/' && document.querySelector('.session-state')?.textContent==='{state}'")
        assert self.ev("document.querySelector('.session-name')?.textContent") == name
        self.hidden()

    def hidden(self):
        assert self.ev("document.cookie.split('; ').map(c=>c.split('=')[0])") == [XSRF]

    def ready(self):
        self.wait("location.pathname==='/register' && [...document.querySelectorAll('.registration button')].some(b=>b.textContent==='状態を再確認')")
        self.hidden()

    def pending(self, email="new@example.invalid"):
        self.ready()
        self.wait("!!document.querySelector('#username')")
        assert self.ev("document.querySelector('.email').textContent") == email

    def begin(self, email="new@example.invalid"):
        start = len(self.web.requests)
        self.click("試験用ログイン")
        self.wait("location.pathname==='/api/auth/local-consent' && !!document.links.length")
        self.click("新規登録に進む")
        self.pending(email)
        assert self.paths(start) == [LOGIN, CONSENT, BEGIN, LOOKUP], self.paths(start)
        assert self.web.results[-4:] == [(LOGIN, 302), (CONSENT, 200), (BEGIN, 302), (LOOKUP, 200)]
        assert set(self.web.requests[-1][2]) == {CSRF, XSRF, PENDING}

    def type(self, value):
        self.ev(f"""(()=>{{let e=document.querySelector('#username'); e.value={json.dumps(value)};
                  e.dispatchEvent(new Event('input',{{bubbles:true}}))}})()""")

    def submit(self, name):
        self.type(name)
        start = len(self.web.requests)
        self.ev("(()=>{let b=document.querySelector('.registration .action'); b.click(); b.click()})()")
        self.until(lambda: len(self.web.requests) > start, 5)
        return start

    def result(self):
        return self.ev("document.querySelector('.registration .result')?.textContent")

    def status(self):
        return self.ev("document.querySelector('.registration [role=status]')?.textContent")

    def failure(self, name, contains, email="new@example.invalid"):
        start = self.submit(name)
        self.until(lambda: len(self.web.requests) >= start+3)
        self.pending(email)
        assert contains in self.result(), self.result()
        assert self.paths(start) == [REGISTER, SESSION, LOOKUP]
        assert self.ev("document.querySelector('#username').value") == name
        assert self.web.submissions[-1] == name

    def success(self, name):
        start = self.submit(name)
        self.home(name)
        assert self.paths(start) == [REGISTER, SESSION]
        assert self.web.results[-2:] == [(REGISTER, 201), (SESSION, 200)]
        assert set(self.web.requests[-2][2]) == {CSRF, XSRF, PENDING}
        assert set(self.web.requests[-1][2]) == {CSRF, XSRF, ACCESS, REFRESH}
        assert self.web.submissions[-1] == name

    def observe(self):
        if self.ev("!!window.originalFetch"):
            self.ev("window.aborts=0; window.reading=false")
        else:
            observe_abort(self.ev)

    def cancel(self, name, partial, email="new@example.invalid"):
        self.observe()
        with pause(self.web, REGISTER, partial) as delay:
            start = self.submit(name)
            assert delay.started.wait(5)
            if partial:
                self.wait("window.reading")
            self.ev("(()=>{let b=document.querySelector('.registration button'); b.click(); b.click()})()")
            self.wait("aborts===1")
            if partial:
                self.wait("document.querySelector('.registration [role=status]')?.textContent.includes('ログイン中')")
                assert self.status() == name + " としてログイン中"
                assert not self.ev("!!document.querySelector('#username,.registration .email')")
            else:
                self.pending(email)
            assert "登録結果は未確認" in self.result()
        self.settle()
        assert self.paths(start) == ([REGISTER, SESSION] if partial else [REGISTER, SESSION, LOOKUP])
        assert (ACCESS in self.web.requests[start+1][2]) == partial
        assert "登録結果は未確認" in self.result()


@contextmanager
def test_page(root, profile, port, tab, until, chrome, handler=RegistrationGateway):
    with gateway(root, profile, port, handler) as web:
        web.faults, web.requests, web.results, web.followed, web.submissions = {}, [], [], 0, []
        with tab(chrome, root / "registration-chrome", web.origin) as ev:
            yield Page(web, ev, until)


def invalid_success():
    for raw in [b'', b'{', b'null', b'[]', b'{}', SUCCESS.replace(b'"id":', b'"id":"old","id":')]:
        yield raw
    for key in ("username", "id", "email"):
        for value in [None, False, 12, ""]:
            yield wire(dict(FIXED["register"], **{key:value}))
        row = FIXED["register"].copy()
        del row[key]
        yield wire(row)
    yield wire(dict(FIXED["register"], username="different"))
    yield wire(dict(FIXED["register"], email="different@example.invalid"))
    yield wire(dict(FIXED["register"], extra=1))


def failures(page, profile):
    web, ev = page.web, page.ev
    bad_lookup = [b"", b"{", b"null", b"[]", b"{}", b'{"email":""}', b'{"email":null}',
                  b'{"email":2}', b'{"email":false}', b'{"email":"a","email":"b"}', b'{"email":"a","x":1}']
    for fault in [(200, MIME, raw) for raw in bad_lookup] + [
            (200, "text/plain", EMAIL), (201, MIME, EMAIL), (204, "", b""), (500, MIME, b"{}"), 302, "disconnect"]:
        web.faults[LOOKUP] = fault
        start = len(web.requests)
        page.click("状態を再確認")
        page.until(lambda: len(web.requests) > start)
        page.ready()
        assert not ev("!!document.querySelector('#username,.registration .email')")
        assert page.status() != "保留中の登録はありません", (fault, page.status())
        assert page.paths(start) == [LOOKUP]
    web.faults.clear()
    page.click("状態を再確認")
    page.pending()
    ev("document.cookie='XSRF-TOKEN=; Max-Age=0; Path=/'")
    start = page.submit("unsent")
    page.pending()
    assert page.paths(start) == [LOOKUP] and "送信できません" in page.result()
    ev("document.cookie='XSRF-TOKEN=bad; Path=/'")
    page.failure("bad_csrf", "HTTP 403")
    invalid = list(invalid_success())
    for fault in [(201, MIME, raw) for raw in invalid] + [
            (200, MIME, SUCCESS), (201, "text/plain", SUCCESS), (204, "", b""), (422, MIME, b'{"errors":[]}'),
            (409, MIME, b'{"message":"wrong"}'), (500, MIME, b'{')]:
        web.faults[REGISTER] = fault
        page.failure("new_writer", "応答形式")
    for status, case in [(400, "no-cookie"), (401, "invalid-cookie"), (409, "taken-email")]:
        web.faults[REGISTER] = (status, MIME, wire(FIXED[case]))
        page.failure("new_writer", "HTTP " + str(status))
    for fault in [301, 302, 303, 307, 308, "disconnect"]:
        web.faults[REGISTER] = fault
        page.failure("new_writer", "未確認")
    assert not web.followed
    for raw in [b"{}", b'{"authenticated":true}', b'{"authenticated":false,"user":null}', b'null']:
        web.faults[SESSION] = (200, MIME, raw)
        start = page.submit("new_writer")
        page.ready()
        assert "未確認" in page.status() and not ev("!!document.querySelector('#username')")
        assert page.paths(start) == [REGISTER, SESSION]
        del web.faults[SESSION]
        page.click("状態を再確認")
        page.pending()
        assert page.paths(start) == [REGISTER, SESSION, SESSION, LOOKUP]
    web.faults.clear()
    print(profile, "Chrome invalid lookup", len(bad_lookup), "invalid 201", len(invalid),
          "errors, stale data, XSRF, failed recheck and refused redirects OK", flush=True)


def recovery(page, profile):
    web, ev = page.web, page.ev
    page.observe()
    for partial in [False, True]:
        start = len(web.requests)
        page.observe()
        with pause(web, LOOKUP, partial, b'{"email":"stale@example.invalid"}') as delay:
            page.click("状態を再確認")
            assert delay.started.wait(5)
            if partial:
                page.wait("window.reading")
            page.click("照会取消")
            page.ready()
            assert ev("aborts") == 1 and "未確認" in page.status()
            del web.faults[LOOKUP]
            page.click("状態を再確認")
            page.pending()
        page.settle()
        page.pending()
        assert page.paths(start) == [LOOKUP, LOOKUP]
    page.observe()
    with pause(web, REGISTER, False) as delay:
        start = page.submit("timeout_name")
        assert delay.started.wait(5)
        page.wait("aborts===1", 20)
        page.pending()
        assert "未確認" in page.result()
    assert page.paths(start) == [REGISTER, SESSION, LOOKUP]
    web.faults[REGISTER] = "corrupt-after-commit"
    start = page.submit("committed")
    page.wait("document.querySelector('.registration [role=status]')?.textContent.includes('ログイン中')")
    assert "未確認" in page.result() and "committed" in page.status()
    assert page.paths(start) == [REGISTER, SESSION]
    web.faults.clear()
    page.click("ホームに戻る")
    page.home("committed")
    page.click("ログアウト")
    page.home()

    for partial in (False, True):
        page.begin()
        page.observe()
        with pause(web, REGISTER, partial) as delay:
            start = page.submit("disposed")
            assert delay.started.wait(5)
            if partial:
                page.wait("window.reading")
            page.click("ホームに戻る")
            page.home("disposed" if partial else None)
            assert ev("aborts") == 1
        page.settle()
        assert page.paths(start) == [REGISTER, SESSION]
        if not partial:
            page.click("登録を再開")
            page.pending()
            page.click("ホームに戻る")
            page.home()
    assert len(web.submissions) == sum(path == REGISTER for _, path, _ in web.requests)
    assert len(web.requests) == len(web.results)
    print(profile, "Chrome lookup cancels, late response, 15s timeout, malformed committed result,",
          "disposal and no replay OK", flush=True)


def browser(root, profile, port, tab, until, chrome):
    with test_page(root, profile, port, tab, until, chrome) as page:
        web, ev = page.web, page.ev
        page.home()
        page.click("登録を再開")
        page.ready()
        assert page.status() == "保留中の登録はありません"
        assert not ev("!!document.querySelector('#username')")
        page.click("ホームに戻る")
        page.home()
        page.begin()
        page.failure("x", "USERNAME_TOO_SHORT")
        page.failure("reader", "USERNAME_ALREADY_EXISTS")
        page.failure('日"\\+#', "USERNAME_INVALID_FORMAT")
        failures(page, profile)
        page.success("new_writer")
        page.click("ログアウト")
        page.home()
        print(profile, "Chrome registration, no pending, 422/409, 201, check-session, logout OK", flush=True)
        page.begin()
        page.cancel("first_user", False)
        page.cancel("second_user", True)
        page.click("ホームに戻る")
        page.home("second_user")
        print(profile, "Chrome two cancellation points OK", flush=True)
        page.click("ログアウト")
        page.home()
        page.begin()
        recovery(page, profile)


if __name__ == "__main__":
    run_checks(__doc__, native_cases, browser)
    scoped_cases(native_cases)
