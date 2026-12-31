"""Exercise the Native API against a loopback HTTPS issuer only."""
import argparse
import concurrent.futures
import contextlib
import json
from http.cookies import SimpleCookie
from pathlib import Path
import runpy
import ssl
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import parse_qs, urlsplit

from article_db import COMPILER, database
from auth_support import Issuer, PrivateServer, Provider, call, keypair
from check_article_replay import workers
from check_workspace import copy_workspace
from tags_server import native


class TlsIssuer(Issuer):
    protocol_version = "HTTP/1.1"

    def send(self, body, mime="application/json"):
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


@contextlib.contextmanager
def issuer(certs):
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(certs / "chain.pem", certs / "server.key")
    with PrivateServer(("127.0.0.1", 0), TlsIssuer) as httpd:
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True)
        host = f"https://localhost:{httpd.server_port}"
        provider = Provider()
        provider.issuer = host
        provider.issuers = (host,)
        provider.origin = "https://app.example.invalid"
        httpd.provider = provider
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield httpd.server_port, provider
        finally:
            httpd.shutdown()
            thread.join()


def begin(port, provider):
    status, headers, body = call(port, "GET", "/api/auth/login/google")
    assert status == 302, status
    headers = dict(headers)
    url = urlsplit(headers["Location"])
    assert f"{url.scheme}://{url.netloc}" == provider.issuer
    assert url.path == "/authorize" and not url.fragment
    params = parse_qs(url.query, strict_parsing=True)
    assert all(len(value) == 1 for value in params.values())
    assert params["scope"] == ["openid email profile"]
    assert params["prompt"] == ["select_account"]
    cookie = SimpleCookie(headers["Set-Cookie"])["login-state"]
    assert cookie["secure"] and cookie["httponly"]
    assert cookie["samesite"].lower() == "lax"
    assert cookie["max-age"] == "300"
    return {k: v[0] for k, v in params.items()}, {"Cookie": f"{cookie.key}={cookie.value}"}


def callback(port, path, cookie, expected):
    status, headers, body = call(port, "GET", path, cookie)
    assert status == 302, status
    headers = dict(headers)
    assert headers["Location"] == expected, (headers["Location"], expected)
    assert SimpleCookie(headers["Set-Cookie"])["login-state"]["max-age"] == "0"
    assert b"id_token" not in body and b"code=" not in body


def exercise(port, provider):
    def authorize(person="writer", fault=""):
        params, browser = begin(port, provider)
        provider.fault = fault
        url = urlsplit(provider.authorize(params, person))
        return f"{url.path}?{url.query}", browser

    failure = "/login?error=invalid_token"
    path, browser = authorize()
    callback(port, path, {}, failure)
    callback(port, path, begin(port, provider)[1], failure)
    callback(port, path, browser, "/")
    callback(port, path, browser, failure)
    for user in ("new", "collision"):
        callback(port, *authorize(user), "/register")
    path, browser = authorize("deny")
    callback(port, path, browser, "/login?error=access_denied")
    callback(port, path, browser, failure)
    path, browser = authorize()
    callback(port, path + "&iss=unexpected", browser, failure)
    path, browser = authorize()
    callback(port, path + "&error=cancelled", browser, failure)
    params, browser = begin(port, provider)
    callback(port, "/api/auth/callback?state=" + params["state"], browser, "/login?error=no_code")
    callback(port, *authorize(fault="missing"), "/login?error=no_id_token")
    for fault in ("exp", "iss", "iat", "nonce", "aud", "azp", "sub", "email", "email_verified", "signature",
                  "kid", "ambiguous", "algorithm", "usage", "duplicate"):
        callback(port, *authorize(fault=fault), failure)
    provider.key = keypair()
    callback(port, *authorize(), "/")
    path, browser = authorize()
    callback(port, path + "&state=duplicate", browser, failure)
    path, browser = authorize()
    callback(port, path + "&code=duplicate", browser, failure)
    path, browser = authorize()
    before = provider.exchanges
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        barrier = threading.Barrier(4)

        def concurrent_callback(_):
            barrier.wait(timeout=10)
            status, headers, _ = call(port, "GET", path, browser)
            assert status == 302, status
            return dict(headers)["Location"]

        results = list(pool.map(concurrent_callback, range(4)))
        assert sorted(results) == ["/", failure, failure, failure], results
    assert provider.exchanges == before + 1
    return authorize()


def limits(app, profile, env, provider):
    with native(app, profile, env) as port:
        first, browser = begin(port, provider)
        states = {first["state"]}
        for _ in range(2047):
            states.add(begin(port, provider)[0]["state"])
        assert len(states) == 2048
        status, headers, _ = call(port, "GET", "/api/auth/login/google")
        assert status == 503 and "Location" not in dict(headers)
        path = urlsplit(provider.authorize(first, "deny"))
        callback(port, path.path + "?" + path.query, browser, "/login?error=access_denied")
        assert begin(port, provider)[0]["state"] not in states

    # Only shorten the 300-second interval in this disposable copy. The
    # monotonic clock, permit, comparisons and consumption stay unchanged.
    flows = app / "apps/server/auth/login-flows.nx"
    source = flows.read_text()
    assert source.count("now + 300000") == 1
    flows.write_text(source.replace("now + 300000", "now + 25"))
    with native(app, profile, env) as port:
        params, browser = begin(port, provider)
        before = provider.exchanges
        path = urlsplit(provider.authorize(params, "writer"))
        time.sleep(.08)
        callback(port, path.path + "?" + path.query, browser, "/login?error=invalid_token")
        assert provider.exchanges == before


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("debug", "release"), default="debug")
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    compiler = COMPILER
    with TemporaryDirectory() as temp:
        root = Path(temp)
        certs = root / "certs"
        certs.mkdir()
        runpy.run_path(str(compiler / "scripts/bootstrap/http-tls.py"))["certificates"](certs)
        with issuer(certs) as (tls_port, provider), database() as (_, env):
            env.update(
                REALWORLD_GOOGLE_CLIENT_ID=provider.client_id,
                REALWORLD_GOOGLE_CLIENT_SECRET=provider.secret,
                REALWORLD_ORIGIN=provider.origin,
                SSL_CERT_FILE=str(certs / "root.pem"),
                SSL_CERT_DIR=str(certs),
            )
            for count in ((4,) if args.quick else (1, 4)):
                app = root / f"app{count}"
                app.mkdir()
                copy_workspace(app, fixture=False)
                workers(app, compiler, count)
                fixture = Path(__file__).parent / "fixtures/google-endpoints.nx"
                (app / "apps/server/auth/google-endpoints.nx").write_text(
                    fixture.read_text().replace("PORT", str(tls_port)))
                with native(app, args.profile, env) as port:
                    path, browser = exercise(port, provider)
                with native(app, args.profile, env) as port:
                    callback(port, path, browser, "/login?error=invalid_token")
                if count == 4 and not args.quick:
                    limits(app, args.profile, env, provider)
                print(f"native OIDC passed for {count} workers ({args.profile})")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("requires assertions")
    main()
