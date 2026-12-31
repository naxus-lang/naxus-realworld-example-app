"""Isolated issuer, disposable signing keys and an HTTP client for local checks."""
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPSConnection
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
from pathlib import Path
import runpy
import ssl
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import jwt
from article_db import COMPILER
from tags_server import native
from session_fixture import FixtureKeys, FLOW, XSRF, challenge, keypair

LOGIN = "/api/auth/login/google"
CALLBACK = "/api/auth/callback"
_issuers = {}


class PrivateServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Never log URLs, cookies or exception text.
        pass


class Provider:
    client_id = "local-client"
    issuers = ("https://issuer.example.invalid",)
    people = {"writer": ("local-subject-01", "writer@example.invalid"),
              "peer": ("local-subject-02", "peer@example.invalid"),
              "new": ("local-subject-03", "new@example.invalid"),
              "collision": ("local-subject-04", "writer@example.invalid")}

    def __init__(self):
        self.key = keypair()
        self.secret = secrets.token_urlsafe(32)
        self.codes = {}
        self.lock = Lock()
        self.fault = ""
        self.exchanges = 0
        self.requests = []
        self.people = dict(self.people)

    def authorize(self, params, who):
        if (params.get("client_id") != self.client_id or params.get("redirect_uri") != self.origin + CALLBACK
                or params.get("response_type") != "code" or params.get("code_challenge_method") != "S256"):
            raise ValueError("authorization")
        if who == "deny":
            return self.origin + CALLBACK + "?" + urlencode(dict(error="access_denied", state=params["state"]))
        code = secrets.token_urlsafe(32)
        with self.lock:
            self.codes[code] = (params, self.people[who], self.fault)
        return self.origin + CALLBACK + "?" + urlencode(dict(code=code, state=params["state"]))

    def redeem(self, fields):
        with self.lock:
            self.exchanges += 1
            item = self.codes.pop(fields["code"], None)
        if not item:
            return {}
        params, (sub, email), fault = item
        if (fields["client_id"] != self.client_id or fields["client_secret"] != self.secret
                or fields["redirect_uri"] != params["redirect_uri"] or fields["grant_type"] != "authorization_code"
                or challenge(fields["code_verifier"]) != params["code_challenge"] or fault == "missing"):
            return {}
        now = int(time.time())
        payload = dict(iss=self.issuers[0], aud=self.client_id, nonce=params["nonce"], iat=now, exp=now+300,
                       sub=sub, email=email, email_verified=True)
        if fault in payload:
            payload[fault] = {"exp": now-1, "iat": now+600, "email_verified": False}.get(fault, "")
        if fault == "azp":
            payload["azp"] = "other"
        return {"id_token": jwt.encode(payload, keypair() if fault == "signature" else self.key, algorithm="RS256",
                                       headers={"kid": "absent" if fault == "kid" else "local"})}


class Issuer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, mime="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        provider = self.server.provider
        path, _, query = self.path.partition("?")
        if path == "/jwks":
            provider.requests.append(("GET", path))
            key = jwt.algorithms.RSAAlgorithm.to_jwk(provider.key.public_key(), as_dict=True)
            self.send(json.dumps({"keys": [dict(key, kid="local", alg="RS256", use="sig")]}).encode())
            return
        if path != "/authorize":
            return self.send_error(404)
        params = dict(parse_qsl(query))
        user = params.pop("who", None)
        if user:
            self.send_response(302)
            self.send_header("Content-Length", "0")
            self.send_header("Location", provider.authorize(params, user))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        links = "".join(f'<p><a id="{k}" href="?{urlencode(dict(params, who=k))}">{v}</a></p>'
                        for k, v in (("writer", "ログインする"), ("peer", "別の利用者"), ("new", "新規登録に進む"),
                                     ("deny", "キャンセル")))
        self.send(('<!doctype html><meta charset=utf-8><title>ローカル認可</title><h1>ローカル認可</h1>'
                   '<p>隔離試験用です。Google には接続しません。</p>' + links).encode(), "text/html; charset=utf-8")

    def do_POST(self):
        if self.path != "/token":
            return self.send_error(404)
        self.server.provider.requests.append(("POST", self.path))
        fields = dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        self.send(json.dumps(self.server.provider.redeem(fields)).encode())


class LocalConsent(Issuer):
    # The historical HTTP UI runs on 127.0.0.1. Use a distinct localhost
    # origin for the disposable consent screen, with no token or key routes.
    def do_GET(self):
        if self.path.partition("?")[0] != "/authorize":
            return self.send_error(404)
        return super().do_GET()

    def do_POST(self):
        self.send_error(405)


