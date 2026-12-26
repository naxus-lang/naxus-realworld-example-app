"""POST and DELETE favorites against Native and the 2a8ad33 PostgreSQL responses."""
from copy import deepcopy
from http.client import HTTPConnection
import json
from urllib.parse import quote

from check_create_article import CALLBACK, prepare_editor, POST, fetch, malformed, session, wire
from check_edit_article import KEY as OWNED, MutationGateway, SPECIAL, run_checks
from check_tags import Delay, MIME, hold, observe_abort
from check_workspace import ROOT
from tags_server import gateway

REFERENCE = json.loads((ROOT / "tools/fixtures/article-favorite.json").read_text())
METHODS = ("POST", "DELETE")
PREFIX = POST + "/"
SUFFIX = "/favorite"
PATH = PREFIX + "last" + SUFFIX
URL = PREFIX + quote(SPECIAL, safe="") + SUFFIX


def native_cases(port, profile):
    jar = session(port)
    auth = {"Cookie": "; ".join(k + "=" + v for k, v in jar.items()), "X-xSrF-ToKeN": jar["XSRF-TOKEN"]}
    anonymous = dict(auth, Cookie="; ".join(k+"="+v for k, v in jar.items() if k != "access-token"))
    count = 0

    def send(method, status, *, body=None, path=PATH, mime=MIME, headers=auth):
        nonlocal count
        h = dict(headers)
        if body is not None and mime:
            h["content-TYPE"] = mime
        code, lines, raw = fetch(port, method, path, body, h)
        assert code == status, (method, path, status, code, raw[:180])
        count += 1
        if status == 404 and not raw:
            return
        assert any(k.lower() == "content-type" and v.startswith("application/json") for k, v in lines)
        result = json.loads(raw)
        if status == 200:
            assert sum(k.lower() == "set-cookie" for k, _ in lines) == 1
        else:
            assert isinstance(result["errorCode"], str) and result["message"]
        return result

    for method in METHODS:
        adding = method == "POST"
        body = b"{}" if adding else None
        for slug, base in (("last", 2), ("first", 0), ("second", 1), ("third", 1), ("nullable", 0)):
            for _ in range(2):
                result = send(method, 200, body=body, path=PREFIX + slug + SUFFIX)
                article = result["article"]
                assert article["slug"] == slug and article["favorited"] is adding
                assert article["favoritesCount"] == base + int(adding)
                if slug == "nullable":
                    assert article["description"] is None
                if slug in ("first", "last"):
                    article.update(slug=":slug", createdAt=":date", updatedAt=":date")
                    assert {"status": 200, "response": result} == REFERENCE[method + "-" + slug], article
        owned = send(method, 200, body=body, path=PREFIX + OWNED + SUFFIX)["article"]
        assert owned["slug"] == OWNED and owned["author"]["username"] == "local_writer"
        assert owned["favorited"] is adding and owned["favoritesCount"] == int(adding)
        assert owned["tagList"] == ["a", "b", "a"]
        assert send(method, 200, path=URL, body=body)["article"] == dict(owned, slug=SPECIAL)
        for ignored in (None, b"", b"{}", b"[1,{}]", b'{"favoritesCount":99,"favorited":false,"slug":"first"}',
                        b'{"a":1,"a":2}', b"["*32 + b"]"*32, b"{}".ljust(102400)):
            article = send(method, 200, body=ignored)["article"]
            assert article["slug"] == "last" and article["favorited"] is adding
            assert article["favoritesCount"] == 2 + int(adding)
        for bad in (b" ", b"null", b"false", b"1", b'"x"', b"{", b"[}", b"[]...", b"["*33 + b"]"*33, b'{"x":01}',
                    b'{"x":"\xff"}', br'{"x":"\ud800"}', b'{}\0'):
            error = send(method, 400, body=bad)
            assert error["errorCode"] == REFERENCE["POST-bad"]["response"]["errorCode"]
        for mime in (None, "application/jsonp", "text/plain", "application/json; charset=latin1"):
            send(method, 415, body=b"{}", mime=mime)
        assert REFERENCE["POST-large"]["status"] == 500
        send(method, 413, body=b"{}".ljust(102401))
        assert REFERENCE["POST-xsrf"]["status"] == 500
        for bad in [{}, {"Cookie": auth["Cookie"]}, dict(auth, **{"X-xSrF-ToKeN": "bad"}),
                    dict(auth, Cookie=auth["Cookie"] + "; XSRF-TOKEN=" + jar["XSRF-TOKEN"])]:
            assert send(method, 403, headers=bad, body=body)["errorCode"] == "FORBIDDEN"
        assert send(method, 401, headers=anonymous, body=body) == REFERENCE["POST-anonymous"]["response"]
        assert send(method, 404, path=PREFIX + "missing" + SUFFIX, body=body) == REFERENCE["POST-missing"]["response"]
        assert send(method, 200, path=URL.replace("%2B", "+"), body=body)["article"]["slug"] == SPECIAL
        assert send(method, 200, path=PATH + "?slug=first", body=body)["article"]["slug"] == "last"
        for slug in ("", ".", "..", "%2e.", "%00", "%FF", "%", "%GG", "first/", "first/favorite"):
            assert send(method, 404, path=PREFIX + slug + SUFFIX, body=body) is None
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
    for verb in ("GET", "PUT"):
        assert send(verb, 404) is None
    print(profile, count, "Native favorites, 6 duplicate header rejections OK", flush=True)


