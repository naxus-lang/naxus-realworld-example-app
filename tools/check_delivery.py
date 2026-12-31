"""Exercise the unmodified four-member application with two independent Native listeners."""
from base64 import b64encode
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from runpy import run_path
import argparse
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from article_db import COMPILER, database
from check_web_build import products, state
from check_workspace import PROFILES, ROOT, cli, copy_workspace, success
import boundaries

LOOPBACK = "127.0.0.1"


def request(port, url, method="GET", body=None, fields=None):
    con = HTTPConnection(LOOPBACK, port, timeout=8)
    try:
        con.request(method, url, body=body, headers=fields or {})
        r = con.getresponse()
        return r.status, r.reason, r.getheaders(), r.read()
    finally:
        con.close()


@contextmanager
def running(binary, port, env, *args):
    # No CLI, interpreter, working tree or search path needed by either process.
    proc = subprocess.Popen([binary, "--port", str(port), *args], cwd=binary.parent,
                            env={**env, "PATH": ""})
    try:
        for _ in range(200):
            if proc.poll() is not None:
                raise RuntimeError((binary.name, proc.returncode))
            try:
                socket.create_connection((LOOPBACK, port), timeout=1).close()
                break
            except ConnectionRefusedError:
                time.sleep(.025)
        else:
            raise TimeoutError(binary.name)
        yield
        assert proc.poll() is None
        assert subprocess.run(["pgrep", "-P", str(proc.pid)]).returncode == 1
    finally:
        if proc.poll() is None:
            proc.terminate()
            assert proc.wait(timeout=10) == 0
    with socket.socket() as probe:
        assert probe.connect_ex((LOOPBACK, port)) != 0


def screens(port, bundle):
    html = (bundle / "index.html").read_bytes()
    inline = [text for text in re.findall(rb"<script[^>]*>(.*?)</script>", html, re.S) if text]
    assert len(inline) == 2
    expected = ["'sha256-" + b64encode(sha256(text).digest()).decode() + "'" for text in inline]
    # This phase deliberately has no API. The private host is static, the
    # policy is fully local, and pages depending on public reads fail closed.
    for path in ("/editor", "/editor/first", "/manage", "/settings", "/login", "/register",
                 "/error/401", "/error/403", "/error/404", "/privacy-policy", "/unknown"):
        code, _, fields, body = request(port, path)
        assert code == 200, (path, code, body[:40])
        if path in ("/editor", "/editor/first", "/manage", "/settings", "/login", "/register"):
            assert body == html
        else:
            assert b'data-nx-route="' in body and ("Cache-Control", "no-store") in fields
        assert ("Content-Type", "text/html; charset=utf-8") in fields
        policy = dict(fields)["Content-Security-Policy"].split("; ")
        assert "script-src 'self' " + " ".join(expected) in policy, policy
        assert request(port, path, "HEAD")[2:] == (fields, b"")
    for path in ("/", "/article/first", "/profile/local_peer"):
        assert request(port, path)[0] == 503
    for file in (bundle / "public").iterdir():
        code, _, headers, body = request(port, "/" + file.name + "?v=1")
        assert code == 200 and body == file.read_bytes()
        mime = "image/x-icon" if file.suffix == ".ico" else "text/javascript; charset=utf-8"
        assert ("Content-Type", mime) in headers
    for path in ("/apiary", "/api2/tags", "/article/invalid.css", "/article/a//",
                 "/article/absent.js", "/article/%2e%2E", "/article/%2E", "/article/%", "/article/%ED%A0%80",
                 "/article/%2f", "/absent.png", "/main.mjs.map", "/.version", "/native", "/dto",
                 "/i18n/en.json", "/web-v1", "/.naxus-web/public/main.mjs", "/out/client", "/index.html"):
        result = request(port, path)
        assert result[0] == 404 and not result[3], (path, result[:3])
    for method in ("POST", "PUT", "DELETE"):
        for url in ("/", "/article/first", "/main.mjs"):
            assert request(port, url, method)[0] == 404


