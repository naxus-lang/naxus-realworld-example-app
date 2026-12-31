"""Check the normal client build and Native delivery with its own public API."""
from concurrent.futures import ThreadPoolExecutor
from html import unescape
import json
from pathlib import Path
import re
import socket
import sys
from runpy import run_path
from tempfile import TemporaryDirectory

from article_db import COMPILER, database
from check_delivery import ports, request, running
from check_public_get import FIELDS, anonymous
from check_workspace import PROFILES, build, copy_workspace
from check_tags import set_tags
import boundaries

PUBLIC = ("/", "/?tag=example", "/article/first?from=home", "/profile/local_peer",
          "/error", "/error/401", "/error/403", "/error/404", "/error/other", "/privacy-policy", "/unknown")
PRIVATE = ("/editor", "/editor/first", "/settings", "/register", "/login", "/manage")

ROUTES = (0, 0, 1, 5, 11, 9, 10, 11, 11, 12, 11)
READS = {
    0: ("/api/articles", "/api/tags"),
    1: ("/api/articles/first", "/api/articles/first/comments"),
    5: ("/api/profiles/local_peer", "/api/articles?author=local_peer"),
}


def check(root, db, settings):
    copy_workspace(root, fixture=False)
    boundaries.check(root)
    versions = {}
    startup = COMPILER / "scripts/bootstrap"
    sys.path.insert(0, str(startup))
    try:
        dev = run_path(str(startup / "test-dev.py"))
    finally:
        sys.path.pop(0)
    for profile in PROFILES:
        build(root, "server", profile)
        build(root, "client", profile)
        out = root / ".naxus/out"
        server = out / "server" / profile / "server"
        renderer = out / "client" / profile / ".naxus-web/native"
        api, web = ports()
        env = {"PGSERVICEFILE": settings["PGSERVICEFILE"]}

        bundle = renderer.parent
        shell = (bundle / "index.html").read_bytes()
        with running(renderer, web, {}, "--api-port", str(api)):
            # A loopback probe records only what the real native process sends.
            # Closing without a response exercises an interrupted upstream GET.
            with socket.create_server(("127.0.0.1", api)) as probe, ThreadPoolExecutor(max_workers=1) as worker:
                probe.settimeout(5)
                for path, public in ((PUBLIC[0], READS[0][0]), (PUBLIC[2], READS[1][0]), (PUBLIC[3], READS[5][0])):
                    pending = worker.submit(request, web, "/en" + path, fields=FIELDS)
                    conn, _ = probe.accept()
                    with conn:
                        conn.settimeout(4)
                        packet = b""
                        while b"\r\n\r\n" not in packet:
                            chunk = conn.recv(4096)
                            assert chunk and len(packet) < 16384
                            packet += chunk
                        line, raw = packet.split(b"\r\n", 1)
                        assert line == b"GET " + public.encode() + b" HTTP/1.1", line
                        assert b"fixture" not in raw and b"browser.invalid" not in raw
                        assert b"authorization:" not in raw.lower() and b"cookie:" not in raw.lower()
                    assert pending.result(timeout=8)[0] == 503
            assert request(web, "/")[0] == 503
            assert request(web, "/main.mjs")[0] == 200
            assert request(web, "/ja/login")[3] == shell
            set_tags(db.sql, ["one", "二", "<test>&"])
            with running(server, api, env):
                expected = {}
                for key in ("/api/articles?tag=example", *(key for items in READS.values() for key in items)):
                    status, _, _, data = request(api, key)
                    assert status == 200, (key, data[:100])
                    expected[key] = json.loads(data)
                    anonymous(expected[key])

                def page(case):
                    lang, url, route, fields = case
                    status, _, headers, body = request(web, "/" + lang + url, fields=fields)
                    assert status == 200, (profile, lang, url, status, body[:96])
                    if route is None:
                        assert body == shell, (lang, url)
                        return
                    text = body.decode()
                    assert ("Cache-Control", "no-store") in headers
                    assert f'<html lang="{lang}">' in text
                    assert not any(key.lower() in ("location", "set-cookie") for key, _ in headers)
                    assert f'data-nx-route="{route}"' in text, url
                    stamp, = re.findall(r'data-nx-version="([a-f0-9]{64})"', text)
                    assert versions.setdefault(route, stamp) == stamp
                    assert "fixture" not in text and "browser.invalid" not in text
                    markup = text.split('data-nx-initial="">', 1)[1].split('</app-root>', 1)[0]
                    visible = markup.split('<template data-nx-read=', 1)[0]
                    assert ("Articles" if lang == "en" else "記事一覧") in visible, (lang, url)
                    if route == 0:
                        assert "&lt;test&gt;&amp;" in visible and "<test>" not in text
                        assert ("First" in visible) == ("?" not in url), url
                    if route == 1:
                        assert "本文" in visible and "First" in visible
                    if route == 5:
                        assert "local_peer" in visible and "First" in visible
                    pairs = re.findall(r'<template data-nx-read="([^"]+)">([^<]*)</template>', markup)
                    paths = READS.get(route, ())
                    if route == 0 and "?" in url:
                        paths = ("/api/articles?tag=example", "/api/tags")
                    assert tuple(unescape(k) for k, _ in pairs) == paths, (url, pairs)
                    for key, raw in pairs:
                        assert json.loads(unescape(raw)) == expected[unescape(key)]

                cases = [(lang, url, route, fields)
                         for url, route in zip(PUBLIC + PRIVATE, ROUTES + (None,) * len(PRIVATE))
                         for lang, fields in (("en", FIELDS), ("ja", {}))]
                # Leave one response unread while other routes are rendered.
                with socket.create_connection(("127.0.0.1", web)) as abandoned:
                    abandoned.sendall(b"GET /en/article/first HTTP/1.1\r\nHost: localhost\r\n\r\n")
                with ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(page, cases + list(reversed(cases[:8]))))
                if len(sys.argv) > 1:
                    with TemporaryDirectory() as folder, dev["tab"](Path(sys.argv[1]), Path(folder), "about:blank", commands=True) as (_, call):
                        parent = call("Page.getFrameTree")["result"]["frameTree"]["frame"]["id"]
                        assert "error" not in call("Emulation.setScriptExecutionDisabled", value=True)
                        assert "error" not in call("Accessibility.enable")
                        for lang, url, route, _ in cases:
                            if route is None:
                                continue
                            html = request(web, "/" + lang + url)[3].decode()
                            assert "error" not in call("Page.setDocumentContent", frameId=parent, html=html)
                            tree = call("Accessibility.getFullAXTree")["result"]["nodes"]
                            visible = " ".join(node["name"]["value"] for node in tree if node["role"]["value"] == "StaticText")
                            assert ("Articles" if lang == "en" else "記事一覧") in visible, (lang, url, visible[:180])
                            if route == 1:
                                assert "本文" in visible and "First" in visible
                            if route == 5:
                                assert "local_peer" in visible and "First" in visible
                            if route in (9, 10, 11):
                                assert str({9:401, 10:403, 11:404}[route]) in visible, (url, visible)
                    print(profile, "22 pages with JavaScript disabled")
                assert request(web, "/api/not-a-page")[0] == 404
            assert request(web, "/ja")[0] == 503
            assert request(web, "/en/error/404")[0] == 200
            assert request(web, "/main.mjs")[0] == 200
            set_tags(db.sql, ["back"])
            with running(server, api, env):
                status, _, _, body = request(web, "/en")
                assert status == 200 and b"back" in body and b"&lt;test&gt;" not in body
        print(profile, "22 public pages, 12 client routes, parallel reads and API recovery passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    with database() as (db, settings), TemporaryDirectory() as folder:
        check(Path(folder).resolve(), db, settings)
