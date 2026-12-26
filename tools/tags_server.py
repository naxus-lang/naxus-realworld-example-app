"""Build a disposable copy of the workspace and serve it on loopback."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
import threading
import time

import boundaries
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
def native(root, profile):
    entry = root / "apps/server/main.nx"
    original = entry.read_text()
    # HttpServer defaults to IPv4 loopback and requires a literal port.
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        port = reserved.getsockname()[1]
        assert original.count("listen(19273)") == 1
        entry.write_text(original.replace("listen(19273)", f"listen({port})"))
        try:
            build(root, "server", profile)
        finally:
            entry.write_text(original)
    proc = subprocess.Popen([root / ".naxus/out/server" / profile / "server"], cwd=root)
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
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def relay(self, data=None):
        # Keep the upstream authority fixed, including across a 3xx.
        forwarded = {}
        for name in ("Accept", "Content-Type", "Cookie", "X-Xsrf-Token"):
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
                self.send_header(name, value)
        if status != 204:
            self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def favorite(self):
        parts = self.path.split("/")
        return (len(parts) == 5 and parts[:3] == ["", "api", "articles"]
                and bool(parts[3]) and parts[4] == "favorite")

    def do_POST(self):
        if self.path not in ("/api/articles", "/api/auth/logout", "/api/auth/refresh", "/api/auth/register") and not self.favorite():
            return self.send_error(404)
        self.receive_entity()

    def do_PUT(self):
        prefix = "/api/articles/"
        if not self.path.startswith(prefix) or "/" in self.path[len(prefix):] or len(self.path) == len(prefix):
            return self.send_error(404)
        self.receive_entity()

    def do_DELETE(self):
        if self.favorite():
            return self.receive_entity()
        self.do_PUT()

    def receive_entity(self):
        sizes = self.headers.get_all("Content-Length", [])
        if (self.command == "DELETE" or self.favorite()) and not sizes and "Transfer-Encoding" not in self.headers:
            return self.relay()
        if "Transfer-Encoding" in self.headers or len(sizes) != 1 or not sizes[0].isascii() or not sizes[0].isdigit():
            return self.send_error(400)
        if len(sizes[0]) > 7 or int(sizes[0]) > 1048576:
            return self.send_error(413)
        data = self.rfile.read(int(sizes[0]))
        if len(data) != int(sizes[0]):
            return self.send_error(400)
        self.relay(data)

    def do_GET(self):
        if self.path.partition("?")[0] in ("/", "/register"):
            self.reply(200, "text/html; charset=utf-8", self.server.index)
        elif self.path.partition("?")[0] == "/login":
            # Keep the error text independent of the incoming query.
            notice = '<p role="alert">ログインは完了しませんでした。</p>'.encode()
            self.reply(200, "text/html; charset=utf-8", self.server.index.replace(b'<main id="app">', notice + b'<main id="app">'))
        elif self.path == "/main.mjs":
            self.reply(200, "text/javascript; charset=utf-8", self.server.script)
        elif self.path in ("/api/auth/check-session", "/api/auth/me", "/api/auth/pending-registration",
                            "/api/auth/login/google", "/api/auth/local-consent") or (
                self.path.partition("?")[0] == "/api/auth/callback"):
            self.relay()
        elif self.path == "/api/tags" or self.path.partition("?")[0] == "/api/articles":
            self.reply(*get(self.server.api, self.path))
        else:
            self.send_error(404)


@contextmanager
def gateway(root, profile, port, handler=Gateway):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        server.index = (root / "apps/client/index.html").read_bytes()
        server.script = (root / ".naxus/out/client" / profile / "main.mjs").read_bytes()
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
        with native(work, "debug") as api, gateway(work, "debug", api) as web:
            print(web.origin, flush=True)
            try:
                threading.Event().wait()
            except KeyboardInterrupt:
                pass
