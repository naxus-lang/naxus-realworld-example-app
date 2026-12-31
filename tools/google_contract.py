"""Check production authorization destinations without contacting a real provider."""
import time
from urllib.parse import parse_qsl, urlsplit

from auth_support import Client, issuer, LOGIN, CALLBACK, call, authenticated
from check_workspace import ROOT
from session_fixture import ACCESS, REFRESH, FLOW, PENDING
from tags_server import native


def google_contract(root, profile, env, attributes):
    folder = root / "apps/server/auth"
    endpoint = folder / "google-endpoints.nx"
    flows = folder / "login-flows.nx"
    original = flows.read_text()
    with issuer() as keys:
        settings = keys.install(root, env)
        # Only request the redirect. Never follow it or send a callback
        # while the production endpoints are installed.
        endpoint.write_bytes((ROOT / "apps/server/auth/google-endpoints.nx").read_bytes())
        assert 'return "oauth2.googleapis.com";' in endpoint.read_text()
        assert 'return "www.googleapis.com";' in endpoint.read_text()
        assert 'return "/oauth2/v3/certs";' in endpoint.read_text()
        for origin in ("http://client.example.invalid", keys.provider.origin + "/wrong"):
            with native(root, profile, dict(settings, REALWORLD_ORIGIN=origin)) as api:
                status, headers, _ = call(api, "GET", LOGIN)
                assert status == 503 and "Location" not in dict(headers) and not attributes(headers)
        with native(root, profile, settings) as api:
            client = Client(api)
            destination = urlsplit(client.request(LOGIN, 302))
            assert attributes(client.fields) == {FLOW: True}
            assert destination.scheme == "https" and destination.netloc == "accounts.google.com"
            assert destination.path == "/o/oauth2/v2/auth"
            params = dict(parse_qsl(destination.query))
            assert "client_secret" not in params and params["redirect_uri"] == keys.provider.origin + CALLBACK
            assert "openid" in params["scope"].split() and params["prompt"] == "select_account"
        with authenticated(root, profile, env, keys) as api:
            client = Client(api).login()
            flags = attributes(client.fields)
            assert flags[ACCESS] and flags[REFRESH] and not flags[FLOW]
            assert client.request("/api/auth/me")["id"] == "fixture-writer-id"
            assert client.request("/api/auth/logout", 200, {})["success"]
            assert not attributes(client.fields)[ACCESS]
            assert keys.provider.requests == [("POST", "/token"), ("GET", "/jwks")]
        try:
            assert original.count("now + 300000") == original.count("now + 3600000") == 1
            flows.write_text(original.replace("now + 300000", "now + 50").replace("now + 3600000", "now + 50"))
            with authenticated(root, profile, env, keys) as api:
                client = Client(api)
                path = client.start("writer")
                time.sleep(.12)
                assert client.request(path, 302) == "/login?error=invalid_token"
                assert keys.provider.exchanges == 1
            flows.write_text(original.replace("now + 3600000", "now + 50"))
            with authenticated(root, profile, env, keys) as api:
                client = Client(api).login("collision", "/register")
                assert attributes(client.fields)[PENDING]
                time.sleep(.12)
                assert client.request("/api/auth/pending-registration") is None
                client.request("/api/auth/register", 401, {"username": "expired"})
            limit = "pendingLimit(): int { return 2048; }"
            assert original.count(limit) == 1
            flows.write_text(original.replace(limit, limit.replace("2048", "2")))
            with authenticated(root, profile, env, keys) as api:
                a, b = (Client(api).login("collision", "/register") for _ in range(2))
                c = Client(api)
                c.request(c.start("collision"), 503)
                # HTTP drops every staged field on a 5xx, including the flow deletion.
                assert not attributes(c.fields)
                assert a.request("/api/auth/pending-registration") == b.request("/api/auth/pending-registration")
                assert a.request("/api/auth/logout", 200, {})["success"]
                assert c.login("collision", "/register").request("/api/auth/pending-registration")
                assert b.request("/api/auth/pending-registration") == {"email": "writer@example.invalid"}
        finally:
            flows.write_text(original)
    print("Google start only, rejected origins, isolated TLS exchange and signing, state and registration deadlines OK")
