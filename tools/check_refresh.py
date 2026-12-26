"""Check explicit refresh, the /me guard, and passive recovery in an isolated browser."""
from contextlib import contextmanager
import json

from check_auth import ACCESS, CSRF, LOGOUT, PENDING, REFRESH, XSRF, NativeSession, pause, scoped_cases, submit_article
from check_create_article import CALLBACK, SESSION, wire
from check_edit_article import run_checks
from check_registration import BEGIN, REGISTER, RegistrationGateway, Page
from check_tags import MIME
from check_workspace import ROOT
from tags_server import Gateway, gateway

RENEW = "/api/auth/refresh"
ME = "/api/auth/me"
FIXED = json.loads((ROOT / "tools/fixtures/refresh.json").read_text())
ISSUE = (XSRF, ACCESS)
CLEAR = (XSRF, "-"+ACCESS, "-"+REFRESH, "-"+PENDING)


def native_cases(port, profile, *, scoped=False):
    call = NativeSession(port, scoped, FIXED)
    jar = call.jar

    def renew(status=200, expected="explicit", fields=ISSUE, data=b"{}", **kwargs):
        return call(RENEW, status, method="POST", data=data, expected=expected, fields=fields, **kwargs)

    def omit(key):
        return {k:v for k,v in jar.items() if k != key}

    def duplicate(key):
        return dict(jar, **{key:jar[key]+"; "+key+"="+jar[key]})

    call(ME, 401, expected="guest", fields=(CSRF, XSRF))
    renew(401, "missing", (XSRF,))
    call(BEGIN, 302, fields=(XSRF, PENDING), location="/register")
    call(ME, 401, expected="guest")
    renew(401, "missing", (XSRF,))
    account = call(REGISTER, 201, data=wire({"username": "new_writer"}), method="POST",
                   fields=(XSRF, "-"+PENDING, ACCESS, REFRESH), expected="register")
    original = jar.copy()

    def me(fields=(XSRF,), **kwargs):
        result = call(ME, expected="both", fields=fields, **kwargs)
        assert result["id"] == account["id"]

    call(SESSION, expected="signed")
    me()
    me(send=omit(REFRESH))
    me(send=dict(jar, **{REFRESH:"invalid"}))
    renew(401, "missing", (XSRF,), send=omit(REFRESH))
    renew(401, "missing", (XSRF,), send=duplicate(REFRESH))
    renew(401, "missing", (XSRF,), send=dict(jar, **{REFRESH:""}))
    assert jar == original
    renew()
    jar.pop(ACCESS)
    call(SESSION, expected="signed")
    assert ACCESS not in jar
    me(ISSUE)
    me()
    for invalid in ["", "bad", "fixture-a-x", "fixture-a-bad!", jar[REFRESH]]:
        jar[ACCESS] = invalid
        me(ISSUE)
        assert jar == original
    me(ISSUE, send=duplicate(ACCESS))
    call(ME, 401, expected="guest", send=dict(duplicate(REFRESH), **{ACCESS:"bad"}))
    jar.pop(ACCESS)
    renew()
    me()
    for body in [b"[]", None, b"", b'{"username":"other"}', b"{}".ljust(102400)]:
        renew(data=body)
    for body in [b"null", b"{", b" ", b"3", b"false", b'"x"', b"{} trailing", b"\xff", b"[\0]"]:
        renew(400, None, (), data=body)
    for mime in [None, "text/plain", "application/jsonp"]:
        renew(415, None, (), mime=mime)
    renew(413, None, (), data=b"{}".ljust(102401))
    for token in [False, "bad"]:
        assert renew(403, None, (), token=token)["errorCode"] == "FORBIDDEN"
    for key in (CSRF, XSRF):
        for cookies in (duplicate(key), omit(key)):
            renew(403, None, (), send=cookies)
    assert jar == original
    for bad in ("bad", "fixture-r-a", "fixture-r-a!b", original[ACCESS]):
        jar.update(original)
        jar[REFRESH] = bad
        jar[PENDING] = "pending"
        me()
        jar[ACCESS] = "invalid"
        call(ME, 401, expected="guest")
        call(SESSION, expected="anon")
        jar[ACCESS] = original[ACCESS]
        renew(403, None, (), token=False)
        renew(401, "invalid", CLEAR)
        assert set(jar) == {CSRF, XSRF}
        call(SESSION, expected="anon")
    # Mixed fixture identities distinguish priority even when both cookies are valid.
    call(CALLBACK, 302, location="/", fields=(XSRF, ACCESS, REFRESH))
    existing = jar.copy()
    jar[REFRESH] = original[REFRESH]
    assert call(ME)["username"] == "local_writer"
    renew()
    me()
    jar.update(existing)
    jar.pop(ACCESS)
    assert call(ME, fields=ISSUE)["username"] == "local_writer"
    assert jar == existing
    renew()
    call(LOGOUT, method="POST", data=b"{}", fields=CLEAR)
    call(ME, 401, expected="guest")
    renew(401, "missing", (XSRF,))
    print(profile, "Domain+Secure" if scoped else "host-only", call.count,
          "Native refresh and guard, identity, cookie scope/order, XSRF and failure paths OK", flush=True)


