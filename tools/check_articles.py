"""GET /api/articles against anonymous PostgreSQL observations from 2a8ad33."""
import argparse
from contextlib import contextmanager
from copy import deepcopy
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
from tags_server import Gateway, gateway, get, native

API = "/api/articles"
FIXTURES = ROOT / "tools/fixtures"
PAGE = json.loads((FIXTURES / "articles.json").read_text())
ARTICLES = {a["slug"]: a for a in PAGE["articles"]}
CASES = {r["case"]: r for r in map(json.loads, (FIXTURES / "article-cases.jsonl").read_text().splitlines())}
ARCHIVE = ["defaultPage", "nextPage", "endPage"]
# These require a viewer or injected failures on the reference application.
REPLAY = ["viewer", "badRequest", "unexpected"]
UPPER = {"int32", "max32", "safe", "edge", "loss", "max64", "over64", "largeLimit", "skip32", "skip32next",
         "cap32", "safeLimit", "edgePlusTwo"}
DIFFER = UPPER | {"round", "tiny", "percent", "brokenUTF8", "withNullByte"}


def wire(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def validation(field, reason):
    return {"errorCode": "VALIDATION_ERROR", "message": "Validation Failed",
            "errors": [{"field": field, "code": field + " must " + reason}]}


def oracle(row):
    name = row["case"]
    if name in UPPER:
        return 422, validation(row["query"].split("=")[0], "not be greater than 2147483647")
    if name in {"round", "tiny"}:
        return 422, validation(row["query"].split("=")[0], "be an integer number")
    if name in {"percent", "brokenUTF8"}:
        return 400, {"errorCode": "VALIDATION_ERROR", "message": "Invalid query"}
    if name == "withNullByte":
        return 422, validation("tag", "be a string")
    if "body" in row:
        return row["status"], row["body"]
    return row["status"], {"articlesCount": row["count"], "articles": [ARTICLES[s] for s in row["slugs"]]}


def compare(port, row):
    status, content, body = get(port, API + ("?" + row["query"] if row["query"] else ""))
    expected, value = oracle(row)
    assert content.split(";")[0] == "application/json", (row["case"], content)
    # bool must not compare equal to int; reject duplicate JSON keys too.
    def unique(items):
        assert len(items) == len(dict(items)), items
        return dict(items)
    actual = json.loads(body, object_pairs_hook=unique)
    assert status == expected and json.dumps(actual, sort_keys=True) == json.dumps(value, sort_keys=True), (
        row["case"], status, actual, expected, value)


def native_cases(port, profile):
    assert len(CASES) == 69
    for name, row in CASES.items():
        if name not in REPLAY + ARCHIVE:
            compare(port, row)
    for n in (512, 1029):
        for query, expected in [("tag=" + "x" * n, "missing"), ("other=" + "x" * n + "&tag=a%2Bb", "encoded-plus")]:
            compare(port, dict(CASES[expected], query=query))
    for q, expected in [("limit=2.00e0", "hex"), ("limit=200e-2", "hex"),
                        ("limit=%E3%80%802%C2%A0", "hex"), ("limit=0.5", "negativeDecimal"),
                        ("offset=0e999999999999", "default"), ("limit=2147483647", "default"),
                        ("limit=2147483648", "cap32"), ("limit=4294967295", "cap32"),
                        ("offset=0x7fffffff", "max31"), ("offset=0x80000000", "int32"),
                        ("limit=2147483648e0", "cap32"),
                        ("offset=4294967296", "skip32"), ("limit=2e-9999999", "negativeDecimal"),
                        ("limit=1.1e1", "default"), ("tag=+a+b+", "missing")]:
        compare(port, dict(CASES[expected], query=q))
    assert get(port, API + "/other")[0] == 404
    print(profile, "Native", len(CASES) - len(REPLAY + ARCHIVE) - len(DIFFER),
          "reference matches,", len(DIFFER), "intentional differences, extra query cases OK", flush=True)


@contextmanager
def large_counts(profile):
    # These exact integers cross the real LLVM / HTTP / JS boundary.
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        copy_transport_fixture(root)
        path = root / "apps/server/articles/article-source.nx"
        source = path.read_text().replace("favoritesCount: 2,", "favoritesCount: 9007199254740993,")
        path.write_text(source.replace("articlesCount: matches.length()", "articlesCount: 9223372036854775807"))
        with native(root, profile) as port:
            yield port


def copies(root, profile):
    # Reject shallow aliases even if ordinary reads return the same output.
    path = root / "apps/server/articles/article-source.nx"
    saved = path.read_text()
    path.write_text(saved.replace("    return records;", """    last.tagList.add("must not leak");
    let copy = records[1];
    records[1] = copy;
    copy.tagList.add("also private");
    let snapshot = records[1];
    snapshot.tagList.add("independent");
    return records;"""))
    controller = root / "apps/server/articles/articles-controller.nx"
    original = controller.read_text()
    controller.write_text(original.replace("    let q = Http.queryValues(req.query);", """    let probe = Http.queryValues("x=a+b&%78=a%2Bb");
    if (probe.at("x", 1) != "a+b") { return Http.badRequest("index"); }
    let q = Http.queryValues(req.query);"""))
    try:
        with native(root, profile) as port:
            compare(port, CASES["default"])
    finally:
        path.write_text(saved)
        controller.write_text(original)
    print(profile, "Native list insertion, replacement, snapshot and query indexing OK", flush=True)


def archive(root, profile):
    # Add the same 16 older rows only to this disposable fixture.
    path = root / "apps/server/articles/article-source.nx"
    saved = path.read_text()
    rows = CASES["defaultPage"]["body"]["articles"][5:] + CASES["nextPage"]["body"]["articles"]
    block = ""
    for a in rows:
        block += '''    records.add(new ArticleDto {
      slug: "%s", title: "Archive", description: null, body: "body", tagList: new List<string> {},
      createdAt: "%s", updatedAt: "%s", favorited: false, favoritesCount: 0,
      author: new AuthorDto { username: "reader", bio: null, image: null, following: false }
    });
''' % (a["slug"], a["createdAt"], a["updatedAt"])
    path.write_text(saved.replace("    return records;", block + "    return records;"))
    try:
        with native(root, profile) as port:
            for key in ARCHIVE:
                compare(port, CASES[key])
    finally:
        path.write_text(saved)
    print(profile, "Native default limit 20, next and empty pages with total 21 OK", flush=True)


class ArticleGateway(Gateway):
    def do_GET(self):
        if self.path.partition("?")[0] != API:
            return super().do_GET()
        self.server.paths.append(self.path)
        fault = self.server.fault
        if fault is None:
            return super().do_GET()
        if fault == "disconnect":
            self.connection.shutdown(socket.SHUT_RDWR)
        elif isinstance(fault, Delay):
            fault.reply(self)
        else:
            self.reply(*fault)


def malformed():
    for section in ("page", "article", "author"):
        def select(value):
            if section == "page":
                return value
            row = value["articles"][2]
            return row if section == "article" else row["author"]
        for key, value in select(PAGE).items():
            bad = deepcopy(PAGE)
            del select(bad)[key]
            yield wire(bad)
            bad = deepcopy(PAGE)
            select(bad)[key] = {}
            yield wire(bad)
            if key not in {"description", "bio", "image"}:
                bad = deepcopy(PAGE)
                select(bad)[key] = None
                yield wire(bad)
        bad = deepcopy(PAGE)
        select(bad)["unknownSecret"] = "doNotEcho"
        yield wire(bad)
    for index in (0, 2, 4):
        for item in (None, 1, [], False):
            bad = deepcopy(PAGE)
            bad["articles"][index] = item
            yield wire(bad)
            bad = deepcopy(PAGE)
            bad["articles"][1]["tagList"][index] = item
            yield wire(bad)
    raw = wire(PAGE)
    for invalid in (b'"1"', b'-1', b'1.00000000000000001', b'1e-400', b'1.5',
                    b'9223372036854775808', b'-9223372036854775809', b'1e999999999'):
        yield raw.replace(b'"articlesCount":5', b'"articlesCount":' + invalid)
        yield raw.replace(b'"favoritesCount":2', b'"favoritesCount":' + invalid)
    yield raw.replace(b'"third"', b'"last"')
    yield raw.replace(b'"articlesCount":5', br'"articlesCount":5,"articles\u0043ount":5')
    yield raw.replace(b'"bio":null', br'"bio":null,"b\u0069o":""')
    yield raw.replace(b'"title":"First"', br'"title":"\ud800"')
    yield raw.replace(b'"tagList":[]', b'"tagList":[],"tagList":[]')
    yield from (b"", b"[]", b"null", raw[:-1], raw + b" false", b'{"doNotEcho":')


def browser(root, profile, port, tab, until, chrome):
    with gateway(root, profile, port, ArticleGateway) as web:
        web.fault, web.paths = None, []
        with tab(chrome, root / "chrome", web.origin) as ev:
            def wait(condition, seconds=8):
                try:
                    until(lambda: ev(condition), seconds)
                except AssertionError:
                    print(profile, web.paths[-1:], condition, ev("document.body.innerText"), flush=True)
                    raise

            def click(label):
                ev(f"[...document.querySelectorAll('button')].find(b=>b.textContent==={json.dumps(label)}).click()")

            def change(key, value):
                ev(f"""(()=>{{const el=document.getElementById({json.dumps(key)});
                    el.value={json.dumps(value)};el.dispatchEvent(new Event("input",{{bubbles:true}}))}})()""")

            def finished():
                wait("document.querySelector('app-articles') && ![...document.querySelectorAll('button')].some(b=>b.textContent==='検索取消')")

            def search(label="検索"):
                count = len(web.paths)
                click(label)
                until(lambda: len(web.paths) > count)
                finished()

            def status():
                return ev("document.querySelector('app-articles [role=status]').textContent")

            def page():
                return ev("""[document.querySelector('#total').textContent,document.querySelector('#applied').textContent,
                            [...document.querySelectorAll('article')].map(a=>a.innerText)]""")

            def expect(names, total):
                finished()
                titles = ev("[...document.querySelectorAll('article h2')].map(el=>el.textContent)")
                assert titles == [ARTICLES[name]["title"] for name in names], (titles, status(), web.paths[-1:])
                assert page()[0] == f"全 {total} 件", page()
                assert status() == (f"{len(names)} 件を表示" if names else "このページに記事はありません")

            def settle():
                ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
                wait("window.settled")

            wait("document.querySelectorAll('app-tags li').length===3")
            click("記事一覧")
            wait("document.querySelectorAll('article').length===5")
            expect(list(ARTICLES), 5)
            assert web.paths == [API]
            assert ev("[...document.querySelectorAll('.summary')].map(e=>e.textContent)") == ["概要なし", "本文の概要", "desc", "", "desc"]
            for tag, case in [("a+b", "encoded-plus"), ("a b", "space"), ("x&y=z#?", "reserved"), ("日本語", "unicode"), ("", "empty")]:
                change("tag", tag)
                search()
                expect(CASES[case]["slugs"], CASES[case]["count"])
                if case != "empty":
                    assert web.paths[-1] == API + "?" + CASES[case]["query"]
                else:
                    assert web.paths[-1] == API + "?tag="
            for key, value in [("tag", "a+b"), ("author", "writer"), ("favorited", "reader"),
                               ("offset", "0"), ("limit", "1")]:
                change(key, value)
            search()
            assert web.paths[-1] == API + "?tag=a%2Bb&author=writer&favorited=reader&offset=0&limit=1"
            expect(["last"], 2)
            assert "タグ「a+b」" in page()[1] and "表示件数「1」" in page()[1]
            change("offset", "1")
            search()
            expect(["third"], 2)
            change("offset", "2")
            search()
            expect([], 2)
            change("author", "nobody")
            search()
            expect([], 0)
            search("条件をクリア")
            expect(list(ARTICLES), 5)
            assert web.paths[-1] == API
            kept = page()
            for key in ("limit", "offset"):
                change(key, "bad")
            search()
            assert status() == "HTTP 422 入力を確認してください", status()
            assert ev("[...document.querySelectorAll('.issue')].map(e=>e.textContent)") == [
                x["field"] + " · " + x["code"] for x in CASES["invalid"]["body"]["errors"]]
            assert page() == kept
            change("offset", "0")
            for bad in ("", "1.00000000000000001", "9007199254740993"):
                change("limit", bad)
                search()
                assert status().startswith("HTTP 422 ") and page() == kept, status()
            search("条件をクリア")
            print(profile, "browser filters, pages, 422 issue order and retained filters OK", flush=True)

            with large_counts(profile) as large:
                web.api = large
                try:
                    search()
                    expect(list(ARTICLES), 9223372036854775807)
                    assert ev("document.querySelectorAll('.byline')[1].textContent").endswith(" 9007199254740993")
                finally:
                    web.api = port
            print(profile, "Native to Chrome exact counts 2^53+1 and 2^63-1 OK", flush=True)
            for key in REPLAY:
                row = CASES[key]
                web.fault = (row["status"], MIME, wire(row["body"]))
                search()
                if key == "viewer":
                    expect(["last", "third"], 2)
                else:
                    assert status() == f'HTTP {row["status"]} 取得に失敗しました', status()
            for token, expected in [("1e2", 100), ("5.0", 5), ("9007199254740993", 9007199254740993),
                                    ("9223372036854775807", 9223372036854775807)]:
                data = wire(PAGE).replace(b'"articlesCount":5', b'"articlesCount":' + token.encode())
                data = data.replace(b'"favoritesCount":2', b'"favoritesCount":' + token.encode())
                web.fault = (200, MIME, data)
                search()
                expect(list(ARTICLES), expected)
                assert ev("document.querySelectorAll('.byline')[1].textContent").endswith(" " + str(expected))
            kept = page()
            ev("window.keptNodes=[...document.querySelectorAll('article')]")
            for n, bad in enumerate(malformed(), 1):
                web.fault = (200, MIME, bad)
                search()
                message = status()
                assert message.startswith("HTTP 200 応答形式が正しくありません"), (n, message)
                assert "doNotEcho" not in message and "unknownSecret" not in message
                assert page() == kept, n
                assert ev("keptNodes.every((node,i)=>node===document.querySelectorAll('article')[i])")
            for fault in [
                (200, "text/plain", wire(PAGE)), (204, MIME, b""), (422, MIME, b"{}"),
                (422, MIME, b'{"errorCode":"VALIDATION_ERROR","message":"x","errors":[{}]}'),
                (400, MIME, b'{"errorCode":"x","message":"doNotEcho","params":{"secret":true}}'),
                (400, MIME, b'{"errorCode":"x","message":"doNotEcho","params":null}'),
                (500, MIME, b'{"errorCode":"x","message":"x","params":{"a":1,"a":2}}'),
                (500, "text/html", b"doNotEcho"), (500, MIME, b""), "disconnect"
            ]:
                web.fault = fault
                search()
                assert status() == ("通信に失敗しました" if fault == "disconnect" else
                                    f"HTTP {fault[0]} 応答形式が正しくありません"), status()
                assert page() == kept
            print(profile, n, "invalid responses, typed errors, int64 and transport loss OK", flush=True)

            # Observe real AbortSignals. A late response is a valid empty page.
            observe_abort(ev)
            stale = wire({"articles": [], "articlesCount": 0})
            for count, partial in enumerate((False, True), 1):
                with hold(web, partial, stale) as delay:
                    click("検索")
                    assert delay.started.wait(5)
                    if partial:
                        wait("window.reading")
                    ev("""(()=>{let cancel=[...document.querySelectorAll("button")].find(b=>b.textContent==="検索取消");
                         cancel.click(); cancel.click()})()""")
                    finished()
                    assert ev("aborts") == count
                settle()
                assert status() == "検索を取り消しました" and page() == kept
            with hold(web, True, stale) as delay:
                click("検索")
                assert delay.started.wait(5)
                wait("window.reading")
                web.fault = None
                change("tag", "a+b")
                search()
                expect(["last", "third"], 2)
                assert ev("aborts") == 3
            settle()
            expect(["last", "third"], 2)
            with hold(web, True, stale) as delay:
                click("検索")
                assert delay.started.wait(5)
                wait("window.reading")
                click("タグに戻る")
                wait("!document.querySelector('app-articles')")
                assert ev("aborts") == 4
                web.fault = None
                wait("document.querySelectorAll('app-tags li').length===3")
                click("記事一覧")
                wait("document.querySelectorAll('article').length===5")
            settle()
            expect(list(ARTICLES), 5)
            kept = page()
            with hold(web, True, stale) as delay:
                click("検索")
                assert delay.started.wait(5)
                wait("window.reading")
                wait("window.aborts===5", 20)
                finished()
            settle()
            assert status() == "通信に失敗しました" and page() == kept
            search()
            expect(list(ARTICLES), 5)
            print(profile, "pre-header and mid-body double cancel, replace, destroy, timeout, retry OK", flush=True)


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
            build(root, "client", profile)
            copies(root, profile)
            archive(root, profile)
            with native(root, profile) as port:
                native_cases(port, profile)
                if not args.native_only:
                    browser(root, profile, port, dev["tab"], dev["until"], args.chrome)


if __name__ == "__main__":
    main()