def compare(api, web):
    def same(url, method="GET", data=None, fields=None):
        direct = request(api, url, method, data, fields)
        via = request(web, url, method, data, fields)
        assert direct == via, (url, method, direct, via)
        return direct

    for url in ("/api", "/api?x=1", "/api/", "/api/no-such-page", "/api/static.png"):
        assert same(url)[0] == 404
    assert same("/api/tags")[0] == 200
    page = same("/api/articles?limit=1&offset=0")
    assert page[0] == 200 and b'"first"' in page[3], page
    assert b'"first"' not in same("/api/articles?limit=1&offset=1")[3]
    for url in ("/api/articles?limit=-1", "/api/articles?limit=2&limit=b",
                "/api/articles?tag=%E6%97%A5%26+%3F", "/api/articles?tag=%",
                "/api/articles/first", "/api/articles/not-here"):
        same(url)
    for method in ("POST", "HEAD", "OPTIONS"):
        same("/api/tags", method)
    for data, mime in ((b"{", "application/json"), (b"{}", "text/plain"), (b"", "application/json")):
        assert 400 <= same("/api/articles", "POST", data, {"Content-Type": mime})[0] < 500


def disconnected(api, web, deadline):
    # A TCP endpoint observes outbound bytes and simulates failures.
    # It has no credentials or route to any other process.
    with socket.create_server((LOOPBACK, api)) as stalled:
        stalled.settimeout(3)
        faults = ["stop", "disconnect", "short", "malformed"]
        if deadline:
            faults.append("timeout")
        for fault in faults:
            with socket.create_connection((LOOPBACK, web), timeout=9) as browser:
                browser.sendall(b"POST /api?q=%26&v=1&v=2 HTTP/1.1\r\nHost: example.invalid\r\n"
                                b"Connection: close\r\nContent-Type: application/json\r\n"
                                b"Accept: application/json\r\nX-Unrelated: absent\r\nContent-Length: 2\r\n\r\n{}")
                with stalled.accept()[0] as peer:
                    peer.settimeout(2)
                    raw = b""
                    while not raw.endswith(b"\r\n\r\n{}"):
                        block = peer.recv(4096)
                        assert block and len(raw) < 8192
                        raw += block
                    assert raw.startswith(b"POST /api?q=%26&v=1&v=2 HTTP/1.1\r\n")
                    assert f"Host: 127.0.0.1:{api}\r\n".encode() in raw
                    assert b"content-type: application/json\r\n" in raw.lower()
                    assert b"accept: application/json\r\n" in raw.lower()
                    assert b"absent" not in raw and b"example.invalid" not in raw
                    assert request(web, "/privacy-policy")[0] == 200
                    if fault == "stop":
                        peer.close()
                        assert browser.recv(256).startswith(b"HTTP/1.1 502 ")
                    elif fault in ("short", "malformed"):
                        # Nothing from an incomplete or rejected response can
                        # appear on the error including previously staged fields.
                        prefix = b"HTTP/1.1 200 OK\r\nSet-Cookie: demo=1\r\nContent-Length: 2\r\n"
                        tail = b"\r\nx" if fault == "short" else b"Set-Cookie: bad\x01\r\n\r\nxx"
                        peer.sendall(prefix + tail)
                        peer.shutdown(socket.SHUT_WR)
                        with browser.makefile("rb") as stream:
                            reply = stream.read()
                        assert reply.startswith(b"HTTP/1.1 502 ") and b"Set-Cookie" not in reply, reply
                        assert reply.endswith(b"\r\n\r\n")
                    elif fault == "disconnect":
                        browser.close()
                        assert peer.recv(1) == b""
                    else:
                        assert browser.recv(256).startswith(b"HTTP/1.1 504 ")
                        assert peer.recv(1) == b""


def ports():
    with socket.socket() as a, socket.socket() as b:
        a.bind((LOOPBACK, 0))
        b.bind((LOOPBACK, 0))
        return a.getsockname()[1], b.getsockname()[1]


