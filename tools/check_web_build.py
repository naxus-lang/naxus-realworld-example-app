"""Observe the four real packages. Only the SDK builds or assembles artifacts."""
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import boundaries
from check_workspace import PROFILES, cli, copy_workspace, success


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def state(folder):
    return {p.relative_to(folder): (digest(p), p.stat().st_mtime_ns)
            for p in folder.rglob("*") if p.is_file()}


def products(root, mode):
    out = root / ".naxus/out/client" / mode
    web = out / ".naxus-web"
    cache = root / ".naxus/cache/client" / ("web-" + mode)
    assert (web / "web-v1").read_bytes() == cache.read_bytes()
    header, host, native, script, mapping, routes, table = cache.read_text().split("\n", 6)
    assert header == "web-v1 " + mode
    assert host == "index.html " + digest(root / "apps/client/index.html")
    assert native == "native " + digest(out / "client") == "native " + digest(web / "native")
    assert script == "main.mjs " + digest(out / "main.mjs") == "main.mjs " + digest(web / "public/main.mjs")
    if mode == "debug":
        assert mapping == "map " + digest(out / "main.mjs.map") == "map " + digest(web / "main.mjs.map")
    else:
        assert mapping == "map -" and not list(out.rglob("*.map"))
    assert routes == "routes " + sha256(table.encode()).hexdigest()
    assert table.startswith("app-root\n") and table.count("\npage ") == table.count("\nroute ") == 13
    assert " /article/:slug\n" in table and " /profile/:username\n" in table
    assert (web / "index.html").read_bytes().count(b'<script type="module" src="/main.mjs"></script>') == 1
    version, *entries = (web / ".version").read_text().splitlines()
    assert version == "web-set-v1 " + mode
    expected = {"/" + p.relative_to(web).as_posix(): "-" if p.is_dir() else digest(p)
                for p in web.rglob("*") if p.name != ".version"}
    assert len(entries) == len(expected)
    assert {name: checksum for checksum, name in (row.split(" ", 1) for row in entries)} == expected
    files = set(state(web / "public"))
    required = {Path("main.mjs"), Path("favicon.ico")}
    assert required <= files
    for name in files - required:
        # Only the SDK's content-addressed screen modules may accompany main.
        assert name == Path("screen-" + digest(web / "public" / name) + ".mjs"), name
        subprocess.run(["node", "--check", web / "public" / name], check=True, timeout=15)
    assert digest(web / "public/favicon.ico") == digest(root / "apps/client/public/favicon.ico")
    assert digest(web / "i18n/en.json") == digest(root / "apps/client/i18n/en.json")
    subprocess.run(["node", "--check", web / "public/main.mjs"], check=True, timeout=15)
    # Inspect typed input separately. No permission to issue an anonymous
    # request follows from the presence of a decoder in a screen.
    shapes = {}
    for row in (web / "dto").read_text().splitlines():
        name, body = row.split(" ", 1)
        fields = json.loads(body)
        shapes[tuple(field[0] for field in fields)] = (name, fields)
    for keys in (("tags",), ("version", "article"), ("comments",), ("profile",),
                 ("articles", "articlesCount")):
        assert keys in shapes, shapes.keys()
    assert shapes[("tags",)][1] == [["tags", "List:string", None]]
    articles = shapes[("articles", "articlesCount")][1]
    assert "slug" in [field[0] for field in articles[0][2]]
    assert articles[1][1] == "int", articles[1]
    return script, routes, digest(web / "dto"), digest(web / ".version")


def exercise(root, mode):
    copy_workspace(root, fixture=False)
    boundaries.check(root)
    base = root / ".naxus/out"
    api = base / "server" / mode
    web = base / "client" / mode
    flags = ["--release"] if mode == "release" else []

    def build(package):
        result = cli(root, package, "build", "--explain-cache", *flags)
        success(result)
        assert ".naxus/out/" + package + "/" + mode + "/" + package in result.stdout, result
        return result.stdout

    assert "main.mjs" not in build("server")
    assert not (base / "client").exists() and not (root / ".naxus/cache/client").exists()
    assert not list(api.rglob("*.mjs*")) and (api / "server").is_file()
    saved = state(api)
    assert "main.mjs" in build("client")
    first = products(root, mode)
    assert "IR cache hit" in build("client")
    assert products(root, mode) == first
    page = root / "apps/client/home.html"
    original = page.read_text()
    page.write_text(original.replace("記事一覧", "新着記事"))
    build("client")
    changed = products(root, mode)
    assert changed[0] != first[0] and changed[1:3] == first[1:3] and changed[3] != first[3]
    assert state(api) == saved
    page.write_text(original)
    build("client")
    assert products(root, mode) == first and state(api) == saved
    # A wire-field rename must be visible to both the producer and consumer.
    dto = root / "packages/contracts/src/validation-dto.nx"
    source = dto.read_text()
    dto.write_text(source.replace("errorCode", "otherCode"))
    last = state(web)
    for app in ("client", "server"):
        result = cli(root, app, "build", *flags)
        assert result.returncode > 0, result
        message = "unknown field" if app == "client" else "unsupported provider statement error"
        failure = re.search(r"(?m)^(.+\.nx)\n(\d+)\n(\d+)\n" + re.escape(message) + "$", result.stdout)
        assert failure, result
        file, row, column = failure.groups()
        assert Path(file).is_relative_to(root / "apps" / app), result
        line = Path(file).read_text().splitlines()[int(row) - 1]
        expected = "errorCode" if app == "client" else "error = new ValidationDto"
        assert line[int(column) - 1:].startswith(expected), result
    assert last == state(web) and state(api) == saved
    # A valid change to the same declaration invalidates both packages.
    dto.write_text(source.replace("  errorCode: string;\n  message: string;",
                                  "  message: string;\n  errorCode: string;"))
    assert "IR cache miss" in build("server")
    assert digest(api / "server") != saved[Path("server")][0]
    assert last == state(web)
    # Native IR for the host may be reused when only the browser consumes this type.
    assert "main.mjs" in build("client")
    schema = web / ".naxus-web/dto"
    assert digest(schema) != first[2]
    assert digest(web / ".naxus-web/public/main.mjs") != first[0].split()[1]
    assert any([f[0] for f in json.loads(row.split(" ", 1)[1])] == ["message", "errorCode", "errors"]
               for row in schema.read_text().splitlines())
    dto.write_text(source)
    build("server")
    build("client")
    assert first == products(root, mode)
    assert digest(api / "server") == saved[Path("server")][0]
    success(cli(root, "client", "clean"))
    assert not (web / ".naxus-web").exists()
    build("client")
    assert products(root, mode) == first
    print(mode, "separate Native programs, screen change, shared contract and clean rebuild passed", first, flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    for profile in PROFILES:
        with TemporaryDirectory() as temp:
            exercise(Path(temp).resolve(), profile)