class FavoriteGateway(MutationGateway):
    def relay(self, data=None):
        if self.command == "POST":
            assert data == b"{}"
        return super().relay(data)


def response(method, **changes):
    base = deepcopy(REFERENCE[method + "-last"]["response"])
    base["article"]["slug"] = "last"
    base["article"].update(changes)
    return base


def browser(root, profile, port, tab, until, chrome):
    with gateway(root, profile, port, FavoriteGateway) as web:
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

            def change(value):
                ev(f"""(()=>{{const el=document.getElementById('favoriteSlug');el.value={json.dumps(value)};
                   el.dispatchEvent(new Event('input',{{bubbles:true}}))}})()""")

            def settle():
                ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
                wait("window.settled")

            def shown():
                return ev("document.querySelector('.favorite article')?.innerText")

            def complete():
                wait("document.querySelector('.favorite .submit')")
                return ev("document.querySelector('.favorite [role=status]').textContent")

            def send(label, expected):
                count = len(web.sent)
                click(label)
                until(lambda: len(web.sent) > count)
                result = complete()
                assert expected in result and len(web.sent) == count + 1, (label, result, expected)
                return result

            add, remove = "お気に入りに登録", "お気に入りを解除"
            wait("document.querySelector('app-tags li')")
            prepare_editor(ev, until)
            click("お気に入り")
            wait("document.querySelector('#favoriteSlug')")
            observe_abort(ev)
            for label in (add, remove):
                for slug in ("", ".", "..", "a\0b", "\ud800"):
                    change(slug)
                    click(label)
                    assert "識別子" in complete()
                change("last")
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
            for success in (False, True):
                change(SPECIAL)
                web.real_init = success
                web.init_fault = Delay(False, b'{"authenticated":true}')
                click(add)
                assert web.init_fault.started.wait(5)
                change("first")
                web.init_fault.finish.set()
                message = complete()
                web.init_fault = None
                if not success:
                    assert "準備に失敗" in message and not web.sent
                else:
                    assert "HTTP 200" in message and SPECIAL in shown()
                    assert web.sent == [("POST", URL, {})]
            assert "local_writer" in shown() and "Transport" in shown()
            change(OWNED)
            send(remove, "HTTP 200")
            assert "local_writer" in shown() and OWNED in shown()
            change("first")
            send(remove, "HTTP 200")
            assert "未登録" in shown() and "0 件" in shown()
            change("last")
            for method, label, state, total in (("POST", add, "登録済み", 3), ("DELETE", remove, "未登録", 2)):
                for _ in range(2):
                    send(label, "HTTP 200 last")
                    assert web.sent[-1] == (method, PATH, {} if label == add else None)
                    assert state in shown() and f"{total} 件" in shown() and "𠮷" in shown() and "writer" in shown()
                for exact in (9007199254740993, 2**63 - 1):
                    web.fault = 200, MIME, wire(response(method, favoritesCount=exact))
                    send(label, "HTTP 200 last")
                    assert f"{exact} 件" in shown()
                web.fault = None
                old = shown()
                change("missing")
                send(label, "HTTP 404 処理に失敗しました ARTICLE_NOT_FOUND")
                assert shown() == old
                change("last")
                for fault in (301, 302, 303, 307, 308, "disconnect"):
                    web.fault = fault
                    send(label, "結果は未確認")
                    assert old == shown()
                for status, code in ((400, ""), (401, "UNAUTHORIZED"), (403, "FORBIDDEN"), (413, ""), (415, ""),
                                     (500, "INTERNAL_SERVER_ERROR")):
                    web.fault = status, MIME, wire({"message": "error", "errorCode": code})
                    assert code in send(label, f"HTTP {status} 処理")
                    assert old == shown()
                web.fault = 422, MIME, wire({"errorCode": "VALIDATION_ERROR", "message": "error", "errors": []})
                send(label, "HTTP 422 入力")
                valid = wire(response(method))
                for fault in [(422, MIME, b"{}"), (400, MIME, b"{"), (500, "text/plain", b"error"),
                              (204, "", b""), (200, "text/plain", valid), (201, MIME, valid)]:
                    web.fault = fault
                    send(label, "応答形式")
                    assert old == shown()
                bad = list(malformed(response(method)))
                bad.extend([wire(response(method, slug="first")), wire(response(method, favorited=label != add)),
                            wire(response(method, favoritesCount=1.5)), wire(response(method, favorited=1))])
                if label == add:
                    bad.append(wire(response(method, favoritesCount=0)))
                for invalid in bad:
                    web.fault = 200, MIME, invalid
                    send(label, "応答形式")
                    assert old == shown()
                web.fault = None
                assert web.followed == 0 and ev("document.getElementById('favoriteSlug').value") == "last"
                print(profile, "Chrome", method, len(bad), "invalid articles, status, redirects, exact counts OK", flush=True)

                for partial in (False, True):
                    count = len(web.sent)
                    aborts = ev("aborts")
                    with hold(web, partial, valid) as delay:
                        click(label)
                        assert delay.started.wait(5) and web.accepted[-1] == 200
                        if partial:
                            wait("window.reading")
                        ev("""(()=>{const b=[...document.querySelectorAll('button')].find(b=>b.textContent==='送信取消');
                            b.click(); b.click()})()""")
                        wait(f"aborts==={aborts+1}")
                        assert old == shown() and "結果は未確認" in complete()
                        if partial:
                            web.fault = None
                            send(remove if label == add else add, "HTTP 200 last")
                            old = shown()
                            assert ("未登録" if label == add else "登録済み") in old
                    settle()
                    assert len(web.sent) == count + 1 + int(partial) and old == shown()
                    assert ("HTTP 200" if partial else "結果は未確認") in complete()
                aborts = ev("aborts")
                count = len(web.sent)
                with hold(web, True, valid) as delay:
                    click(label)
                    assert delay.started.wait(5)
                    wait("window.reading")
                    click("一覧に戻る")
                    wait(f"!document.querySelector('app-favorite-article') && aborts==={aborts+1}")
                settle()
                assert not shown() and len(web.sent) == count+1
                click("お気に入り")
                wait("document.querySelector('#favoriteSlug')")
                with hold(web, label == add, valid) as delay:
                    click(label)
                    assert delay.started.wait(5)
                    if label == add:
                        wait("window.reading")
                    wait(f"aborts==={aborts+2}", 20)
                    assert "結果は未確認" in complete()
                settle()
                assert len(web.sent) == count+2 and not shown()
                send(label, "HTTP 200 last")
            assert len(web.sent) == len(web.accepted) and web.followed == 0
            print(profile, len(web.sent), "Chrome mutations, bootstrap, double cancel, stale response, disposal,",
                  "timeout, recovery and no replay OK", flush=True)


if __name__ == "__main__":
    run_checks(__doc__, native_cases, browser)
