"""Disposable keys and independent JWT checks. Never part of a running API."""
from base64 import urlsafe_b64encode
import hashlib
from pathlib import Path
import secrets
import socket
import time

from cryptography.hazmat.primitives import serialization as pem
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

ACCESS = "access-token"
REFRESH = "refresh-token"
PENDING = "pending-registration"
CSRF = "csrf-session-id"
XSRF = "XSRF-TOKEN"
FLOW = "login-state"
LIFETIME = {ACCESS: 900, REFRESH: 1209600, PENDING: 3600, CSRF: 31536000, XSRF: None, FLOW: 300}
FIXTURES = Path(__file__).parent / "fixtures"


def keypair():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def digest(value):
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def challenge(value):
    return urlsafe_b64encode(hashlib.sha256(value.encode("ascii")).digest()).rstrip(b"=").decode()


class FixtureKeys:
    def __init__(self, provider, certs):
        self.provider = provider
        self.certs = certs
        self.private_key = keypair()
        self.csrf_key = secrets.token_bytes(32)

    def local_browser(self):
        # Fix the loopback origin before the API starts. Never learn an
        # origin from the browser Host or from a forwarded request.
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1", 0))
            self.web_port = reserved.getsockname()[1]
        self.provider.origin = f"http://127.0.0.1:{self.web_port}"

    def install(self, root, env):
        folder = root / "apps/server/auth"
        (folder / "google-endpoints.nx").write_text(
            (FIXTURES / "google-endpoints.nx").read_text().replace("PORT", str(self.provider.port)))
        (folder / "session-keys.nx").write_bytes((FIXTURES / "session-keys.nx").read_bytes())
        if hasattr(self, "web_port"):
            # Only the historical HTTP browser fixture uses non-Secure
            # cookies. Token exchange and key retrieval still require HTTPS.
            settings = folder / "google-settings.nx"
            source = settings.read_text()
            guard = 'if (origin.startsWith("https://") == false) { return false; }'
            local = f'if (origin == "http://127.0.0.1:{self.web_port}") {{ return true; }}'
            if local not in source:
                assert source.count(guard) == 1 and source.count("secure(): boolean { return true; }") == 1
                settings.write_text(source.replace(guard, local + "\n    " + guard).replace(
                    "secure(): boolean { return true; }", "secure(): boolean { return false; }"))
        return dict(env, REALWORLD_GOOGLE_CLIENT_ID=self.provider.client_id,
                    REALWORLD_GOOGLE_CLIENT_SECRET=self.provider.secret, REALWORLD_ORIGIN=self.provider.origin,
                    SSL_CERT_FILE=str(self.certs / "root.pem"), SSL_CERT_DIR=str(self.certs),
                    RW_TEST_SIGN=self.private_key.private_bytes(
                        pem.Encoding.PEM, pem.PrivateFormat.PKCS8, pem.NoEncryption()).decode(),
                    RW_TEST_VERIFY=self.private_key.public_key().public_bytes(
                        pem.Encoding.PEM, pem.PublicFormat.SubjectPublicKeyInfo).decode(),
                    RW_TEST_CSRF=urlsafe_b64encode(self.csrf_key).rstrip(b"=").decode())

    def sign(self, purpose, browser, **claims):
        now = int(time.time())
        return jwt.encode(dict(claims, iss="realworld", aud=purpose, iat=now, exp=now + LIFETIME[purpose],
                               jti=secrets.token_urlsafe(24), binding=digest(browser)),
                          self.private_key, algorithm="RS256", headers={"typ": purpose + "+jwt"})
