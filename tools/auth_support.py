"""Isolated issuer, disposable signing keys and an HTTP client for local checks."""
from contextlib import contextmanager
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler
import json
import secrets
import sys
from threading import Lock, Thread
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from check_workspace import ROOT
from tags_server import native

sys.path.insert(0, str(ROOT / "apps/server"))
from identity.credentials import Credentials, FLOW, XSRF
from identity.gateway import LOGIN, CALLBACK, PrivateServer, serve
from identity.oidc import challenge, request_json


def keypair():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Provider:
    secure = False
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

    def exchange(self, fields):
        return request_json(HTTPConnection("127.0.0.1", self.port, timeout=5), "/token", fields)

    def keys(self):
        return request_json(HTTPConnection("127.0.0.1", self.port, timeout=5), "/jwks")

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
            key = jwt.algorithms.RSAAlgorithm.to_jwk(provider.key.public_key(), as_dict=True)
            self.send(json.dumps({"keys": [dict(key, kid="local", alg="RS256", use="sig")]}).encode())
            return
        if path != "/authorize":
            return self.send_error(404)
        params = dict(parse_qsl(query))
        user = params.pop("who", None)
        if user:
            self.send_response(302)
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
        fields = dict(parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        self.send(json.dumps(self.server.provider.redeem(fields)).encode())


@contextmanager
def issuer():
    provider = Provider()
    with PrivateServer(("127.0.0.1", 0), Issuer) as server:
        server.provider = provider
        provider.port = server.server_port
        # Use a different host so the browser never sends app cookies to the issuer.
        provider.authorization = f"http://localhost:{server.server_port}/authorize"
        keys = Credentials(provider, keypair(), secrets.token_bytes(32))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        thread.start()
        try:
            yield keys
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def authenticated(root, profile, env, keys):
    bridge = secrets.token_hex(32)
    with native(root, profile, dict(env, REALWORLD_BRIDGE=bridge)) as port, serve(port, bridge, keys) as api:
        if not hasattr(keys.oauth.provider, "origin"):
            keys.oauth.provider.origin = f"http://127.0.0.1:{api}"
        yield api, port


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
        assert url.hostname == "localhost"
        status, headers, _ = call(url.port, "GET", url.path + "?" + url.query + "&who=" + who)
        assert status == 302
        result = urlsplit(dict(headers)["Location"])
        return result.path + "?" + result.query

    def login(self, who="writer", target="/"):
        assert self.request(self.start(who), 302) == target
        return self
