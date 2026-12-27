"""Same-origin authentication adapter for the private Naxus listener."""
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import select
import socket
import time

import jwt

from .credentials import Envelope, FLOW, cookies

LOGIN = "/api/auth/login/google"
CALLBACK = "/api/auth/callback"
FORWARD = ("Accept", "Content-Type", "Idempotency-Key", "Article-Version")


class Gateway(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def reply(self, status, fields=(), body=b"", size=None):
        self.send_response(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in fields:
            self.send_header(name, value)
        if status != 204:
            self.send_header("Content-Length", str(size if size is not None else len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def process(self):
        try:
            self.dispatch()
        except (ValueError, UnicodeError, TypeError, KeyError, OverflowError, jwt.PyJWTError):
            self.reply(400)
        except (OSError, HTTPException):
            self.reply(503)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = process

    def dispatch(self):
        keys = self.server.keys
        for name in (*FORWARD, "Cookie", "X-Xsrf-Token", "Content-Length", "Origin", "Host"):
            if len(self.headers.get_all(name, [])) > 1:
                return self.reply(400)
        if "Transfer-Encoding" in self.headers or len(self.path) > 8192:
            return self.reply(400)
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 1048576:
            return self.reply(413)
        if self.command not in ("GET", "HEAD") and self.headers.get("Origin", keys.oauth.provider.origin) != keys.oauth.provider.origin:
            return self.reply(403)
        data = self.rfile.read(length)
        if len(data) != length:
            return self.reply(400)
        route, _, query = self.path.partition("?")
        if route.startswith("/api/auth/") and route not in (
                LOGIN, CALLBACK, "/api/auth/check-session", "/api/auth/me", "/api/auth/logout",
                "/api/auth/register", "/api/auth/pending-registration", "/api/auth/refresh"):
            return self.reply(404)
        jar = cookies(self.headers.get("Cookie", ""))
        request = Envelope(keys, jar, self.headers.get("X-Xsrf-Token", ""))
        if route == LOGIN and self.command == "GET":
            url, binding = keys.oauth.start()
            return self.reply(302, [("Location", url), ("Set-Cookie", keys.cookie(FLOW, binding))])
        extra = []
        if route == CALLBACK:
            if self.command != "GET":
                return self.reply(405)
            extra.append(("Set-Cookie", keys.cookie(FLOW, "")))
            try:
                identity = keys.oauth.finish(query, jar.get(FLOW, ""))
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, jwt.PyJWTError):
                identity = "invalid_token"
            if isinstance(identity, str):
                return self.reply(302, extra + [("Location", "/login?error=" + identity)])
            request.identity = identity
        headers = {name: self.headers[name] for name in FORWARD if name in self.headers}
        headers.update(request.upstream(route, self.server.bridge))
        conn = HTTPConnection("127.0.0.1", self.server.native, timeout=8)
        try:
            conn.request(self.command, route if route == CALLBACK else self.path, data or None, headers)
            # Relay cancellation while Native is waiting for a transaction.
            # The client must still reconcile if publication already started.
            until = time.monotonic() + 8
            while True:
                ready, _, _ = select.select([conn.sock, self.connection], [], [], max(0, until-time.monotonic()))
                if conn.sock in ready:
                    break
                if not ready:
                    raise TimeoutError()
                if not self.connection.recv(1, socket.MSG_PEEK):
                    return
                return self.reply(400)
            response = conn.getresponse()
            raw = response.read()
            fields = response.getheaders()
            status = response.status
            size = response.getheader("Content-Length") if self.command == "HEAD" else None
        finally:
            conn.close()
        extra.extend((k, v) for k, v in fields if k.lower() in ("location", "content-type"))
        extra.extend(("Set-Cookie", value) for value in request.publish(fields))
        self.reply(status, extra, raw, size)


class PrivateServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Never include request URLs, tokens, or exception text in a log.
        pass


@contextmanager
def serve(port, bridge, keys):
    with PrivateServer(("127.0.0.1", 0), Gateway) as server:
        server.native, server.bridge, server.keys = port, bridge, keys
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