class RefreshGateway(RegistrationGateway):
    def verify_write(self, data):
        if self.path == RENEW:
            assert data == b"{}"
            return
        super().verify_write(data)

    def forward_response(self, status, headers, raw):
        if self.path in (SESSION, ME, RENEW):
            fields = []
            for k, v in headers:
                if k.lower() == "set-cookie":
                    key, val = v.split(";", 1)[0].split("=", 1)
                    if key in (ACCESS, REFRESH, PENDING):
                        fields.append(key if val else "-"+key)
            if self.path == SESSION:
                assert not fields
            else:
                self.server.changes.append((self.path, status, tuple(fields)))
                self.delayed_write = self.path  # Withhold real headers even for GET /me.
                self.accepted = self.server.delay_status
                if self.server.faults.get(self.path) == "corrupt-after-headers":
                    self.server.results.append((self.path, status))
                    return Gateway.forward_response(self, status, headers, b"{")
        super().forward_response(status, headers, raw)


LABEL = {ME:"利用者を照会", RENEW:"セッションを更新"}
CONFIRMED = {ME:"名前が一致しました", RENEW:"セッション更新応答を確認しました"}


class SessionPage(Page):
    def __init__(self, web, ev, until, command):
        super().__init__(web, ev, until)
        self.command = command
        self.name = "new_writer"

    def change_cookie(self, key, invalid=False):
        # Change only isolated test cookies, without reading HttpOnly values.
        path = "/api/auth" if key == REFRESH else "/"
        if invalid:
            reply = self.command("Network.setCookie", url=self.web.origin, path=path,
                                 name=key, value="invalid", httpOnly=True, sameSite="Lax")
            assert reply["result"]["success"]
        else:
            reply = self.command("Network.deleteCookies", url=self.web.origin+path, name=key, path=path)
            assert "result" in reply

    def outcome(self):
        return self.ev("document.querySelector('.session-result')?.textContent")

    def submit_action(self, path):
        start = len(self.web.requests)
        self.ev("""(()=>{const b=[...document.querySelectorAll('.session button')]
              .find(n=>n.textContent===%s); b.click(); b.click()})()""" % json.dumps(LABEL[path]))
        self.until(lambda: len(self.web.requests) > start, 5)
        return start

    def action(self, path, expected=None, *, signed=True, status=200, fields=()):
        start = self.submit_action(path)
        self.until(lambda: len(self.web.requests) >= start+2)
        self.home(self.name if signed else None)
        assert self.paths(start) == [path, SESSION], self.paths(start)
        assert self.web.requests[start][0] == ("GET" if path == ME else "POST")
        assert self.web.changes[-1] == (path, status, fields), self.web.changes[-1]
        assert (expected or CONFIRMED[path]) in self.outcome(), (path, self.outcome())
        return self.web.requests[-1][2]

    def passive(self, has_access):
        start = len(self.web.requests)
        self.click("状態を再確認")
        self.until(lambda: len(self.web.requests) > start)
        self.home(self.name)
        assert self.paths(start) == [SESSION]
        assert (ACCESS in self.web.requests[-1][2]) == has_access

    def cancel_action(self, path, partial, *, clear=False, dispose=False, timeout=False):
        if clear:
            self.change_cookie(REFRESH, invalid=True)
        else:
            self.change_cookie(ACCESS)
        self.observe()
        self.web.delay_status = 401 if clear else 200
        with pause(self.web, path, partial) as d:
            start = self.submit_action(path)
            assert d.started.wait(5)
            assert self.web.changes[-1] == (path, self.web.delay_status, CLEAR[1:] if clear else (ACCESS,))
            if partial:
                self.wait("window.reading")
            assert not self.ev("!!document.querySelector('.session-name')")
            if dispose:
                self.click("記事を書く")
                self.wait("!document.querySelector('app-session') && aborts===1")
                assert self.paths(start) == [path]
                self.click("一覧に戻る")
            elif timeout:
                self.wait("aborts===1", 20)
            else:
                self.ev("(()=>{const b=document.querySelector('.session button'); b.click(); b.click()})()")
                self.wait("aborts===1")
            self.home(None if clear and partial else self.name)
            result = self.outcome()
            assert (result == "" if dispose else "結果は未確認" in result), result
        self.web.delay_status = 200
        self.settle()
        assert self.outcome() == result and self.ev("aborts") == 1
        assert self.paths(start) == [path, SESSION]
        sent = self.web.requests[-1][2]
        assert (ACCESS in sent) == (not partial if clear else partial), sent
        assert (REFRESH in sent) == (not (clear and partial)), sent


