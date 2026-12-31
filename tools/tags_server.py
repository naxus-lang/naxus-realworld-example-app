"""Build a disposable copy of the workspace and serve it on loopback."""
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import socket
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

import boundaries
import discovery
from locales import PREFIX, preferred
from route_pages import SERVER, CLIENT
from route_pages import RoutePages
from check_workspace import ROOT, build, copy_workspace


def get(port, path="/api/tags"):
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        return response.status, response.getheader("Content-Type"), response.read()
    finally:
        conn.close()


@contextmanager
def native(root, profile, env=None):
    build(root, "server", profile)
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
    binary = root / ".naxus/out/server" / profile / "server"
    proc = subprocess.Popen([binary, "--port", str(port)], cwd=root, env=env)
    try:
        for _ in range(200):
            if proc.poll() is not None:
                raise RuntimeError(f"Native server exited with {proc.returncode}")
            try:
                get(port, "/ready")
                break
            except ConnectionRefusedError:
                time.sleep(.025)
        else:
            raise TimeoutError("Native server did not start")
        yield port
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, mime, data):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("X-Content-Type-Options", "nosniff")
        if mime.startswith("text/html"):
            self.send_header("X-Robots-Tag", "noindex, nofollow")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; base-uri 'none'")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def relay(self, data=None):
        # Keep the upstream authority fixed, including across a 3xx.
        forwarded = {}
        for name in ("Accept", "Content-Type", "Cookie", "Origin", "X-Xsrf-Token", "Article-Version", "Idempotency-Key"):
            values = self.headers.get_all(name, [])
            if len(values) > 1:
                return self.send_error(400)
            if values:
                forwarded[name] = values[0]
        upstream = HTTPConnection("127.0.0.1", self.server.api, timeout=10)
        try:
            upstream.request(self.command, self.path, data, forwarded)
            response = upstream.getresponse()
            raw = response.read()
            self.forward_response(response.status, response.getheaders(), raw)
        finally:
            upstream.close()

    def forward_response(self, status, headers, raw):
        self.send_response(status)
        for name, value in headers:
            if name.lower() in ("content-type", "set-cookie", "location"):
                if (name.lower() == "location" and self.server.consent and
                        self.path == "/api/auth/login/google" and self.command == "GET"):
                    # Route only this fixture's consent UI to the HTTP test listener.
                    # The API talks to the separate TLS listener for tokens and JWKS.
                    src, dst = self.server.consent
                    if value.startswith(src):
                        value = dst + value[len(src):]
                if (name.lower() == "location" and self.server.pages and
                        self.path.partition("?")[0] == "/api/auth/callback" and
                        self.headers.get("Sec-Fetch-Mode") == "navigate"):
                    result = {"/": "success", "/register": "register"}.get(value, "denied")
                    value = "/_return/" + result
                self.send_header(name, value)
        if status != 204:
            self.send_header("Content-Length", str(len(raw)))
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def entity(self, pattern):
        if not re.fullmatch(pattern, self.path.partition("?")[0]):
            return self.send_error(404)
        self.receive_entity()

    def do_POST(self):
        if self.path == "/_analytics" and self.server.pages:
            lengths = self.headers.get_all("Content-Length", [])
            if ("Cookie" in self.headers or "Authorization" in self.headers or "Referer" in self.headers
                    or self.headers.get("Origin") != self.server.origin or "Transfer-Encoding" in self.headers
                    or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]?", lengths[0])):
                return self.reply(400, "text/plain", b"")
            event = self.rfile.read(int(lengths[0])).decode("ascii", "replace").split(" ")
            if len(event) != 2 or event[0] not in ("en", "ja") or event[1] not in SERVER | CLIENT:
                return self.reply(400, "text/plain", b"")
            self.observe_event(*event)
            return self.reply(204, "text/plain", b"")
        self.entity(r"/api/(?:articles(?:/[^/]+/(?:comments|favorite))?|profiles/[^/]+/follow|auth/(?:logout|refresh|register))")

    def do_PUT(self):
        self.entity(r"/api/(?:user|articles/[^/]+)")

    def do_DELETE(self):
        self.entity(r"/api/(?:articles/[^/]+(?:/favorite|/comments/[^/]+)?|profiles/[^/]+/follow)")

    def receive_entity(self):
        sizes = self.headers.get_all("Content-Length", [])
        if (self.command == "DELETE" or self.path.partition("?")[0].endswith(("/favorite", "/follow"))) and not sizes and "Transfer-Encoding" not in self.headers:
            return self.relay()
        if "Transfer-Encoding" in self.headers or len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit():
            return self.send_error(400)
        if len(sizes[0]) > 7 or int(sizes[0]) > 1048576:
            return self.send_error(413)
        data = self.rfile.read(int(sizes[0]))
        if len(data) != int(sizes[0]):
            return self.send_error(400)
        self.relay(data)

    def observe_initial(self, paths):
        pass

    def observe_event(self, lang, route):
        # Count only the two allowlisted dimensions, in process memory.
        with self.server.count_lock:
            counts = self.server.counts
            counts[lang, route] = counts.get((lang, route), 0) + 1

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if self.server.pages:
            if path in ("/en/main.mjs", "/ja/main.mjs"):
                pages = self.server.english if path.startswith("/en/") else self.server.pages
                script = pages.script
                return self.reply(200, "text/javascript; charset=utf-8", script)
            if path in ("/en/marked.mjs", "/ja/marked.mjs"):
                return self.reply(200, "text/javascript; charset=utf-8", self.server.pages.marked)
            if path in ("/_return/success", "/_return/register", "/_return/denied"):
                return self.reply(200, "text/html; charset=utf-8", self.server.landing)
            if path == "/robots.txt":
                return self.reply(200, "text/plain; charset=utf-8", discovery.robots(self.server.origin))
            if path == "/sitemap.xml":
                try:
                    xml = discovery.sitemap(self.server.origin, get(self.server.api, "/api/sitemap"))
                except (ValueError, OSError, HTTPException):
                    return self.reply(503, "text/plain", b"")
                return self.reply(200, "application/xml; charset=utf-8", xml)
            if path == "/og":
                try:
                    data = discovery.image(query, self.server.pages.renderer.parent)
                except ValueError:
                    return self.reply(400, "text/plain", b"")
                except (OSError, subprocess.SubprocessError):
                    return self.reply(503, "text/plain", b"")
                return self.reply(200, "image/png", data)
        if path == "/main.mjs":
            self.reply(200, "text/javascript; charset=utf-8", self.server.script)
        elif self.path in ("/api/auth/check-session", "/api/auth/me", "/api/auth/pending-registration",
                            "/api/auth/login/google", "/api/auth/local-consent") or (
                self.path.partition("?")[0] == "/api/auth/callback"):
            self.relay()
        elif self.path == "/api/tags":
            self.reply(*get(self.server.api, self.path))
        elif (self.path.partition("?")[0] in ("/api/articles", "/api/user", "/api/sitemap")
              or self.path.startswith(("/api/articles/", "/api/profiles/"))):
            self.relay()
        elif (path not in ("/api", "/favicon.ico") and not path.startswith("/api/")
              and (self.server.pages or path in ("/", "/register", "/login") or "text/html" in self.headers.get("Accept", ""))):
            # The router owns deep links and its own notFound view, never API fallbacks.
            status, html = 200, self.server.index
            if self.server.pages:
                if not self.path.startswith("/") or len(self.path) > 8192 or not self.path.isascii() or re.search(r"[\\\x00-\x1f\x7f]", self.path):
                    return self.reply(400, "text/plain", b"")
                match = PREFIX.match(path)
                if not match:
                    lang = preferred(self.headers.get("Accept-Language", ""))
                    suffix = ("" if path == "/" else path) + ("?" + query if query else "")
                    self.send_response(302)
                    self.send_header("Location", "/" + lang + suffix)
                    self.send_header("Vary", "Accept-Language")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                pages = self.server.pages
                if match[1] == "en":
                    pages = self.server.english
                    html = pages.index
                status, html = pages.page(html, self.path, self.server.api, self.observe_initial, self.server.origin)
            self.reply(status, "text/html; charset=utf-8", html)
        else:
            self.send_error(404)


