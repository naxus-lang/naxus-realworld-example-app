"""Run the app's Native read policy against its own isolated API, without a relay."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import shutil
import socket
import subprocess

import boundaries
from article_db import COMPILER, database
from check_delivery import ports, request, running
from check_workspace import PROFILES, ROOT, build, copy_workspace, success

PROBE = "/test/probe?"
FIELDS = {"Host": "browser.invalid", "Cookie": "session=fixture", "Authorization": "Bearer fixture"}
ALLOWED = {
    "/api/tags": "tags",
    "/api/articles": "articles",
    "/api/articles?tag=example&offset=0&limit=1": "articles",
    "/api/articles?author=local_peer": "articles",
    "/api/articles?favorited=local_peer": "articles",
    "/api/articles/first": "article",
    "/api/articles/first/comments": "comments",
    "/api/profiles/local_peer": "profile",
}
DENIED = ("/api/articles/feed", "/api/articles/%66eed", "/api/articles/feed?offset=0",
          "/api/articles/first/favorite", "/api/articles/first/comments/1", "/api/articles?viewer=me",
          "/api/articles?limit=2&limit=3", "/api/articles/first?token=fixture", "/api/articles/",
          "/api/profiles/a%2Fb", "/api/profiles/..", "/api/tags?user=me", "/api/sitemap",
          "/api/user", "/api/users/login", "/api/settings", "/settings/data", "//other.invalid/api/tags")


def anonymous(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("following", "favorited"):
                assert child is False, key
            assert key not in ("email", "token", "password"), key
            anonymous(child)
    if isinstance(value, list):
        for child in value:
            anonymous(child)


def check(root, profile, settings):
    workspace = root / "workspace"
    workspace.mkdir()
    copy_workspace(workspace, fixture=False)
    boundaries.check(workspace)
    browser = workspace / "apps/client/browser-test.nx"
    for name in ("PublicApi", "PublicPath", "PublicGet"):
        browser.write_text(f'import {{ {name} }} from "@naxus/public-get";\n')
        try:
            boundaries.check(workspace)
        except ValueError as error:
            assert f"non-public import {name} from @naxus/public-get" in str(error), error
        else:
            raise AssertionError("read policy exported to browser")
        finally:
            browser.unlink()
    build(workspace, "server", profile)
    server = workspace / ".naxus/out/server" / profile / "server"
    fixture = root / "renderer"
    shutil.copytree(COMPILER / "scripts/bootstrap/fixtures/public-get", fixture)
    # Reuse the listener and controller from the SDK test. All public paths
    # and endpoint selection come from the real client module.
    shutil.copyfile(ROOT / "apps/client/initial/public-reads.nx", fixture / "public-reads.nx")
    flags = ["--release"] if profile == "release" else []
    success(subprocess.run(["naxus", "build", *flags], cwd=fixture, timeout=60, text=True,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT))
    renderer = fixture / "out" / profile / "public-get"
    api, web = ports()
    with running(renderer, web, {}, "--api-port", str(api)):
        # There is no API yet. An unexpected connection is observable.
        with socket.create_server(("127.0.0.1", api)) as unused:
            for path in DENIED:
                status, _, _, body = request(web, PROBE + path, fields=FIELDS)
                assert (status, body) == (400, b"denied"), path
            unused.setblocking(False)
            try:
                conn, _ = unused.accept()
            except BlockingIOError:
                pass
            else:
                conn.close()
                raise AssertionError("unexpected read")
        env = {"PGSERVICEFILE": settings["PGSERVICEFILE"]}
        with running(server, api, env):
            for path, key in ALLOWED.items():
                status, _, _, direct = request(api, path)
                assert status == 200, (path, status)
                status, _, headers, body = request(web, PROBE + path, fields=FIELDS)
                assert status == 200 and body == direct, (path, status)
                assert not any(k.lower() in ("set-cookie", "location") for k, _ in headers)
                data = json.loads(body)
                assert key in data, path
                anonymous(data)
        assert request(web, PROBE + "/api/tags")[0] == 400
        assert request(web, "/test/health")[0] == 200
        with running(server, api, env):
            assert request(web, PROBE + "/api/tags", fields=FIELDS)[0] == 200
    print(profile, len(ALLOWED), "anonymous reads,", len(DENIED), "denied, restart passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    with database() as (_, settings):
        for profile in PROFILES:
            with TemporaryDirectory() as directory:
                check(Path(directory).resolve(), profile, settings)
