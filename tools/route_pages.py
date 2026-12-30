"""Package the checked Naxus Web entry for this loopback application only."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import threading
from locales import local_build

# The compiler's own matcher chooses the route (including invalid segments).
# Name each route explicitly. A new route must make a privacy decision here.
CLIENT = {"RootRoute", "EditorRoute", "UpdateRoute", "ManageRoute", "SettingsRoute", "LoginRoute", "RegisterRoute"}
SERVER = {"HomeRoute", "ArticleRoute", "ProfileRoute", "UnauthorizedRoute", "ForbiddenRoute",
          "MissingRoute", "PrivacyRoute", "notFound"}
ENTRY = b'\nmain();\nexport {};\n'
HOST = b'<div id="app"></div>'


def imports(path):
    return {name: (path.parent / ref).resolve()
            for name, ref in re.findall(r'^import \{ (\w+) \} from "(\..+?\.nx)";', path.read_text(), re.M)}


def dependencies(path, seen):
    if path in seen:
        return
    seen.add(path)
    for name, source in imports(path).items():
        if name != "AppRoutes":
            dependencies(source, seen)
    for template in re.findall(r'templateUrl: "(\..+?\.html)"', path.read_text()):
        seen.add((path.parent / template).resolve())


def manifest(client, program):
    table = client / "app-routes.nx"
    sources = imports(table)
    pairs = re.findall(r'^  (\w+): (\w+),?$', table.read_text(), re.M)
    patterns = re.findall(rb'^\["([^"]*)",view\d+\],$', program, re.M)
    if len(pairs) != len(patterns) or {name for name, _ in pairs} != CLIENT | SERVER:
        raise ValueError("Unexpected Web route table")
    common = {table, client / "index.html", *(client / "initial").glob("*.mjs"), client / "vendor/marked.mjs"}
    dependencies(client / "main.nx", common)
    routes = []
    for (name, page), pattern in zip(pairs, patterns):
        files = common.copy()
        dependencies(sources[page], files)
        if name != "notFound":
            source = sources[name]
            dependencies(source, files)
            path = re.search(r'@Route\(\{ path: "([^"]+)"', source.read_text())[1]
            if re.sub(r':\w+', ':s0', path).encode() != pattern:
                raise ValueError("Route ordering differs from the SDK")
        elif pattern:
            raise ValueError("Expected fallback last")
        digest = sha256(name.encode())
        for path in sorted(files):
            digest.update(str(path.relative_to(client)).encode() + b'\0' + sha256(path.read_bytes()).digest())
        routes.append([name, digest.hexdigest() if name in SERVER else None])
    return routes


def public_schemas(program):
    # Reuse the strict wire readers emitted for this application's public
    # DTOs. Reject ambiguity rather than serializing an unchecked response.
    keys = {("version", "article"): "article", ("articles", "articlesCount"): "articles",
            ("comments",): "comments", ("profile",): "profile"}
    # The compiler interns each schema once. Reuse the reader paired with
    # that descriptor so SSR validates integers exactly as the client does.
    slots = {}
    for slot, raw in re.findall(rb'const (nxSchema[0-9]+)=nxJsonSlots\((\[\[.*?\]\])\);', program):
        if slot in slots:
            raise ValueError("Duplicate JSON schema")
        slots[slot] = json.loads(raw)
    readers = {"tags": b'[nxJsonSlots([["tags","List:string",null]])]'}
    for slot, reader in re.findall(rb'=nxJsonStrict\(v[0-9]+,(nxSchema[0-9]+)(,m[0-9]+)?\);', program):
        if slot not in slots:
            raise ValueError("Missing JSON schema")
        name = keys.get(tuple(field[0] for field in slots[slot]))
        args = b"[" + slot + reader + b"]"
        if name and readers.setdefault(name, args) != args:
            raise ValueError("Ambiguous public response")
    if set(readers) != set(keys.values()) | {"tags"}:
        raise ValueError("Missing public schema")
    return b"{" + b",".join(name.encode() + b":" + args for name, args in readers.items()) + b"}"


class RoutePages:
    def __init__(self, root, profile, lang="ja"):
        client = (root / "apps/client").resolve()
        out = root / ".naxus/out/client" / profile
        program, self.routes, self.index = local_build(root, profile, lang, manifest)
        if not program.endswith(ENTRY):
            raise ValueError("Unexpected Naxus JS entry")
        self.lang = lang
        out = out / lang
        out.mkdir(exist_ok=True)
        self.marked = (client / "vendor/marked.mjs").read_bytes()
        (out / "marked.mjs").write_bytes(self.marked)
        sources = {p.stem: p.read_bytes() for p in (client / "initial").glob("*.mjs")}
        build = sha256(program + self.marked + b"".join(sources[k] for k in sorted(sources)))
        shared = (program[:-len(ENTRY)] + b'\nconst rwRoutes=' + json.dumps(self.routes).encode()
                  + b';\nconst rwBuild="' + build.hexdigest().encode() + b'";\n'
                  + b'const rwLang="' + lang.encode() + b'";\n'
                  + sources["common"] + sources["markdown"] + sources["content"])
        self.script = shared + sources["connect"]
        self.renderer = out / "render.mjs"
        self.renderer.write_bytes(shared + b"\nconst rwSchemas=" + public_schemas(program) + b";\n"
                                  + sources["render"])
        self.slots = threading.BoundedSemaphore(4)

    def page(self, index, target, api, observe, origin="http://127.0.0.1"):
        if len(target) > 8192:
            return 414, b""
        if not self.slots.acquire(timeout=3):
            return 503, b""
        try:
            # Never pass headers, cookies, the parent environment or a request
            # URL in the command line. Each request gets its own Store and heap.
            proc = subprocess.run(["node", "--max-old-space-size=128", self.renderer.resolve()],
                                  env={"PATH": os.environ["PATH"]},
                                  input=json.dumps([target, api, origin]).encode(), capture_output=True, timeout=10)
            if proc.returncode:
                raise ValueError("renderer failed")
            result = json.loads(proc.stdout)
            index = (index.replace(b'<html lang="ja">', f'<html lang="{self.lang}">'.encode())
                     .replace(b'src="/main.mjs"', f'src="/{self.lang}/main.mjs"'.encode())
                     .replace(b'<title>conduit | RealWorld</title>', result["head"].encode()))
            if result["html"] is None:
                return 200, index
            observe(result["reads"])
            if index.count(HOST) != 1:
                raise ValueError("Missing mount point")
            return 200, index.replace(HOST, result["html"].encode())
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError):
            return 503, b""
        finally:
            self.slots.release()
