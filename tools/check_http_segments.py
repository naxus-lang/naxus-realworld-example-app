"""Check browser paths and expectedActor with raw inputs the router cannot carry."""
import argparse
from http.server import HTTPServer
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from check_workspace import ROOT, PROFILES, build, copy_workspace

INVALID = ("", ".", "..", "\ud800", "\udfff")
VALID = {"a.b": "a.b", "...": "...", "A/B": "A%2FB", " ": "%20",
         "日本語": "%E6%97%A5%E6%9C%AC%E8%AA%9E"}


def exercise(ev, until):
    until(lambda: ev('!!document.querySelector("#raw")'))
    ev("""document.cookie = "XSRF-TOKEN=test; Path=/";
        window.sent = [];
        const send = window.fetch;
        window.fetch = (url, options) => {
          sent.push(options.method + " " + new URL(url, location.href).pathname);
          return send(url, options);
        }; void 0""")

    def field(selector, value):
        ev('''(() => { const input = document.querySelector(%s);
            input.value = %s; input.dispatchEvent(new Event("input")); })()'''
           % (json.dumps(selector), json.dumps(value)))

    def click(selector):
        ev(f'document.querySelector({json.dumps(selector)}).click()')

    def text(selector):
        return ev(f'document.querySelector({json.dumps(selector)})?.textContent')

    def requests(expected):
        until(lambda: text("#pending") == "0")
        actual = ev("sent.splice(0)")
        assert sorted(actual) == sorted(expected), (actual, expected)

    for value in (*INVALID, *VALID):
        part = VALID.get(value)
        article = "/api/articles/" + part if part else ""
        profile = "/api/profiles/" + part if part else ""
        field("#raw", value)
        click("#show")
        assert text("#article") == article
        # ChangeApi also rejects path separators that Router cannot accept.
        routed = part and value != "A/B"
        assert text("#favorite") == (article + "/favorite" if routed else "")
        assert text("#profile") == (profile + "/follow" if routed else "")
        until(lambda: text(".thread [role=status]") == "コメントの読み込みに失敗しました")
        until(lambda: (text(".error h1") or "").startswith("404"))
        requests(["GET " + article, "GET " + article + "/comments"] if part else [])
        click("#hide")
        click("#person")
        until(lambda: (text(".error h1") or "").startswith("404"))
        requests(["GET " + profile] if part else [])
        click("#hide")

        field("#editSlug", value)
        click(".edit .latest")
        requests(["GET " + article + "/edit"] if part else [])
        field("#favoriteSlug", value)
        click(".favorite .submit")
        until(lambda: ev('!!document.querySelector(".favorite .submit")'))
        requests(["POST " + article + "/favorite"] if part else [])
        if not part:
            for selector in (".edit", ".favorite"):
                assert text(selector + " [role=status]") == "記事の識別子を確認してください"

    for value in ("\0", "\\", "\x1f", "\x7f"):
        field("#raw", value)
        click("#paths")
        assert text("#favorite") == text("#profile") == ""
        if value == "\0":
            assert text("#article") == ""

    # A saved invalid edit must not start even the preliminary viewer request.
    field("#raw", "..")
    click("#person")
    ev("""sessionStorage.setItem("rw.edit.1.test", JSON.stringify({
        until: Date.now() + 60000, value: JSON.stringify({publicId:"test", key:"k",
          method:"PUT", slug:"..", version:"1", payload:"{}"})
    }))""")
    click("#hide")
    click(".edit .retry")
    assert text(".edit [role=status]") == "記事の識別子を確認してください"
    requests([])

    for value in (".", "..", *VALID, "a.b +&=日本語#"):
        field("#raw", value)
        click("#bind")
        assert ev('new URL(document.querySelector("#query").textContent, location.href)'
                  '.searchParams.get("expectedActor")') == value
    requests([])


def check(compiler, chrome):
    scripts = compiler / "scripts/bootstrap"
    sys.path.insert(0, str(scripts))
    dev = runpy.run_path(str(scripts / "test-dev.py"))
    handler = runpy.run_path(str(scripts / "test-browser.py"))["Fixture"]
    with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), handler) as server:
        root = Path(tmp).resolve()
        copy_workspace(root, fixture=False)
        # Isolate the components from session startup and supply raw inputs.
        client = root / "apps/client"
        (client / "app.html").write_text('<p id="pending">{{ pending }}</p><router-outlet></router-outlet>')
        for file in ("article-component.nx", "article.html"):
            shutil.copyfile(ROOT / "tools/fixtures/http-segment" / file, client / "pages" / file)
        route = "/article/start"
        page = b'<app-root id="app"></app-root><script type="module" src="/main.mjs"></script>'
        for profile in PROFILES:
            build(root, "client", profile)
            js = root / ".naxus/out/client" / profile / "main.mjs"
            server.files = {route: ("text/html", page), "/main.mjs": ("text/javascript", js.read_bytes())}
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                with dev["tab"](chrome, root / profile, f"http://127.0.0.1:{server.server_port}{route}") as ev:
                    exercise(ev, dev["until"])
            finally:
                server.shutdown()
                thread.join()
            print(profile, "reader, comments, edit, favorite, change paths and expectedActor OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT.parent / "naxus/compiler")
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    args = parser.parse_args()
    check(args.compiler.resolve(), args.chrome)
