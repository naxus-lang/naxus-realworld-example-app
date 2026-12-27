"""Authorization code flow. Issuer configuration never comes from a request."""
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPSConnection
import json
import re
import secrets
from threading import Lock
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

import jwt


def challenge(verifier):
    return urlsafe_b64encode(sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")


def checked_identity(sub, email):
    if not isinstance(sub, str) or not re.fullmatch(r"[\x21-\x7e]{1,255}", sub):
        raise ValueError("subject")
    if not isinstance(email, str) or len(email) > 320 or not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise ValueError("email")
    if not re.fullmatch(r"[\x21-\x7e]+", email):
        raise ValueError("email")
    return sub, email


def request_json(conn, path, fields=None):
    # Never follow a redirect with the authorization code or client secret.
    try:
        if fields is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, urlencode(fields), {"Content-Type": "application/x-www-form-urlencoded"})
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("provider response")
        data = response.read(262145)
        if len(data) > 262144:
            raise ValueError("provider response length")
        return json.loads(data)
    finally:
        conn.close()


class Google:
    authorization = "https://accounts.google.com/o/oauth2/v2/auth"
    issuers = ("https://accounts.google.com", "accounts.google.com")
    secure = True

    def __init__(self, client_id, client_secret, origin):
        parsed = urlsplit(origin)
        if not (client_id and client_secret and parsed.hostname and parsed.scheme == "https"
                and parsed.username is None and origin == "https://" + parsed.netloc):
            raise ValueError("explicit HTTPS origin and client credentials required")
        self.client_id, self.secret, self.origin = client_id, client_secret, origin

    def exchange(self, fields):
        return request_json(HTTPSConnection("oauth2.googleapis.com", timeout=5), "/token", fields)

    def keys(self):
        return request_json(HTTPSConnection("www.googleapis.com", timeout=5), "/oauth2/v3/certs")


@dataclass(repr=False)
class Flow:
    until: float
    binding: str
    verifier: str
    nonce: str


class Authorization:
    def __init__(self, provider):
        self.provider = provider
        self.lock = Lock()
        self.flows = {}

    @property
    def callback(self):
        return self.provider.origin + "/api/auth/callback"

    def start(self):
        state = secrets.token_urlsafe(32)
        flow = Flow(time.monotonic() + 300, secrets.token_urlsafe(32),
                    secrets.token_urlsafe(48), secrets.token_urlsafe(32))
        with self.lock:
            self.flows = {k: v for k, v in self.flows.items() if v.until > time.monotonic()}
            if len(self.flows) >= 2048:
                raise ValueError("busy")
            self.flows[state] = flow
        params = dict(response_type="code", client_id=self.provider.client_id, redirect_uri=self.callback,
                      scope="openid email profile", prompt="select_account", state=state, nonce=flow.nonce,
                      code_challenge=challenge(flow.verifier), code_challenge_method="S256")
        return self.provider.authorization + "?" + urlencode(params), flow.binding

    def finish(self, query, binding):
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=24)
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("duplicate")
        with self.lock:
            flow = self.flows.get(data.get("state"))
            if not flow or flow.until <= time.monotonic() or not secrets.compare_digest(flow.binding, binding):
                raise ValueError("invalid state")
            del self.flows[data["state"]]
        if "error" in data:
            if "code" in data:
                raise ValueError("ambiguous")
            return "access_denied"
        if not data.get("code"):
            return "no_code"
        if "iss" in data and data["iss"] not in self.provider.issuers:
            raise ValueError("issuer")
        result = self.provider.exchange(dict(grant_type="authorization_code", client_id=self.provider.client_id,
                                             client_secret=self.provider.secret, redirect_uri=self.callback,
                                             code=data["code"], code_verifier=flow.verifier))
        token = result.get("id_token")
        if not token:
            return "no_id_token"
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid or header.get("alg") != "RS256":
            raise ValueError("header")
        keys = [key for key in self.provider.keys()["keys"] if key.get("kid") == kid
                and key.get("kty") == "RSA" and key.get("use", "sig") == "sig" and key.get("alg", "RS256") == "RS256"]
        if len(keys) != 1:
            raise ValueError("key")
        key = jwt.PyJWK.from_dict(keys[0], algorithm="RS256").key
        if key.key_size < 2048:
            raise ValueError("key size")
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=self.provider.client_id,
                            issuer=self.provider.issuers, options={"strict_aud": True, "require": [
                                "iat", "exp", "iss", "aud", "nonce", "sub", "email", "email_verified"]})
        if claims["nonce"] != flow.nonce or claims["email_verified"] is not True:
            raise ValueError("identity")
        if claims.get("azp", self.provider.client_id) != self.provider.client_id:
            raise ValueError("authorized party")
        return checked_identity(claims["sub"], claims["email"])
