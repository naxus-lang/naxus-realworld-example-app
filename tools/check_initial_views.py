"""Render the registered templates with typed values. Optionally inspect them without JS."""
import argparse
from html import unescape
from pathlib import Path
import re
from runpy import run_path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from check_workspace import PROFILES, ROOT, build, cli, copy_workspace, success

# The public GET policy and HTTP responses are exercised in check_public_get.py.
# Keep this test independent of whether a deployed listener enables rendering.
PUBLIC = {
    "/": (0, "Title&lt;&amp;", "example"),
    "/article/:slug": (1, "Article&lt;&amp;", "Response&lt;&amp;"),
    "/profile/:username": (5, "Profile&lt;&amp;", "Title&lt;&amp;"),
    "/error/401": (9, "401", "ログインが必要です"),
    "/error/403": (10, "403", "操作する権限がありません"),
    "/error/404": (11, "404", "ページが見つかりません"),
    "/privacy-policy": (12, "プライバシーポリシー", "ログインと保存内容"),
}
CLIENT = {"/editor", "/editor/:slug", "/manage", "/settings", "/login", "/register"}


def generate(root):
    copy_workspace(root, fixture=False)
    client = root / "apps/client"
    table = client / "app-routes.nx"
    routes = table.read_text()
    registered = re.findall(r'path: "([^"]+)"', routes)
    assert set(registered) == PUBLIC.keys() | CLIENT and len(registered) == 13, registered
    for path in PUBLIC:
        # Opt in only within the disposable copy. Keep the six private screens
        # in Client mode and exercise the compiler's normal route checks.
        prefix = f'path: "{path}", component: '
        assert routes.count(prefix) == 1, path
        routes = routes.replace(prefix, f'path: "{path}", render: RenderMode.Server, component: ')
    table.write_text('import { RenderMode } from "@naxus/router/render-mode";\n' + routes)
    result = cli(root, "client", "check", "--ssr-source")
    success(result)
    versions = {}
    for profile in PROFILES:
        build(root, "client", profile)
        script = (root / ".naxus/out/client" / profile / "main.mjs").read_text()
        line, = [s for s in script.splitlines() if s.startswith("const nxServerRoutes=")]
        stamps = {int(k): v for k, v in re.findall(r'\[(\d+),"([0-9a-f]{64})"\]', line)}
        assert set(stamps) == {n for n, *_ in PUBLIC.values()}, stamps
        if versions:
            assert versions == stamps
        versions = stamps
    (client / "server-views.nx").write_text(result.stdout)
    shutil.copyfile(ROOT / "tools/fixtures/initial-values.nx", client / "main.nx")
    return versions


def visible(chrome, folder, pages):
    # Load the actual style rules without executing the application or making
    # requests. Read visible text through Chrome's accessibility tree.
    bootstrap = ROOT.parent / "naxus/compiler/scripts/bootstrap"
    sys.path.insert(0, str(bootstrap))
    try:
        dev = run_path(str(bootstrap / "test-dev.py"))
    finally:
        sys.path.pop(0)
    template = (ROOT / "apps/client/index.html").read_text()
    style, = re.findall(r"<style>.*?</style>", template, re.S)
    with dev["tab"](chrome, folder, "about:blank", commands=True) as (_, call):
        frame = call("Page.getFrameTree")["result"]["frameTree"]["frame"]["id"]
        assert "error" not in call("Emulation.setScriptExecutionDisabled", value=True)
        assert "error" not in call("Accessibility.enable")

        def read(html):
            body = f'<!doctype html>{style}<app-root id="app">{html}</app-root>'
            assert "error" not in call("Page.setDocumentContent", frameId=frame, html=body)
            nodes = call("Accessibility.getFullAXTree")["result"]["nodes"]
            return " ".join(n["name"]["value"] for n in nodes if n["role"]["value"] == "StaticText")

        for html, (route, *expected) in zip(pages, PUBLIC.values(), strict=True):
            text = read(html)
            assert all(unescape(part) in text for part in expected), (route, text)
            if route == 1:
                # Only one copy of the article body should be visible once
                # formatted content occupies the sibling element.
                text = read(html.replace('<div class="body markdown">',
                                         '<div class="body markdown"><strong>Formatted</strong>'))
                assert "Formatted" in text and "Article<&" not in text, text


def check(root, chrome):
    versions = generate(root)
    previous = None
    for profile in PROFILES:
        build(root, "client", profile)
        binary = root / ".naxus/out/client" / profile / "client"
        pages = subprocess.check_output([binary], cwd=binary.parent, env={"PATH": ""},
                                        text=True, timeout=15).splitlines()
        if previous is not None:
            assert pages == previous
        previous = pages
        for html, (route, *expected) in zip(pages, PUBLIC.values(), strict=True):
            assert f'data-nx-route="{route}"' in html
            assert f'data-nx-version="{versions[route]}"' in html
            assert all(part in html for part in expected), (route, expected)
            print(profile, route, versions[route], len(html.encode()))
            if route == 1:
                assert '<span class="markdown-source"' in html
                assert not re.search(r'<span[^>]*markdown-source[^>]*hidden', html)
                assert 'Profile&lt;' not in html
            if route == 5:
                assert 'Response&lt;' not in html
        if chrome:
            visible(chrome, root / ("chrome-" + profile), pages)
            print(profile, "7 visible documents with JavaScript disabled passed")
        print(profile, "7 typed Native pages, client-only routes and versions passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", type=Path)
    with TemporaryDirectory() as directory:
        check(Path(directory).resolve(), parser.parse_args().chrome)
