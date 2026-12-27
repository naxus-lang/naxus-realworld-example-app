"""Real localized Web builds with an isolated PostgreSQL, issuer and browser."""
import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, parse_qs
from xml.etree.ElementTree import fromstring

import boundaries
from auth_support import call as request, Client
from check_routes import CHECK, LIST, TAGS, DETAIL, COMMENTS, seed
from check_shell import TRACE, held, run
from check_workspace import ROOT, PROFILES
from discovery import sitemap

PUBLIC = ("/", "/?tag=example", "/article/first?from=home", "/profile/local_peer",
          "/error", "/error/401", "/error/403", "/error/404", "/error/other", "/privacy-policy", "/unknown")
PRIVATE = ("/editor", "/editor/first", "/settings", "/register", "/login", "/manage")


def http_checks(web, capture):
    for lang in ("en", "ja"):
        for path in PUBLIC + PRIVATE:
            headers = {"Accept-Language": "fr, %s-%s;q=0.9, en;q=0.4" % (lang,lang.upper()), "Accept": "text/html"}
            status, fields, _ = request(web.server_port, "GET", path, headers)
            url = "/" + lang + (path if not path.startswith("/?") and path != "/" else path[1:])
            assert status == 302 and dict(fields)["Location"] == url and dict(fields)["Vary"] == "Accept-Language"
            headers["Accept-Language"] = "ja" if lang == "en" else "en"
            status, fields, raw = request(web.server_port, "GET", url, headers)
            assert status == 200 and dict(fields)["X-Robots-Tag"] == "noindex, nofollow"
            text = raw.decode()
            assert '<html lang="' + lang + '">' in text and ('id="rw-seed"' in text) == (path in PUBLIC)
            assert 'src="/' + lang + '/main.mjs"' in text and "googletagmanager" not in text
            if path in PUBLIC:
                assert seed(text)[-2] == lang
            else:
                assert 'name="robots" content="noindex"' in text and '<router-outlet' not in text
            assert ("画面の種類と言語" in text) == (lang == "ja" and path in PUBLIC)
        print(lang, "17 redirects, queries preserved, 11 SSR + 6 CSR, opposite header ignored")
    for header in ("", "de", "ja;q=0", "en;q=0.9,ja;q=0.2"):
        assert dict(request(web.server_port, "GET", "/", {"Accept-Language": header})[1])["Location"] == "/en"
    status, fields, robots = request(web.server_port, "GET", "/robots.txt", {"Host":"other.invalid"})
    assert status == 200 and dict(fields)["Content-Type"].startswith("text/plain")
    assert "Sitemap: " + web.origin + "/sitemap.xml" in robots.decode() and b"other.invalid" not in robots
    status, fields, data = request(web.server_port, "GET", "/api/sitemap")
    assert status == 200 and set(json.loads(data)["articles"][0]) == {"slug","updatedAt"}
    status, fields, xml = request(web.server_port, "GET", "/sitemap.xml")
    assert status == 200 and dict(fields)["Content-Type"].startswith("application/xml")
    rows = {entry[0].text: entry[1].text if len(entry)>1 else None for entry in fromstring(xml)}
    assert len(rows) == 6
    for lang in ("en", "ja"):
        for path in ("", "/privacy-policy", "/article/first"):
            key = web.origin + "/" + lang + path
            assert key in rows
            if path == "/article/first":
                assert rows[key] == json.loads(data)["articles"][0]["updatedAt"]
    item = {"slug":"日本語 & a.b", "updatedAt":rows[key]}
    def index(row):
        return sitemap(web.origin,(200,"application/json",json.dumps({"articles":[row]}).encode()))
    assert b"%20%26%20a%2Eb" in index(item)
    for bad in [{"slug":".."}, {"slug":"hidden/path"}, {"actor":"extra"}, {"updatedAt":"not a date"}]:
        try:
            index(dict(item, **bad))
        except ValueError:
            continue
        raise AssertionError("invalid sitemap input")
    assert request(web.server_port,"GET","/api/not-a-page",{"Accept":"text/html"})[0] == 404
    print("robots, six XML entries, API timestamp, segment encoding and four invalid inputs OK")

    clients = [None, Client(web.server_port).login(), Client(web.server_port).login("peer")]
    def read(i):
        lang = ("ja", "en")[i % 2]
        who = clients[(i // 2) % 3]
        status, fields, raw = request(web.server_port, "GET", "/" + lang + "/article/first",
                                      who.headers(True) if who else {})
        assert status == 200 and not any(k.lower()=="set-cookie" for k,v in fields)
        if who:
            assert all(not v or v.encode() not in raw for v in who.jar.values())
        assert b"expectedActor" not in raw and b"fixture-" not in raw
        return lang, sha256(raw).digest()
    same = dict(read(i) for i in range(2))
    assert same["ja"] != same["en"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        for lang, digest in pool.map(read, range(18)):
            assert same[lang] == digest
    print("18 mixed-language concurrent requests across guest and two accounts isolated")


def browser(web, db, ev, call, until, capture, *, requests):
    def wait(expr):
        try:
            until(lambda: ev("Boolean(" + expr + ")"), 8)
        except AssertionError:
            print("Condition not met", expr, "counts", ev("window.audit"), flush=True)
            raise

    def click(selector):
        node = "document.querySelector(" + json.dumps(selector) + ")"
        wait(node)
        ev(node + ".click()")

    def ready(path, mode=None):
        wait("location.pathname+location.search===" + json.dumps(path) +
             " && document.querySelector('#app[data-start]') && !document.querySelector('#busy')")
        if mode:
            assert ev("document.querySelector('#app').dataset.start") == mode, (path, mode)
        assert ev("!audit.errors && !audit.late")

    def navigate(path, mode="attached"):
        old = ev("Number(sessionStorage.loads)")
        call("Page.navigate", url=web.origin + path)
        wait("Number(sessionStorage.loads)>" + str(old))
        if mode:
            ready(path, mode)

    def shot(name):
        if capture:
            data = call("Page.captureScreenshot", format="png")["result"]["data"]
            (capture / (name+".png")).write_bytes(base64.b64decode(data))

    def counts(n):
        until(lambda: sum(web.counts.values()) >= n, 3)
        ev("window.settled = false; setTimeout(()=>window.settled=true,120);true")
        wait("settled")
        assert sum(web.counts.values()) == requests["analytics"] == n, (web.counts,requests)

    wait("document.querySelector('#app[data-start]') && !document.querySelector('#busy')")
    call("Network.enable")
    call("Page.addScriptToEvaluateOnNewDocument", source=TRACE)
    call("Emulation.setDeviceMetricsOverride", width=1100, height=850, deviceScaleFactor=1, mobile=False)
    http_checks(web, capture)
    db.sql('''UPDATE realworld."Article" SET title=$$First <story> & "日本語"$$,
       description=$$Overview & "safe"$$, tags=ARRAY['one','二','3','4'],
       body=$$# Chapter

**Bold** and *italic* with `code`.

- Item
- [More](/en/privacy-policy)

```js
const a = "<safe>"
```

<script>unsafe()</script>

<img src="https://invalid.invalid/pixel">

![blocked](https://invalid.invalid/sample)
[unsafe](javascript:bad)
$$ WHERE slug='first' ''')
    page = "/en/article/first?from=home"
    web.traffic.clear()
    with held(web, "/en/main.mjs") as blocked:
        navigate(page, None)
        assert blocked.wait(6)
        wait("document.querySelector('.markdown strong')")
        assert ev("""document.querySelector('.markdown h2').textContent==='Chapter' &&
            document.querySelector('#lang-ja').getAttribute('href')==='/ja/article/first?from=home' &&
            document.querySelector('.markdown strong').textContent==='Bold' &&
            document.querySelector('.markdown em').textContent==='italic' &&
            document.querySelectorAll('.markdown li').length===2 &&
            document.querySelector('.markdown pre code').textContent.includes('<safe>') &&
            !document.querySelector('.markdown img,.markdown script,.markdown a[href^="javascript:"],story') &&
            document.querySelector('.markdown a').rel.includes('noreferrer') &&
            document.querySelector('.markdown').textContent.includes('<script>unsafe()') &&
            document.querySelector('meta[property="og:type"]').content==='article' &&
            document.querySelector('meta[name="twitter:card"]').content==='summary_large_image' &&
            document.querySelector('link[rel=canonical]').href===location.origin+'/en/article/first' &&
            document.querySelectorAll('link[rel=alternate]').length===2""")
        ev("""window.nodes=[...document.querySelectorAll('main *')];window.headText=document.title;
             window.before=document.querySelector('main').textContent;true""")
        shot("article-before")
    ready(page, "attached")
    assert ev("""nodes.every(n=>n.isConnected) && before===document.querySelector('main').textContent &&
       document.title===headText && headText.includes('First <story>') &&
       document.querySelector('meta[name="description"]').content==='Overview & "safe"'""")
    assert web.traffic == [("GET",CHECK)]
    shot("article-after")
    print("Markdown headings, emphasis, list, code, link, inert HTML and remote images, DOM and head preserved")
    card = urlsplit(ev("""document.querySelector('meta[property="og:image"]').content"""))
    assert parse_qs(card.query)["tags"] == ["one,二,3"] and card.path == "/og"
    connection = HTTPConnection("127.0.0.1",web.server_port,timeout=75)
    connection.request("GET",card.path+"?"+card.query)
    response = connection.getresponse()
    data = response.read()
    connection.close()
    assert response.status == 200 and response.getheader("Content-Type")=="image/png"
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[16:24] == b"\x00\x00\x04\xb0\x00\x00\x02\x76"
    if capture:
        (capture/"card.png").write_bytes(data)
    assert request(web.server_port,"GET","/og?title=a&title=b")[0] == 400
    print("local OG PNG 1200x630, first three tags, duplicate option rejected", len(data))
    click("#lang-ja")
    ready("/ja/article/first?from=home","attached")
    assert ev("document.documentElement.lang==='ja' && document.querySelector('.reader').innerText.includes('お気に入り')")
    ev("history.back()")
    ready(page)
    ev("history.forward()")
    ready("/ja/article/first?from=home")
    navigate("/en?tag=one")
    assert ev("document.querySelector('#tag').value==='one' && document.querySelector('#all').innerText==='Global feed'")
    click("#lang-ja")
    ready("/ja?tag=one","attached")
    click(".article-link")
    ready("/ja/article/first")
    wait("document.title.startsWith('First') && document.querySelector('.markdown strong')")
    click("footer a[href='/ja/privacy-policy']")
    ready("/ja/privacy-policy")
    assert ev("""document.title.includes('プライバシー') && document.querySelectorAll('meta[property="og:title"]').length===1 &&
        document.querySelector('meta[property="og:type"]').content==='website' && !document.title.includes('First')""")
    counts(0)
    print("JA/EN language switch, back + forward, tag + source retained, SPA metadata replaced")
    for change in (lambda h:h.replace(b'<html lang="ja">',b'<html lang="en">'),
                   lambda h:h.replace(b"<strong>Bold</strong>",b"<strong>Changed</strong>")):
        web.damage = change
        web.traffic.clear()
        navigate("/ja/article/first", "recovered")
        web.damage = None
        assert ev("document.documentElement.lang==='ja' && document.querySelector('strong').textContent==='Bold'")
        assert Counter(web.traffic)==Counter([("GET",CHECK),("GET",DETAIL),("GET",COMMENTS)])
    doc = request(web.server_port,"GET","/en?tag=one")[2]
    web.damage = lambda _:doc
    navigate("/ja?tag=one","recovered")
    web.damage = None
    assert ev("document.querySelector('#all').textContent==='すべての記事' && audit.active===9")
    old = web.script
    try:
        web.script = web.english.script
        navigate("/ja")
        assert ev("document.documentElement.lang==='ja' && audit.active===9")
    finally:
        web.script = old
    print("wrong language header, modified Markdown, foreign HTML + JS, single recovery OK")
    assert ev("!document.querySelector('#consent').hidden")
    click("#reject")
    navigate("/en/privacy-policy")
    assert ev("document.querySelector('#consent').hidden")
    counts(0)
    click("#reset-consent")
    wait("!document.querySelector('#consent').hidden")
    counts(0)
    click("#accept")
    counts(1)
    click(".brand")
    ready("/en")
    counts(2)
    navigate("/ja/privacy-policy")
    counts(3)
    assert web.counts == {("en","PrivacyRoute"):1,("en","HomeRoute"):1,("ja","PrivacyRoute"):1}
    click("#reset-consent")
    click("#reject")
    navigate("/ja/privacy-policy")
    counts(3)
    assert ev("document.querySelector('#consent').hidden")
    ev("localStorage.setItem('cookie-consent','bogus')")
    navigate("/en/privacy-policy")
    assert ev("!document.querySelector('#consent').hidden")
    click("#reject")
    counts(3)
    storage_guard = call("Page.addScriptToEvaluateOnNewDocument", source="""
        Object.defineProperty(window, "localStorage", {get(){throw Error("unavailable")}})
    """)["result"]["identifier"]
    navigate("/en/privacy-policy")
    click("#accept")
    assert ev("!document.querySelector('#storage-error').hidden")
    counts(3)
    call("Page.removeScriptToEvaluateOnNewDocument", identifier=storage_guard)
    print("storage failure keeps analytics off")
    print("observed analytics requests: undecided 0, rejected + revisit 0, accepted 1, SPA 1, revisit 1, reset/reject/invalid 0")
    navigate(page)
    click(".reader a[href='/en/login']")
    ready("/en/login")
    click(".login .primary")
    click("#writer")
    ready(page)
    wait("document.querySelector('.session-name')?.textContent==='local_writer' && document.querySelector('#comment')")
    assert ev("!sessionStorage.getItem('rw.return')")
    click("a[href='/en/settings']")
    ready("/en/settings")
    wait("document.querySelector('#settings-name')")
    ev("""(()=>{const field=document.querySelector('#settings-name');field.value='local_peer';
      field.dispatchEvent(new Event('input',{bubbles:true}))})()""")
    click("#save-settings")
    wait("document.body.innerText.includes('This username is already taken')")
    assert ev("document.querySelector('#settings-name').value==='local_peer'")
    click("#lang-ja")
    ready("/ja/settings","client")
    wait("document.querySelector('#settings-name')?.value==='local_writer'")
    assert ev("document.querySelector('.settings').innerText.includes('自己紹介')")
    counts(3)
    assert not requests["external"] and not requests["unexpected"] and not requests["bad_metrics"], requests
    assert requests["local_issuer"] >= 1
    print("signed login to original EN detail + query, localized duplicate-name error, JA protected CSR. External requests 0")


def observe(totals, event):
    # Do not retain individual URLs, headers, POST bodies or authentication values.
    if event["method"] != "Network.requestWillBeSent":
        return
    request = event["params"]["request"]
    url = urlsplit(request["url"])
    if url.scheme in ("http","https") and url.hostname not in ("127.0.0.1", "localhost"):
        totals["external"] += 1
    if url.hostname == "localhost" and url.path == "/authorize":
        totals["local_issuer"] += 1
    if url.path == "/_analytics":
        totals["analytics"] += 1
        if url.query or request["method"] != "POST" or not re.fullmatch(r"(en|ja) (Home|Privacy)Route",request.get("postData","")):
            totals["bad_metrics"] += 1
    if url.path in ("/pixel","/sample"):
        totals["unexpected"] += 1


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    boundaries.check(ROOT)
    for profile in PROFILES:
        totals = Counter()
        run(profile, args, partial(browser, requests=totals), "content", partial(observe, totals))
        if args.quick:
            break
