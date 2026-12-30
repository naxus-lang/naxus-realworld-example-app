"""Exercise initial reads and local analytics with the actual client and native fetch."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import runpy
import sys
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit

from check_workspace import ROOT, PROFILES, copy_workspace
from route_pages import RoutePages

SESSION = "/api/auth/check-session"
READS = {"/api/articles": b'{"articles":[],"articlesCount":0}', "/api/tags": b'{"tags":["sdk"]}'}


def sdk_probe(root, profile):
    # Exercise the internal SDK policy separately from the current consent UI.
    # No additional HttpClient method is required by the application.
    probe = root / "probe"
    probe.mkdir()
    (probe / "naxus.toml").write_text('name="policy"\nversion="1"\nentry="main.nx"\n')
    (probe / "index.html").write_text("<http-probe></http-probe>")
    (probe / "main.nx").write_text("""import { WebApplication } from '@naxus/app';
import { Probe } from './probe.nx';

@WebApplication({ root: Probe })
class App { run() { return 0.0; } }
""")
    (probe / "probe.html").write_text("<span>Probe</span>")
    (probe / "probe.nx").write_text("""import { HttpTransport } from '@naxus/browser/http-transport';

@Component({ selector: "http-probe", templateUrl: "./probe.html" })
class Probe {
  constructor(private transport: HttpTransport) {}
  done(): void {}
  onInit(): void {
    let ticket = this.transport.anonymous("/_analytics", "ja HomeRoute", this.done);
  }
}
""")
    flags = ["--release"] if profile == "release" else []
    subprocess.run(["naxus", "build", *flags], cwd=probe, check=True, timeout=60)
    return (probe / "out" / profile / "main.mjs").read_bytes()


class Local(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, kind, data, *, mark=False):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        if mark:
            self.send_header("Set-Cookie", "probe=present; Path=/")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in READS or path == SESSION:
            self.server.reads.append((path, "Cookie" in self.headers))
            self.send("application/json", READS.get(path, b'{"authenticated":false}'))
        elif path == "/ja":
            self.send("text/html", self.server.index, mark=True)
        elif path == "/sdk.mjs":
            self.send("text/javascript", self.server.probe)
        elif path == "/ja/main.mjs":
            self.send("text/javascript", self.server.pages.script)
        elif path == "/ja/marked.mjs":
            self.send("text/javascript", self.server.pages.marked)
        else:
            self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append((self.path == "/_analytics", body == b"ja HomeRoute",
                                  any(name in self.headers for name in ("Cookie", "Authorization", "Referer"))))
        self.send("text/plain", b"")


def exercise(dev, chrome, profile):
    with TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Local) as server:
        base = Path(tmp).resolve()
        server.probe = sdk_probe(base, profile)
        root = base / "web"
        root.mkdir()
        copy_workspace(root, fixture=False)
        (root / ".naxus/out/client" / profile).mkdir(parents=True)
        pages = server.pages = RoutePages(root, profile)
        assert not re.search(rb"\bfetch\s*=(?!=)", pages.script)
        assert not re.search(rb"\bfetch\s*=(?!=)", pages.renderer.read_bytes())
        server.reads, server.posts = [], []
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            origin = f"http://127.0.0.1:{server.server_port}"
            target = "/ja?tag=sdk"
            observed = []
            code, server.index = pages.page(pages.index, target, server.server_port, observed.extend, origin)
            assert code == 200 and sorted(observed) == sorted(READS), (code, observed)
            assert sorted(server.reads) == sorted((path, False) for path in READS)
            server.reads.clear()
            with dev["tab"](chrome, root / "chrome", origin + target) as ev:
                dev["until"](lambda: ev("document.querySelector('#app')?.dataset.start === 'attached'"))
                dev["until"](lambda: ev("document.body.innerText.includes('未ログイン')"))
                assert server.reads == [(SESSION, True)] and not server.posts, server.reads
                assert ev("document.cookie.includes('probe=present')")
                ev("document.getElementById('accept').click()")
                dev["until"](lambda: bool(server.posts))
                assert server.posts == [(True, True, False)], server.posts
                ev("document.body.append(document.createElement('http-probe')); void import('/sdk.mjs')")
                dev["until"](lambda: len(server.posts) >= 2)
                assert server.posts == [(True, True, False)] * 2, server.posts
                assert server.reads == [(SESSION, True)]
        finally:
            server.shutdown()
            thread.join()
        print(profile, "two public reads reused, one credentialed session, matching anonymous local POSTs from consent and SDK OK")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT.parent / "naxus/compiler")
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    args = parser.parse_args()
    scripts = args.compiler.resolve() / "scripts/bootstrap"
    sys.path.insert(0, str(scripts))
    dev = runpy.run_path(str(scripts / "test-dev.py"))
    for profile in PROFILES:
        exercise(dev, args.chrome, profile)
