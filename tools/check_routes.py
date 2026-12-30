"""Exercise the actual anonymous document, first connection and later navigation."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from functools import partial
import html
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote

import boundaries
from auth_support import Client, call as request
from check_shell import TRACE, held, run
from check_workspace import ROOT, build, copy_workspace, PROFILES
from route_pages import RoutePages, public_schemas

LIST, TAGS = "/api/articles", "/api/tags"
DETAIL, PROFILE = LIST + "/first", "/api/profiles/local_peer"
COMMENTS, CHECK, ME = DETAIL + "/comments", "/api/auth/check-session", "/api/auth/me"
CASES = [
    ("/", "HomeRoute", "First", [LIST, TAGS]),
    ("/article/first", "ArticleRoute", "本文", [DETAIL, COMMENTS]),
    ("/profile/local_peer", "ProfileRoute", "local_peer", [PROFILE, LIST]),
    ("/profile/local_peer?tab=favorites", "ProfileRoute", "全 0 件", [PROFILE, LIST]),
    ("/error/401", "UnauthorizedRoute", "401", []),
    ("/error/403", "ForbiddenRoute", "403", []),
    ("/error/404", "MissingRoute", "404", []),
    ("/privacy-policy", "PrivacyRoute", "プライバシー", []),
    ("/error", "notFound", "404", []),
    ("/error/other", "notFound", "404", []),
    ("/unknown", "notFound", "404", []),
    ("/article/missing", "ArticleRoute", "404", [LIST + "/missing"]),
    ("/profile/nobody", "ProfileRoute", "404", ["/api/profiles/nobody"]),
    ("/article/a%2Fb", "notFound", "404", []),
    ("/?type=feed", "HomeRoute", "ログインが必要", [TAGS])
]
CLIENT = ["/editor", "/editor/first", "/manage", "/settings", "/login", "/register"]


def schema_contract():
    def wire(index, keys, reader=""):
        fields = json.dumps([[key, "string", None] for key in keys])
        return (f"const nxSchema{index}=nxJsonSlots({fields});\n"
                f"const {{value:v2,error:e2}}=nxJsonStrict(v1,nxSchema{index}{reader});\n").encode()

    program = (wire(10, ["version", "article"], ",m63") + wire(11, ["articles", "articlesCount"], ",m63")
               + wire(12, ["comments"]) + wire(13, ["profile"]))
    readers = public_schemas(program)
    assert b"article:[nxSchema10,m63]" in readers and b"profile:[nxSchema13]" in readers
    for invalid in (program.replace(b"nxSchema13", b"nxSchema10"),
                    program.replace(b"v1,nxSchema13", b"v1,nxSchema14"),
                    program + wire(14, ["profile"]),
                    program + b"const {value:v3,error:e3}=nxJsonStrict(v1,nxSchema10,m64);",
                    program.replace(b",m63", b",missing")):
        try:
            public_schemas(invalid)
        except ValueError:
            continue
        raise AssertionError("Invalid SSR reader accepted")


def generation(profile):
    def compile_page(change):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            copy_workspace(root, fixture=False)
            if change:
                page = root / "apps/client/pages/privacy.html"
                page.write_text(page.read_text().replace("プライバシー", "公開範囲"))
            build(root, "client", profile)
            pages = RoutePages(root, profile)
            routes = dict(pages.routes)
            assert all(json.dumps([k,v]).encode() in pages.script for k,v in routes.items())
            status, doc = pages.page(pages.index, "/ja/privacy-policy", 0, lambda reads: None)
            assert status == 200 and routes["PrivacyRoute"].encode() in doc
            assert ("公開範囲" if change else "プライバシー").encode() in doc
            return routes, sha256(pages.script).hexdigest(), sha256(doc).hexdigest(), pages.script
    first, repeat, changed = compile_page(False), compile_page(False), compile_page(True)
    assert first == repeat
    assert [k for k, v in first[0].items() if changed[0][k] != v] == ["PrivacyRoute"]
    assert first[1] != changed[1] and first[2] != changed[2]
    print(profile, "identical rebuild, changed only PrivacyRoute", first[:3], changed[:3], flush=True)
    return changed[3]


def document(web, path, client=None):
    headers = {"Accept":"text/html"}
    if client:
        headers.update(client.headers(True))
    status, fields, raw = request(web.server_port, "GET", "/ja" + ("" if path == "/" else path), headers)
    assert status == 200 and ("Cache-Control", "no-store") in fields
    assert not any(k.lower() == "set-cookie" for k, v in fields)
    text = raw.decode()
    for forbidden in ("fixture-writer-id", "fixture-peer-id", "@example.invalid", "Idempotency-Key",
                      "expectedActor", "access-token", "refresh-token", "rw.create.1", "XSRF-TOKEN"):
        assert forbidden not in text
    if client:
        assert all(not v or v not in text for v in client.jar.values())
    return text


def seed(doc):
    raw = re.search(r'data-state="([^"]+)"', doc)[1]
    return json.loads(html.unescape(raw))


def initial(web, db, ev, call, until, capture, *, next_script):
    def wait(expr):
        until(lambda: ev("Boolean(" + expr + ")"), 7)

    def click(css):
        ev("document.querySelector(" + json.dumps(css) + ").click()")

    def idle():
        wait("document.querySelector('#app[data-start] footer') && !document.querySelector('#busy')")
        assert ev("!document.querySelector('#rw-seed') && !audit.errors && !audit.late"), ev("audit")

    def navigate(path):
        loads = ev("Number(sessionStorage.loads)")
        web.initial.clear()
        web.traffic.clear()
        call("Page.navigate", url=web.origin + "/ja" + ("" if path == "/" else path))
        wait("Number(sessionStorage.loads)>" + str(loads))

    def counts(ssr, browser):
        assert Counter(web.initial) == Counter(ssr), web.initial
        assert Counter(web.traffic) == Counter(("GET", p) for p in browser), web.traffic

    def connected(start):
        idle()
        assert ev("document.getElementById('app').dataset.start") == start
        assert ev("audit.sub-audit.off===audit.active")

    def shot(name):
        if capture:
            import base64
            image = call("Page.captureScreenshot", format="png")["result"]["data"]
            (capture / (name + ".png")).write_bytes(base64.b64decode(image))

    wait("document.querySelector('#app[data-start]') && !document.querySelector('#busy')")
    call("Page.addScriptToEvaluateOnNewDocument", source=TRACE)
    call("Emulation.setDeviceMetricsOverride", width=1100, height=850, deviceScaleFactor=1, mobile=False)
    db.sql('''INSERT INTO realworld."Comment" ("publicId","updatedAt",body,"articleId","userId")
              VALUES ('comment-1',now(),'公開のコメント',1,2);
              INSERT INTO realworld."Favorite" ("userId","articleId") VALUES (1,1);
              INSERT INTO realworld."Follow" ("followerId","followingId") VALUES (1,2)''')
    assert web.script != next_script
    for path, name, expected, paths in CASES:
        web.initial.clear()
        doc = document(web, path)
        assert expected in re.sub(r"<!--[^>]*-->", "", doc.split("<router-outlet")[1].split("</router-outlet>")[0]), path
        state = seed(doc)
        assert state[:2] == [name, dict(web.pages.routes)[name]]
        assert state[1] in doc and state[1].encode() in web.script and state[2].encode() in web.script
        assert Counter(web.initial) == Counter(paths)
        with held(web, "/ja/main.mjs") as blocked:
            navigate(path)
            assert blocked.wait(6)
            wait("document.querySelector('footer')")
            counts(paths, [])
            assert ev("!document.querySelector('#app[data-start]')")
            assert ev("document.querySelector('main').innerText.includes(" + json.dumps(expected) + ")")
            ev("""window.oldNodes=[...document.querySelectorAll('main,main *')];
                  window.oldText=document.querySelector('main').textContent;
                  window.oldTop=document.querySelector('main').getBoundingClientRect().top;true""")
            if path == "/article/first":
                assert ev("oldText.includes('公開のコメント') && oldText.includes('お気に入り 1')")
                click("#refresh-comments")
                counts(paths, [])
                shot("article-before")
        connected("attached")
        counts(paths, [CHECK])
        assert ev("oldNodes.every(n=>n.isConnected) && oldText===document.querySelector('main').textContent"), path
        print(path, "200", name, "main nodes", ev("oldNodes.length"), "server", len(paths), "browser 1 check", flush=True)
        if path == "/article/first":
            shot("article-after")
            delta = ev("document.querySelector('main').getBoundingClientRect().top-oldTop")
            print("article vertical shift", delta, "CSS px", flush=True)
            assert abs(delta) < 1
            click("#refresh-comments")
            idle()
            counts(paths, [CHECK, COMMENTS])
        if path == "/":
            click(".article-link")
            wait("location.pathname==='/ja/article/first' && document.querySelector('.comment')")
            idle()
            counts(paths, [CHECK, DETAIL, COMMENTS])
            ev("history.back()")
            wait("location.pathname==='/ja' && document.querySelector('.article-link')")
            idle()
            counts(paths, [CHECK, DETAIL, COMMENTS, LIST, TAGS])
            assert ev("audit.active===9 && audit.off>=6")
    for path in CLIENT:
        doc = document(web, path)
        assert '<app-root id="app"></app-root>' in doc and 'id="rw-seed"' not in doc and "<router-outlet" not in doc
        navigate(path)
        connected("client")
        assert not web.initial and web.traffic.count(("GET",CHECK)) == 1
        if path not in ("/login", "/register"):
            assert ev("document.querySelector('.error')?.textContent.includes('401') && !document.querySelector('.editor')")
    print("CSR x6 including guarded /manage. 200, zero server reads. No extra session checks", flush=True)

    with held(web, "/ja/main.mjs") as blocked:
        navigate("/?limit=1")
        assert blocked.wait(6)
        wait("document.querySelector('#tag')")
        ev("""window.tag=document.querySelector('#tag');window.limit=document.querySelector('#limit');
            limit.value='7';tag.focus();true""")
        call("Input.imeSetComposition", text="変換", selectionStart=2, selectionEnd=2)
        assert ev("tag.value==='変換' && tag===document.querySelector('#app').composing")
        click("#search")
        counts([LIST,TAGS], [])
    connected("attached")
    assert ev("tag===document.activeElement && tag.value==='変換' && limit.value==='7' && tag.selectionStart===2")
    call("Input.insertText", text="確定")
    click("#search")
    wait("new URLSearchParams(location.search).get('tag')==='確定' && location.search.endsWith('limit=7')")
    idle()
    counts([LIST,TAGS], [CHECK, LIST])
    ev("history.back()")
    wait("location.search==='?limit=1' && document.querySelector('#limit').value==='1'")
    idle()
    assert ev("document.querySelector('#tag')===tag")
    print("pre-module click ignored, IME + pending edit retained, commit + one search, history restored", flush=True)

    with held(web, "/ja/main.mjs") as blocked:
        navigate("/")
        assert blocked.wait(6)
        wait("document.querySelector('#tag')")
        ev("document.querySelector('#tag').focus()")
        call("Input.imeSetComposition", text="同じ", selectionStart=2, selectionEnd=2)
    connected("attached")
    call("Input.insertText", text="同じ")
    click("#search")
    wait("new URLSearchParams(location.search).get('tag')==='同じ'")
    idle()
    counts([LIST, TAGS], [CHECK, LIST])
    print("commit identical to composing text: one search OK", flush=True)

    # An old document may meet a newer deployed bundle. Exercise both the
    # replaced page and a shared build mismatch with an unchanged route stamp.
    current = web.script
    try:
        web.script = next_script
        navigate("/privacy-policy")
        connected("recovered")
        counts([], [CHECK])
        assert ev("document.querySelector('main').innerText.includes('公開範囲')")
        navigate("/")
        connected("recovered")
        counts([LIST, TAGS], [CHECK, LIST, TAGS])
        assert ev("document.querySelector('.article-link').innerText==='First' && audit.active===9")
    finally:
        web.script = current
    print("cross-build recovery on changed PrivacyRoute and unchanged HomeRoute OK", flush=True)

    def missing(body):
        return re.sub(rb'<template id="rw-seed".*?</template>', b'', body, flags=re.S)
    for index, damage in enumerate([missing, lambda h:h.replace(b'data-state="', b'data-state="!'),
            lambda h:h.replace(b'data-version="', b'data-version="!'),
            lambda h:h.replace(b'data-route="HomeRoute"', b'data-route="ArticleRoute"'),
            lambda h:h.replace(b'First', b'Untrusted'),
            lambda h:h.replace(b'<h1>', b'<h2>'),
            lambda h:h.replace(b'data-check="', b'data-check="!')]):
        web.damage = damage
        with held(web, "/ja/main.mjs") as blocked:
            navigate("/")
            assert blocked.wait(6)
            wait("document.querySelector('#tag')")
            ev("""const edit=document.querySelector('#tag');edit.value='draft';edit.focus();edit.setSelectionRange(1,4)""")
        web.damage = None
        connected("recovered")
        counts([LIST,TAGS], [CHECK, LIST, TAGS])
        assert ev("""document.querySelector('.article-link').innerText==='First' &&
                     document.activeElement.value==='draft' && document.activeElement.selectionStart===1 &&
                     document.activeElement.selectionEnd===4 && audit.active===9"""), index
    with held(web, "/ja/main.mjs") as blocked:
        navigate("/?tag=old")
        assert blocked.wait(6)
        ev("history.replaceState(null,'','/ja?limit=1')")
    connected("recovered")
    counts([LIST,TAGS], [CHECK,LIST,TAGS])
    assert ev("document.querySelector('.article-link').innerText==='First'")
    for damage in (lambda h: re.sub(rb'<app-root id="app" data-initial="">.*?</app-root><template', b'<template', h, flags=re.S),
                   lambda h: re.sub(rb'<app-root id="app" data-initial="">.*?</app-root><template', b'<app-root id="app"></app-root><template', h, flags=re.S),
                   lambda h: h.replace(b'data-version="', b'old-version="')):
        web.damage = damage
        navigate("/article/first")
        connected("recovered")
        counts([DETAIL, COMMENTS], [CHECK, DETAIL, COMMENTS])
        assert ev("document.querySelector('.comment .body').textContent==='公開のコメント'")
    web.damage = None
    print("7 damaged or missing states + query mismatch + absent root, outlet or version: each recovered once, no duplicate subscriptions", flush=True)

    special = """</template><img id="injected" src=x>&'日本語"""
    db.sql('''UPDATE realworld."Article" SET body=$$%s$$,title=$$%s$$,tags=ARRAY[$$%s$$];
              UPDATE realworld."Comment" SET body=$$%s$$;
              UPDATE realworld."User" SET bio=$$%s$$ WHERE id=2''' % ((special,)*5))
    for path, selectors in [("/", [".article-link",".catalog .tags"]), ("/article/first", [".reader h1",".reader .body",".reader .tags",".comment .body"]),
                            ("/profile/local_peer", [".reader .body"]), ("/?tag="+quote(special,safe=""), ["#applied"])]:
        doc = document(web, path)
        assert special not in doc and "&lt;/template&gt;&lt;img" in doc
        navigate(path)
        connected("attached")
        assert ev("!document.querySelector('#injected')")
        for selector in selectors:
            assert ev("document.querySelector(" + json.dumps(selector) + ").textContent.includes(" + json.dumps(special) + ")")
    print("text and attribute escaping: title, body, tags, comment, profile, query OK", flush=True)

    writer, peer = Client(web.server_port).login(), Client(web.server_port).login("peer")
    assert writer.request(DETAIL)["article"]["favorited"] and not peer.request(DETAIL)["article"]["favorited"]
    def compare(i):
        path = ["/article/first","/profile/local_peer","/?author=local_writer","/?type=feed"][i % 4]
        who = [None, writer, peer][i // 4 % 3]
        doc = document(web, path, who)
        assert "fixture-" not in doc and "再送します" not in doc
        state = seed(doc)
        assert all(not re.search(r'"(?:following|favorited)"\s*:\s*true', raw) for url, status, raw in state[-1])
        return path, sha256(doc.encode()).digest()
    baseline = dict(compare(i) for i in range(4))
    for i in range(4,12):
        path, digest = compare(i)
        assert baseline[path] == digest
    with ThreadPoolExecutor(max_workers=4) as pool:
        for path, digest in pool.map(compare, range(24)):
            assert digest == baseline[path]
    print("guest, writer and peer, 4 paths: sequential 12 + concurrent 24, identical public HTML per path", flush=True)

    navigate("/login")
    connected("client")
    click(".login .primary")
    wait("document.querySelector('#writer')")
    click("#writer")
    wait("document.querySelector('.session-name')")
    idle()
    for path, server, personal in [("/", [LIST,TAGS], [LIST]), ("/?type=feed",[TAGS],[LIST+"/feed"]),
            ("/profile/local_peer",[PROFILE, LIST],[PROFILE,LIST]),("/article/first",[DETAIL,COMMENTS],[DETAIL,COMMENTS])]:
        navigate(path)
        connected("attached")
        counts(server, [CHECK, ME, *personal])
        assert ev("document.querySelector('.favorite-toggle')?.innerText.includes('解除')"), path
        print(path, "member server",len(server),"browser",2+len(personal),"incl. check and me",flush=True)
    assert ev("document.querySelector('.follow-toggle').innerText.includes('解除')")
    for path, server, personal in [("/", [LIST,TAGS], [LIST,TAGS]),
            ("/profile/local_peer",[PROFILE, LIST],[PROFILE,LIST]),("/article/first",[DETAIL,COMMENTS],[DETAIL,COMMENTS])]:
        web.damage = missing
        navigate(path)
        connected("recovered")
        web.damage = None
        counts(server, [CHECK, ME, *personal])
        assert ev("document.querySelector('.favorite-toggle')?.innerText.includes('解除')"), path
    print("member recovery x3: one credentialed browser request per resource", flush=True)
    db.sql('''UPDATE realworld."RefreshToken" SET "expiresAt"=(now() AT TIME ZONE 'UTC')-interval '1 hour' ''')
    assert db.sql("""SELECT count(*) FROM realworld."RefreshToken" WHERE "expiresAt">now() AT TIME ZONE 'UTC'""") == "0"
    click("#recheck")
    wait("document.body.innerText.includes('未ログイン')")
    idle()
    assert ev("""!document.querySelector('.favorite-toggle,.follow-toggle,#comment') &&
               document.querySelector('.reader').innerText.includes('お気に入り 1')""")
    assert not writer.request(DETAIL)["article"]["favorited"]
    assert not any(method != "GET" for method, url in web.traffic)
    click("footer a[href='/ja/privacy-policy']")
    idle()
    assert ev("audit.active===4 && audit.off>0 && !audit.errors && !audit.late")
    print("revoked session, public total retained, no writes, remaining shell subscriptions 4",flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    boundaries.check(ROOT)
    schema_contract()
    for mode in PROFILES:
        newer = generation(mode)
        run(mode, args, partial(initial, next_script=newer), "routes")
        if args.quick:
            break
