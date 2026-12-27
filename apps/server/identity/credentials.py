"""Cookie cryptography and translation between the public and private listeners."""
import hashlib
import hmac
import re
import secrets
import time
from threading import Lock

import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from .oidc import Authorization, checked_identity

ACCESS = "access-token"
REFRESH = "refresh-token"
PENDING = "pending-registration"
CSRF = "csrf-session-id"
XSRF = "XSRF-TOKEN"
FLOW = "login-state"
LIFETIME = {ACCESS: 900, REFRESH: 1209600, PENDING: 3600, CSRF: 31536000, XSRF: None, FLOW: 300}


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def cookies(raw):
    values = {}
    for pair in raw.split(";"):
        key, _, value = pair.strip().partition("=")
        if key in LIFETIME:
            if key in values:
                raise ValueError("duplicate cookie")
            values[key] = value if re.fullmatch(r"[A-Za-z0-9_.~-]{0,2048}", value) else "invalid"
    return values


class Credentials:
    def __init__(self, provider, private_key, csrf_key):
        if not isinstance(private_key, RSAPrivateKey) or private_key.key_size < 2048 or len(csrf_key) < 32:
            raise ValueError("signing keys required")
        self.oauth = Authorization(provider)
        self.private_key, self.csrf_key = private_key, csrf_key
        self.pending = {}
        self.lock = Lock()

    def cookie(self, name, value):
        path = "/api/auth" if name in (REFRESH, FLOW) else "/"
        age = LIFETIME[name]
        if value and not re.fullmatch(r"[A-Za-z0-9_.~-]{1,2048}", value):
            raise ValueError("cookie size or encoding")
        line = f"{name}={value}; Path={path}; SameSite=Lax"
        if name != XSRF:
            line += "; HttpOnly"
        if self.oauth.provider.secure:
            line += "; Secure"
        if not value:
            line += "; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT"
        elif age:
            line += f"; Max-Age={age}"
        return line

    def xsrf(self, browser):
        return hmac.digest(self.csrf_key, ("csrf-v1." + browser).encode("ascii"), "sha256").hex()

    def sign(self, purpose, browser, **claims):
        now = int(time.time())
        return jwt.encode(dict(claims, iss="realworld", aud=purpose, iat=now, exp=now + LIFETIME[purpose],
                               jti=secrets.token_urlsafe(24), binding=digest(browser)),
                          self.private_key, algorithm="RS256", headers={"typ": purpose + "+jwt"})

    def verify(self, purpose, value, browser):
        if not value or not browser:
            return None
        try:
            decoded = jwt.decode_complete(value, self.private_key.public_key(), algorithms=["RS256"],
                                          issuer="realworld", audience=purpose,
                                          options={"strict_aud": True, "require": [
                                              "sub", "iat", "exp", "jti", "iss", "aud", "binding"]})
            claims = decoded["payload"]
            if decoded["header"].get("typ") != purpose + "+jwt" or claims["binding"] != digest(browser):
                return None
            if type(claims["exp"]) is not int or type(claims["iat"]) is not int:
                return None
            if claims["exp"] - claims["iat"] != LIFETIME[purpose]:
                return None
            if purpose == ACCESS:
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", claims["sub"]):
                    return None
                if type(claims.get("sid")) is not int or not 1 <= claims["sid"] <= 2147483647:
                    return None
                return str(claims["sid"]) + "." + claims["sub"]
            with self.lock:
                if self.pending.get(digest(value), 0) <= time.time():
                    return None
            return checked_identity(claims["sub"], claims["email"])
        except (jwt.PyJWTError, ValueError, KeyError, TypeError, OverflowError):
            return None

    def remember(self, token):
        with self.lock:
            now = time.time()
            self.pending = {k: v for k, v in self.pending.items() if v > now}
            if len(self.pending) >= 2048:
                raise ValueError("busy")
            self.pending[digest(token)] = now + LIFETIME[PENDING]


class Envelope:
    """One request. No bearer token, provider credentials or browser headers reach SQL."""
    def __init__(self, keys, jar, header):
        self.keys, self.jar = keys, jar
        self.browser = jar.get(CSRF, "")
        if not re.fullmatch("[0-9a-f]{64}", self.browser):
            self.browser = ""
        self.valid = bool(self.browser and header.isascii() and
                          secrets.compare_digest(header, jar.get(XSRF, "")) and
                          secrets.compare_digest(header, keys.xsrf(self.browser)))
        self.new_browser = secrets.token_hex(32)
        self.new_refresh = secrets.token_hex(64)
        self.identity = None

    def upstream(self, route, bridge):
        claims = {"bridge": bridge}
        if self.valid:
            claims["csrf"] = "verified"
        access = self.keys.verify(ACCESS, self.jar.get(ACCESS), self.browser)
        if access:
            claims["access"] = access
        headers = {}
        if route.startswith("/api/auth/"):
            refresh = self.jar.get(REFRESH)
            if refresh:
                claims["refresh"] = (digest(refresh + "." + self.browser)
                                     if self.browser and re.fullmatch("[0-9a-f]{128}", refresh) else "invalid")
            if route in ("/api/auth/callback", "/api/auth/register"):
                claims["new-digest"] = digest(self.new_refresh + "." + self.new_browser)
            if route in ("/api/auth/pending-registration", "/api/auth/register") and self.jar.get(PENDING):
                claims[PENDING] = "present"
                self.identity = self.keys.verify(PENDING, self.jar[PENDING], self.browser)
            if self.identity:
                headers["X-Provider-Sub"], headers["X-Provider-Email"] = self.identity
        headers["Cookie"] = "; ".join(k + "=" + v for k, v in claims.items())
        return headers

    def publish(self, fields):
        # The Native server chooses issue/refresh/clear only after commit.
        # Sign all directives before sending any header to the browser.
        directives = {}
        for key, line in fields:
            if key.lower() == "set-cookie":
                name, value = line.split(";", 1)[0].split("=", 1)
                if name not in (ACCESS, REFRESH, PENDING) or name in directives:
                    raise ValueError("unexpected directive")
                directives[name] = value
        rotate = REFRESH in directives or PENDING in directives
        browser = self.new_browser if rotate or not self.browser else self.browser
        output = []
        if browser != self.browser:
            output.append(self.keys.cookie(CSRF, browser))
        if browser != self.browser or self.jar.get(XSRF) != self.keys.xsrf(browser):
            output.append(self.keys.cookie(XSRF, self.keys.xsrf(browser)))
        for name, value in directives.items():
            if name == PENDING and self.jar.get(PENDING):
                with self.keys.lock:
                    self.keys.pending.pop(digest(self.jar[PENDING]), None)
            if value:
                if name == ACCESS:
                    sid, public_id = value.split(".", 1)
                    value = self.keys.sign(ACCESS, browser, sid=int(sid), sub=public_id)
                elif name == REFRESH:
                    value = self.new_refresh
                else:
                    sub, email = self.identity
                    value = self.keys.sign(PENDING, browser, sub=sub, email=email)
                    self.keys.remember(value)
            output.append(self.keys.cookie(name, value))
        return output