def browser(chrome, mode, env):
    # Use an already assembled set with a private, disposable browser profile.
    bootstrap = COMPILER / "scripts/bootstrap"
    sys.path.insert(0, str(bootstrap))
    try:
        dev = run_path(str(bootstrap / "test-dev.py"))
    finally:
        sys.path.pop(0)
    api, web = ports()
    out = ROOT / ".naxus/out"
    products(ROOT, mode)
    server = out / "server" / mode / "server"
    native = out / "client" / mode / ".naxus-web/native"
    page = f"http://{LOOPBACK}:{web}/privacy-policy"
    entries = []
    with running(server, api, env), running(native, web, {}, "--api-port", str(api)), TemporaryDirectory() as temp:
        with dev["tab"](chrome, Path(temp) / "profile", page, commands=True, on_event=entries.append) as (evaluate, call):
            call("Log.enable")
            dev["until"](lambda: evaluate("!!document.querySelector('main .policy h1')"))
            assert evaluate("document.querySelector('main .policy h1').textContent") == "プライバシーポリシー"
            evaluate("document.querySelector('footer a[href=\"/\"]').click()")
            dev["until"](lambda: evaluate("location.pathname === '/' && document.body.innerText.includes('First')"))
            assert evaluate("sessionStorage.loads") == "1"
            resources = evaluate("""performance.getEntriesByType('resource')
                .map(r => new URL(r.name)).filter(url => url.origin === location.origin).map(url => url.pathname)""")
            assert "/main.mjs" in resources and "/api/articles" in resources, resources
            assert any(path.startswith("/screen-") and path.endswith(".mjs") for path in resources), resources
            failures = [event["params"]["entry"]["text"] for event in entries
                        if event["method"] == "Log.entryAdded" and event["params"]["entry"]["source"] == "security"]
            assert not failures, failures
    print(mode, "Chrome direct entry, lazy route, CSP, same-origin articles passed")


def exercise(root, mode, env, fresh):
    out = root / ".naxus/out"
    bundle = out / "client" / mode / ".naxus-web"
    server = out / "server" / mode / "server"
    before = state(out)
    api, web = ports()

    def client():
        return running(bundle / "native", web, {}, "--api-port", str(api))

    for invalid in (["--port", "0"], ["--port", "65536"], ["--port", "123x"], ["--unknown"]):
        assert subprocess.run([server, *invalid], env={"PATH": ""}, timeout=3).returncode == 1
    with client():
        screens(web, bundle)
        with running(server, api, env):
            compare(api, web)
        for url in ("/api", "/api/", "/api?x=1", "/api/tags"):
            assert request(web, url)[0] == 502
        assert request(web, "/apiary")[0] == 404
        disconnected(api, web, fresh)
        with running(server, api, env):
            compare(api, web)
    with running(server, api, env):
        assert request(api, "/api/tags")[0] == 200
        with client():
            compare(api, web)
        assert request(api, "/api/tags")[0] == 200
    assert state(out) == before


def check(root, mode, env):
    copy_workspace(root, fixture=False)
    boundaries.check(root)
    flags = ["--release"] if mode == "release" else []
    for fresh in (True, False):
        for name in ("server", "client"):
            result = cli(root, name, "build", "--explain-cache", *flags)
            success(result)
            if not fresh:
                assert "IR cache hit" in result.stdout, result
        current = products(root, mode)
        if fresh:
            original = current
        else:
            assert original == current
        exercise(root, mode, env, fresh)
        print(mode, "fresh" if fresh else "incremental", current[1], current[3], "delivery passed", flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path, help="use already built artifacts in this workspace")
    parser.add_argument("mode", nargs="?", choices=PROFILES)
    args = parser.parse_args()
    with database() as (_, settings):
        for profile in [args.mode] if args.mode else PROFILES:
            env = {"PGSERVICEFILE": settings["PGSERVICEFILE"]}
            if args.chrome:
                browser(args.chrome.resolve(), profile, env)
            else:
                with TemporaryDirectory() as temp:
                    check(Path(temp).resolve(), profile, env)
