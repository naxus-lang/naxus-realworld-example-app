"""Prepare a pinned, disposable workspace. Use only installed dependencies."""
from pathlib import Path
import hashlib
import os
import subprocess as sp
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[1]
sys.path.insert(0, str(APP / "tools"))
from article_db import COMPILER
from check_article_replay import workers
from check_workspace import build, copy_workspace
from route_pages import RoutePages

PIN = "2a8ad3312b7cbcbdbfe6b12dc9aa68273d98a95d"
INPUTS = ["apps/client", "apps/server", "packages", "package.json", "pnpm-workspace.yaml", "pnpm-lock.yaml"]


def checksum(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def verify(source, dest):
    rows = sp.check_output(["git", "-C", source, "ls-tree", "-r", PIN, *INPUTS], text=True)
    for line in rows.splitlines():
        info, rel = line.split("\t", 1)
        data = (dest / rel).read_bytes()
        assert hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == info.split()[-1], rel
    assert len(rows.splitlines()) == 683


def extract(source, dest):
    dest.mkdir()
    sp.run(["tar", "-xf", "-", "-C", dest], check=True, input=sp.check_output(
        ["git", "-C", source, "archive", PIN, *INPUTS]))
    verify(source, dest)
    for sub in ("", "apps/client", "apps/server", "packages/error-code", "packages/database"):
        modules = dest / sub / "node_modules"
        modules.mkdir()
        for m in (source / sub / "node_modules").iterdir():
            if m.name.startswith(".") and m.name != ".bin":
                continue
            if m.name == "@monorepo":
                (modules / m.name).mkdir()
                for name in ("error-code", "typescript-config", "database", "eslint-config"):
                    (modules / m.name / name).symlink_to(dest / "packages" / name)
            else:
                (modules / m.name).symlink_to(m)
    for sub, command in [
        ("packages/error-code", "node_modules/.bin/tsc --project tsconfig.build.json"),
        ("packages/database", "node_modules/.bin/prisma generate"),
        ("apps/client", "node_modules/.bin/ng extract-i18n --output-path locale"),
        ("apps/client", "node --import tsx scripts/merge-translations.ts"),
    ]:
        run(dest / sub, command)
    verify(source, dest)


def run(cwd, command):
    env = dict(PATH=os.environ["PATH"], TMPDIR=os.environ.get("TMPDIR", "/tmp"),
               HOME=str(cwd.parents[1].parent), NG_CLI_ANALYTICS="false", CI="true", NG_BUILD_MAX_WORKERS="2",
               NODE_OPTIONS=f"--require={HERE}/local.cjs", PRISMA_HIDE_UPDATE_MESSAGE="true",
               CHECKPOINT_DISABLE="1", DIRECT_URL="postgresql://127.0.0.1:1/offline")
    r = sp.run(command.split(), cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if r.returncode:
        for line in (r.stdout + r.stderr).splitlines():
            if "ERROR" in line or "Error:" in line:
                print(line[:150])
        raise RuntimeError(command)


def angular(fixed):
    run(fixed / "apps/server", "node esbuild.config.mjs")
    run(fixed / "apps/client", "node_modules/.bin/ng build --configuration=production --output-path=dist/local")


def adapt(fixed):
    src = fixed / "apps/server/dist/main.js"
    dst = src.with_name("loopback.js")
    code = src.read_bytes()
    old = b'import yaml from "js-yaml";'
    assert code.count(old) == 1
    dst.write_bytes(code.replace(old, b'import * as yaml from "js-yaml";'))
    return checksum(src), checksum(dst)


def workspace(root, port):
    root.mkdir()
    copy_workspace(root, fixture=False)
    workers(root, COMPILER, 1)
    entry = root / "apps/server/main.nx"
    content = entry.read_text()
    assert content.count("listen(19273)") == 1
    entry.write_text(content.replace("listen(19273)", f"listen({port})"))


def naxus(root):
    build(root, "server", "release")
    out = root / ".naxus/out/client/release"
    out.mkdir(parents=True, exist_ok=True)
    for lang in ("en", "ja"):
        pages = RoutePages(root, "release", lang)
        (out / lang / "main.mjs").write_bytes(pages.script)
        (out / lang / "index.html").write_bytes(pages.index)


def check_inputs(source, sdk):
    assert __debug__ and sys.platform == "darwin" and sys.version_info[:2] == (3, 12)
    assert sp.check_output(["node", "-v"], text=True).strip() == "v26.15.1"
    # Allow the measurements and documentation to be committed independently.
    base = "a98b9c57a8cd034744d01bc96770606239d3c4c2"
    inputs = ["apps", "packages", "migrations", "naxus.workspace.toml", "tools", ":(exclude)tools/performance"]
    assert not sp.check_output(["git", "-C", APP, "diff", "--name-only", base, "--", *inputs])
    assert not sp.check_output(["git", "-C", APP, "ls-files", "--others", "--exclude-standard", "--", *inputs])
    assert sp.check_output(["git", "-C", COMPILER, "rev-parse", "HEAD"], text=True).strip() == (
        "902bd4555f65c74cfc703535002f667365419b10")
    assert not sp.check_output(["git", "-C", COMPILER, "status", "--porcelain", "--", "scripts", "examples/web"])
    assert checksum(source / "pnpm-lock.yaml") == "65093d55e871ccd6f0e0aeebe688047ccc0d0ee7c4e14edc02a9606ab0e4e514"
    assert checksum(sdk / "SHA256SUMS") == "c9c853124e45d698de5d38cfcea049a4e001266d3b0450f1113f5caf8dc2b714"
    assert len((sdk / "SHA256SUMS").read_text().splitlines()) == 378
    sp.run(["shasum", "-a", "256", "-c", "SHA256SUMS"], cwd=sdk, check=True, stdout=sp.DEVNULL)
    for name, n, expected in [
        ("initial", 84, "1ed6a83a42f24c4f9e733b9922837ca018925c6a07018cb2b400e7a6fb8f7aad"),
        ("replay", 17, "abd662fa840e9dc31480f163d5f3e5f384eeb1eec1fd62cbb34af7e573137842"),
    ]:
        path = APP / "migrations/versions" / (name+".sql")
        assert checksum(path) == expected and len(path.read_bytes().splitlines()) == n
        assert expected in (APP/"migrations/approved").read_text()
    assert sp.check_output(["git", "-C", source, "rev-parse", PIN+"^{commit}"], text=True).strip() == PIN


def diagnostic(fixed):
    cwd = fixed/"apps/server"
    assert '"version": "5.4.2"' in (cwd/"node_modules/js-yaml/package.json").read_text()
    r = sp.run(["node", "--require", HERE/"local.cjs", "dist/main.js"], cwd=cwd, timeout=6,
             env=dict(PATH=os.environ["PATH"], NODE_ENV="production"), capture_output=True)
    msg = "The requested module 'js-yaml' does not provide an export named 'default'"
    assert r.returncode == 1 and msg.encode() in r.stderr
    return dict(reason=msg, hashes=adapt(fixed))


def copy_reference(source, dest):
    import shutil
    def skip(root, items):
        if Path(root) in {source, source/"apps/server", source/"apps/client"}:
            return {"Library", "dist", ".angular", ".cache"}
        return set()
    shutil.copytree(source, dest, symlinks=True, ignore=skip)


def artifacts(folder, name):
    if name == "angular":
        client = folder/"apps/client/dist/local"
        files = [folder/"apps/server/dist/main.js", client/"server/server.mjs",
               *[next((client/"browser"/lang).glob("main-*.js")) for lang in ("ja", "en")]]
    else:
        out = folder/".naxus/out"
        files = [out/"server/release/server",
               *(out/"client/release"/lang/f for lang in ("ja", "en") for f in ("main.mjs", "render.mjs"))]
    assert all(f.stat().st_size for f in files)
    return {str(f.relative_to(folder)):checksum(f) for f in files}