@contextmanager
def session_page(root, profile, port, tab, until, chrome, handler=RefreshGateway):
    with gateway(root, profile, port, handler) as web:
        web.faults, web.requests, web.results, web.followed, web.submissions = {}, [], [], 0, []
        web.changes, web.delay_status = [], 200
        with tab(chrome, root / "refresh-chrome", web.origin, commands=True) as (ev, command):
            yield SessionPage(web, ev, until, command)


def round_trip(page):
    page.action(ME)
    page.action(RENEW, fields=(ACCESS,))
    for path in (ME, RENEW):
        page.change_cookie(ACCESS)
        page.passive(False)
        sent = page.action(path, fields=(ACCESS,))
        assert ACCESS in sent and REFRESH in sent
        page.action(ME)
        page.change_cookie(ACCESS, invalid=True)
        page.action(path, fields=(ACCESS,))
        page.action(ME)
        for partial in (False, True):
            page.cancel_action(path, partial)
            page.action(ME, fields=() if partial else (ACCESS,))
    assert not page.web.followed


def invalid_responses(path):
    for raw in (b"", b"{", b"null", b"{}", b"[]"):
        yield (200, MIME, raw)
    item = FIXED["both" if path == ME else "explicit"]
    for key in item:
        for value in (None, 1, False, "", [], {}):
            yield (200, MIME, wire(dict(item, **{key:value})))
        yield (200, MIME, wire({k:v for k,v in item.items() if k != key}))
        yield (200, MIME, wire(item)[:-1] + b',"' + key.encode() + b'":' + wire(item[key]) + b'}')
    yield (200, MIME, wire(dict(item, extra=1)))
    yield (200, "text/plain", wire(item))
    yield (201, MIME, wire(item))
    yield (204, "", b"")
    yield (401, MIME, wire(FIXED["missing" if path == ME else "guest"]))
    yield (401, MIME, b'{"errorCode":"","message":"unexpected"}')
    yield (500, MIME, b'{"errorCode":null}')
    yield (500, MIME, b'{}')


def failures(page, profile):
    web = page.web
    start = len(web.requests)
    page.ev("document.cookie='XSRF-TOKEN=; Max-Age=0; Path=/'")
    page.submit_action(RENEW)
    page.home(page.name)
    assert page.paths(start) == [SESSION] and "送信できません" in page.outcome()
    page.ev("document.cookie='XSRF-TOKEN=bad; Path=/'")
    page.action(RENEW, "HTTP 403", status=403)
    web.faults[ME] = (200, MIME, wire({"id":"other", "username":"unconfirmed"}))
    page.action(ME, "一致しません")
    assert not page.ev("document.body.innerText.includes('unconfirmed')")
    web.faults.clear()
    for path in (ME, RENEW):
        fields = (ACCESS,) if path == RENEW else ()
        faults = list(invalid_responses(path))
        for fault in faults:
            web.faults[path] = fault
            page.action(path, "応答形式", fields=fields)
        for code in (400, 403, 413, 415, 500):
            web.faults[path] = (code, MIME, wire({"errorCode":"", "message":"error"}))
            page.action(path, "HTTP " + str(code), fields=fields)
            assert "失敗" in page.outcome()
        for fault in (301, 302, 303, 307, 308, "disconnect"):
            web.faults[path] = fault
            page.action(path, "未確認", fields=fields)
        assert web.followed == 0
        page.change_cookie(ACCESS)
        web.faults[path] = "corrupt-after-headers"
        assert ACCESS in page.action(path, "応答形式", fields=(ACCESS,))
        web.faults.clear()
        for fault in ("disconnect", (200, MIME, b"null")):
            web.faults[SESSION] = fault
            start = page.submit_action(path)
            page.until(lambda: len(web.requests) >= start+2)
            page.wait("[...document.querySelectorAll('.session button')].some(b=>b.textContent==='状態を再確認')")
            assert not page.ev("!!document.querySelector('.session-name,.session a')")
            assert page.paths(start) == [path, SESSION]
            web.faults.clear()
            page.passive(True)
            assert page.paths(start) == [path, SESSION, SESSION]
        print(profile, "Chrome", path, len(faults), "invalid responses, headers, recheck failure, no redirect/replay OK",
              flush=True)