class TlsIssuer(Issuer):
    protocol_version = "HTTP/1.1"

    def send(self, body, mime="application/json"):
        if mime != "application/json":
            return super().send(body, mime)
        data = json.loads(body)
        fault = self.server.provider.fault
        if self.path == "/jwks":
            if fault == "ambiguous":
                data["keys"].append(data["keys"][0])
            if fault == "usage":
                data["keys"][0]["use"] = "enc"
            if fault == "algorithm":
                data["keys"][0]["alg"] = "RS512"
        encoded = json.dumps(data, indent=2).encode()
        if self.path == "/token" and fault == "duplicate":
            encoded = b'{"id_token":"", ' + encoded[1:]
        super().send(b" \r\n" + encoded + b"\n", mime)


@contextmanager
def local_tls(certs):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certs / "chain.pem", certs / "server.key")
    with PrivateServer(("127.0.0.1", 0), TlsIssuer) as httpd:
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
        host = f"https://localhost:{httpd.server_port}"
        provider = Provider()
        provider.issuer = host
        provider.issuers = (host,)
        provider.origin = "https://app.example.invalid"
        provider.port = httpd.server_port
        httpd.provider = provider
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield httpd.server_port, provider
        finally:
            httpd.shutdown()
            thread.join()


@contextmanager
def issuer(*, browser=False):
    with TemporaryDirectory() as directory:
        certs = Path(directory)
        runpy.run_path(str(COMPILER / "scripts/bootstrap/http-tls.py"))["certificates"](certs)
        with local_tls(certs) as (port, provider):
            _issuers[port] = ssl.create_default_context(cafile=str(certs / "root.pem"))
            try:
                keys = FixtureKeys(provider, certs)
                if not browser:
                    yield keys
                    return
                keys.local_browser()
                with PrivateServer(("127.0.0.1", 0), LocalConsent) as consent:
                    consent.provider = provider
                    keys.consent = (f"https://localhost:{port}/authorize?",
                                    f"http://localhost:{consent.server_port}/authorize?")
                    thread = Thread(target=consent.serve_forever)
                    thread.start()
                    try:
                        yield keys
                    finally:
                        consent.shutdown()
                        thread.join()
            finally:
                del _issuers[port]


@contextmanager
def authenticated(root, profile, env, keys):
    # Only the API receives the DB service file and ephemeral issuer settings.
    with native(root, profile, keys.install(root, env)) as port:
        yield port


def call(port, method, path, headers=None, body=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=12)
    try:
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        return response.status, response.getheaders(), response.read()
    finally:
        conn.close()


def update(jar, fields):
    for name, value in fields:
        if name.lower() == "set-cookie":
            cookie = SimpleCookie(value)
            assert len(cookie) == 1
            for key, entry in cookie.items():
                if entry.value:
                    jar[key] = entry.value
                else:
                    jar.pop(key, None)


class Client:
    def __init__(self, port):
        self.port = port
        self.jar = {}

    def headers(self, articles=False):
        return {"Cookie": "; ".join(k + "=" + v for k, v in self.jar.items()
                                    if not articles or k not in ("refresh-token", FLOW)),
                "X-Xsrf-Token": self.jar.get(XSRF, "")}

    def request(self, path, expected=200, data=None, *, apply=True):
        headers = self.headers(path.startswith("/api/articles"))
        if data is not None:
            headers["Content-Type"] = "application/json"
        code, fields, body = call(self.port, "GET" if data is None else "POST", path, headers,
                                  None if data is None else json.dumps(data).encode())
        assert code == expected, (path.partition("?")[0], code, expected)
        self.fields = fields
        if apply:
            update(self.jar, fields)
        if code == 302:
            return dict(fields)["Location"]
        return json.loads(body) if body else None

    def start(self, who):
        url = urlsplit(self.request(LOGIN, 302))
        assert url.scheme == "https" and url.hostname == "localhost" and url.path == "/authorize"
        conn = HTTPSConnection("localhost", url.port, timeout=8, context=_issuers[url.port])
        try:
            conn.request("GET", url.path + "?" + url.query + "&who=" + who)
            response = conn.getresponse()
            assert response.status == 302
            result = urlsplit(response.getheader("Location"))
        finally:
            conn.close()
        return result.path + "?" + result.query

    def login(self, who="writer", target="/"):
        assert self.request(self.start(who), 302) == target
        return self
