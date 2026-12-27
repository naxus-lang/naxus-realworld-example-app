"""Use the SDK's CDP pipe with a new profile, independent of the user's browser."""
from contextlib import contextmanager
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import sys
import time

from prepare import HERE, COMPILER

sys.path.insert(0, str(COMPILER / "scripts/bootstrap"))
dev = run_path(str(COMPILER / "scripts/bootstrap/test-dev.py"))
EXE = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
NAV = """(()=>{
 const n=performance.getEntriesByType('navigation')[0]
 const resources=performance.getEntriesByType('resource').filter(x=>x.name.startsWith(location.origin+'/'))
 const js=resources.filter(x=>/\\.m?js$/.test(x.name))
 return {
   ...trial,ttfb:n.responseStart,htmlEnd:n.responseEnd,
   fcp:performance.getEntriesByName('first-contentful-paint')[0].startTime,
   jsBytes:js.reduce((a,r)=>a+(r.transferSize?r.encodedBodySize:0),0),
   jsDecoded:js.reduce((a,r)=>a+r.decodedBodySize,0),
   htmlBytes:n.encodedBodySize,requests:resources.filter(x=>x.transferSize).length+1,
   bodyBytes:n.encodedBodySize+resources.reduce((a,r)=>a+(r.transferSize?r.encodedBodySize:0),0),
   local:resources.length,visible:document.visibilityState==='visible',lang:document.documentElement.lang
 }
})()"""


@contextmanager
def chrome():
    external = []
    def event(e):
        if e["method"] == "Network.responseReceived":
            url = e["params"]["response"]["url"]
            if url.startswith(("http:", "https:")) and not url.startswith("http://127.0.0.1:"):
                external.append(1)
    with TemporaryDirectory() as tmp, dev["tab"](EXE, Path(tmp)/"profile", "about:blank", commands=True, on_event=event) as (ev, call):
        call("Emulation.setDeviceMetricsOverride", width=1140, height=930, deviceScaleFactor=1, mobile=False)
        call("Network.enable")
        call("Network.setBlockedURLs", urls=["https://*", "http://localhost:*", "http://*.com/*"])
        call("Page.addScriptToEvaluateOnNewDocument", source=(HERE / "probe.js").read_text())
        print(call("Browser.getVersion")["result"]["product"], flush=True)
        yield ev, call
        assert not external


def visit(browser, s, lang, member, cold):
    ev, call = browser
    path = "/"+lang+("/article/first" if member else "")
    call("Page.navigate", url="about:blank")
    dev["until"](lambda:ev("location.href==='about:blank'"), 4)
    call("Network.clearBrowserCookies")
    if cold:
        call("Network.clearBrowserCache")
    if member:
        for key, value in s.owner.jar.items():
            if key == "refresh-token":
                continue
            result = call("Network.setCookie", name=key, value=value, url=s.origin+"/",
                        httpOnly=key != "XSRF-TOKEN", path="/")
            assert result.get("result", {}).get("success")
    s.reads.clear()
    call("Page.navigate", url=s.origin+path)
    try:
        dev["until"](lambda:ev("window.trial?.ready>0"), 7)
    except AssertionError:
        print("not ready", s.name, path, s.reads, ev("""[location.pathname,document.readyState,window.trial,
            document.querySelectorAll('app-article-list h2,.catalog .article-link').length,
            !!document.querySelector('app-tag-list,.feed aside'),document.querySelector('#app')?.dataset.start,
            document.body.innerText.includes('local_writer'),!!document.querySelector('app-comment-form,#comment'),
            !!document.querySelector('.prose strong,.reader .markdown strong')]"""))
        raise
    time.sleep(.15)  # Allow route preloads to settle outside the ready clock.
    data = ev(NAV)
    data["ssr"] = list(s.reads)
    data["markdown"] = not member or s.markup
    assert data["visible"] and data["lang"] == lang and not data["outside"] and not data["errors"], data
    assert data["ready"] >= data["fcp"] > 0 and data["initial"] > 0
    assert data["htmlBytes"] > 0 and (not cold or data["jsBytes"] > 0)
    assert ev("document.body.innerText.includes('local_writer')") == member
    assert data["ready"] >= data["htmlEnd"] and data["pending"] == 0
    if s.name == "naxus":
        assert data["attached"] == "attached" and data["reused"] and data["markdown"]
    assert sorted(data["ssr"]) == sorted(["/api/articles/first", "/api/articles/first/comments"]
                                        if member else ["/api/articles", "/api/tags"])
    for name in (("add", "remove") if member else ("open", "back")):
        if name == "remove":
            ev("document.querySelector('app-article-meta button,.reader .favorite-toggle').click()")
            dev["until"](lambda:ev("trial.calls.some(x=>x.method==='DELETE' && x.status===200) && !trial.pending"), 4)
            assert s.sql('SELECT count(*) FROM realworld."Favorite" WHERE "articleId"=1') == "1"
            time.sleep(.35)
            assert ev("!!document.querySelector('app-article-meta button,.reader .favorite-toggle')")
            data["removeShown"] = ev("!window.selected()")
            assert data["removeShown"] == (s.name == "naxus")
            continue
        response = call("Runtime.evaluate", expression=f"perform('{name}')", awaitPromise=True, returnByValue=True)
        elapsed = response.get("result", {}).get("result", {}).get("value")
        if elapsed is None:
            print(s.name, lang, name, ev("window.trial"), ev("location.pathname"))
            raise AssertionError(name)
        data[name] = elapsed
        if member:
            assert ev("window.selected()")
            assert s.sql('SELECT count(*) FROM realworld."Favorite" WHERE "articleId"=1') == "2"
        if not member:
            assert ev("location.pathname").rstrip("/") == ("/"+lang+("/article/first" if name == "open" else ""))
        dev["until"](lambda:ev("!trial.pending && !document.querySelector('#busy')"), 4)
    final = ev("window.trial")
    assert final["ready"] == data["ready"] and not final["errors"] and not final["outside"]
    assert all(x["status"] == 200 for x in final["calls"]), final
    data["actions"] = final["calls"][len(data["calls"]):]
    if member:
        assert [x["method"] for x in final["calls"] if x["method"] != "GET"] == ["POST", "DELETE"]
    return data