def cancellation(page, profile):
    for path in (ME, RENEW):
        for partial in (False, True):
            page.cancel_action(path, partial, dispose=True)
        page.cancel_action(path, False, timeout=True)
        page.action(path, fields=(ACCESS,))
        # Cancelling the passive read itself must stop, even after a valid /me.
        page.observe()
        with pause(page.web, SESSION, True) as delay:
            start = page.submit_action(path)
            assert delay.started.wait(5)
            page.wait("window.reading && document.querySelector('.session button')?.textContent==='照会取消'")
            page.click("照会取消")
            page.wait("aborts===1 && document.querySelector('.session-state')?.textContent.includes('未確認')")
            assert not page.ev("!!document.querySelector('.session-name')")
        page.settle()
        assert page.paths(start) == [path, SESSION]
        page.passive(True)
        assert page.paths(start) == [path, SESSION, SESSION]
        print(profile, "Chrome", path, "disposal, timeout, cancel recheck and manual retry OK", flush=True)


def protected_write(page):
    for path in (ME, RENEW):
        page.change_cookie(ACCESS)
        for expected in (401, 201):
            start = len(page.web.requests)
            submit_article(page.click, page.wait, page.ev, expected)
            assert page.web.results[-1] == ("/api/articles", expected)
            sent = page.web.requests[-1][2]
            assert REFRESH not in sent and (ACCESS in sent) == (expected == 201)
            page.click("一覧に戻る")
            page.home(page.name)
            assert page.paths(start) == ["/api/articles", SESSION]
            if expected == 401:
                # The 401 did not refresh or replay the article. Ask for it explicitly.
                page.action(path, fields=(ACCESS,))


def rejected_renewal(page):
    # A valid access takes priority over a broken refresh, but explicit POST clears both.
    page.change_cookie(REFRESH, invalid=True)
    page.action(ME)
    page.cancel_action(RENEW, False, clear=True)
    page.action(ME)
    page.cancel_action(RENEW, True, clear=True)
    assert not page.web.followed


def existing(page):
    page.click("試験用ログイン")
    page.wait("location.pathname==='/api/auth/local-consent' && !!document.links.length")
    page.click("ログインする")
    page.name = "local_writer"
    page.home(page.name)


def unauthorized(page):
    existing(page)
    page.change_cookie(REFRESH)
    sent = page.action(RENEW, "Cookie がありません", status=401)
    assert ACCESS in sent and REFRESH not in sent
    page.action(ME)
    page.change_cookie(ACCESS)
    page.action(ME, "UNAUTHORIZED", signed=False, status=401)
    existing(page)
    page.change_cookie(REFRESH, invalid=True)
    sent = page.action(RENEW, "Cookie が無効", signed=False, status=401, fields=CLEAR[1:])
    assert set(sent) == {CSRF, XSRF}
    existing(page)
    page.change_cookie(REFRESH, invalid=True)
    page.change_cookie(ACCESS)
    sent = page.action(ME, "UNAUTHORIZED", signed=False, status=401)
    assert REFRESH in sent and ACCESS not in sent


def browser(root, profile, port, tab, until, chrome):
    with session_page(root, profile, port, tab, until, chrome) as page:
        page.home()
        page.begin()
        page.success(page.name)
        round_trip(page)
        print(profile, "Chrome explicit refresh, guard, passive reads and both cancellation points OK", flush=True)

        protected_write(page)
        print(profile, "Chrome protected writes 401 then 201 after each manual action, refresh path isolated OK", flush=True)
        failures(page, profile)
        cancellation(page, profile)
        rejected_renewal(page)
        unauthorized(page)
        assert not page.web.followed and len(page.web.requests) == len(page.web.results)
        print(profile, "Chrome missing/invalid refresh, 401 guard, both deletion cancels,",
              len(page.web.requests), "steps OK", flush=True)


if __name__ == "__main__":
    run_checks(__doc__, native_cases, browser)
    scoped_cases(native_cases)