@contextmanager
def gateway(root, profile, port, handler=Gateway, *, web_port=0, consent=None):
    with ThreadingHTTPServer(("127.0.0.1", web_port), handler) as server:
        server.index = (root / "apps/client/index.html").read_bytes()
        server.script = (root / ".naxus/out/client" / profile / "main.mjs").read_bytes()
        # The historical wire fixture supplies its own entry without this marker.
        server.pages = None
        if b"data-route-pages" in server.index:
            server.pages = RoutePages(root, profile)
            server.english = RoutePages(root, profile, "en")
            server.english.slots = server.pages.slots
            server.script = server.pages.script
            server.landing = (root / "apps/client/initial/return.html").read_bytes()
            server.counts, server.count_lock = {}, threading.Lock()
        server.consent = consent
        server.api = port
        server.origin = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    boundaries.check(ROOT)
    with TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        copy_workspace(work, fixture=False)
        build(work, "client", "debug")
        from article_db import database, prune_tool
        from auth_support import authenticated, issuer
        with database() as (project, env), issuer(browser=True) as keys, authenticated(work, "debug", env, keys) as api, gateway(work, "debug", api, web_port=keys.web_port, consent=keys.consent) as web:
            assert keys.provider.origin == web.origin
            prune = prune_tool(project.sdk, work, "debug")
            print(web.origin, flush=True)
            try:
                while True:
                    time.sleep(60)
                    subprocess.run([prune], env=env, check=True, timeout=10)
            except KeyboardInterrupt:
                pass
