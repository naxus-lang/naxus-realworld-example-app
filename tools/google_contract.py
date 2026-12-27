"""Exercise Google settings offline. Replace only the outgoing TLS transport."""
from http.client import HTTPConnection
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

from auth_support import Client, issuer, LOGIN, CALLBACK
from identity.credentials import ACCESS, REFRESH, FLOW
from identity.oidc import Google
from identity.service import google_api
from tags_server import native


def google_contract(root, profile, env, attributes):
    def start_native(bridge):
        return native(root, profile, dict(env, REALWORLD_BRIDGE=bridge))

    with issuer() as keys:
        provider = keys.oauth.provider
        provider.issuers = ("https://accounts.google.com",)
        provider.origin = "https://client.example.invalid"
        calls = []

        class Offline(HTTPConnection):
            def __init__(self, host, timeout):
                self.destination = host
                super().__init__("127.0.0.1", provider.port, timeout=timeout)

            def request(self, method, url, *args, **kwargs):
                calls.append((self.destination, method, url))
                super().request(method, "/jwks" if url == "/oauth2/v3/certs" else url, *args, **kwargs)

        for origin in ("http://client.example.invalid", provider.origin + "/wrong"):
            try:
                Google(provider.client_id, provider.secret, origin)
            except ValueError:
                continue
            raise AssertionError("unsafe origin")
        with patch("identity.oidc.HTTPSConnection", Offline), google_api(
                origin=provider.origin, client_id=provider.client_id, client_secret=provider.secret,
                private_key=keys.private_key, csrf_key=keys.csrf_key, start_native=start_native) as api:
            client = Client(api)
            destination = urlsplit(client.request(LOGIN, 302))
            assert attributes(client.fields, True) == {FLOW: True}
            assert destination.scheme == "https" and destination.netloc == "accounts.google.com"
            assert destination.path == "/o/oauth2/v2/auth"
            params = dict(parse_qsl(destination.query))
            assert "client_secret" not in params and params["redirect_uri"] == provider.origin + CALLBACK
            assert "openid" in params["scope"].split() and params["prompt"] == "select_account"
            callback = urlsplit(provider.authorize(params, "writer"))
            assert client.request(CALLBACK + "?" + callback.query, 302) == "/"
            flags = attributes(client.fields, True)
            assert flags[ACCESS] and flags[REFRESH] and not flags[FLOW]
            assert client.request("/api/auth/me")["id"] == "fixture-writer-id"
            assert client.request("/api/auth/logout", 200, {})["success"]
            assert not attributes(client.fields, True)[ACCESS]
            assert calls == [("oauth2.googleapis.com", "POST", "/token"),
                             ("www.googleapis.com", "GET", "/oauth2/v3/certs")]
    print("Google configuration, authorization URL, token and JWKS destinations, Secure issue and deletion "
          "OK (outbound HTTPS replaced with local issuer)")
