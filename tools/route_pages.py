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
HOST = b'<app-root id="app"></app-root>'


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


def manifest(client, program, profile):
    # Bind the privacy classification to the checked table and the exact
    # generated module. No component names are inferred from a request URL.
    record = client.parents[1] / ".naxus/cache/client" / ("web-" + profile)
    kind, host, _, module, _, version, table = record.read_text().split("\n", 6)
    if (kind != "web-v1 " + profile or not table.startswith("app-root\n")
            or host != "index.html " + sha256((client / "index.html").read_bytes()).hexdigest()
            or module != "main.mjs " + sha256(program).hexdigest()
            or version != "routes " + sha256(table.encode()).hexdigest()):
        raise ValueError("Unexpected Web build")
    pages = [row.split() for row in table.splitlines() if row.startswith("page ")]
    matches = [row.split() for row in table.splitlines() if row.startswith("route ")]
    pairs = []
    for i, (page, route) in enumerate(zip(pages, matches, strict=True), 1):
        component, path = page[2], page[4]
        if route != ["route", str(i), re.sub(r":\w+", ":s0", path), path]:
            raise ValueError("Route ordering differs from the SDK")
        name = "RootRoute" if path == "/" else component.removesuffix("Component") + "Route"
        pairs.append((name, component))
    # The last, unregistered matcher slot has no page implementation.
    pairs.append(("notFound", None))
    if (len(pairs) != len(CLIENT | SERVER) or {name for name, _ in pairs} != CLIENT | SERVER
            or program.count(b'["",null],') != 1):
        raise ValueError("Unexpected Web route table")
    table = client / "app-routes.nx"
    sources = imports(table)
    common = {table, client / "index.html", *(client / "initial").glob("*.mjs"), client / "vendor/marked.mjs"}
    dependencies(client / "main.nx", common)
    routes = []
    for name, page in pairs:
        files = common.copy()
        if page:
            dependencies(sources[page], files)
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
        program, self.routes, self.index = local_build(
            root, profile, lang, lambda client, js: manifest(client, js, profile))
        if profile == "debug":
            program = program.removesuffix(b"//# sourceMappingURL=main.mjs.map\n")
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
                     .replace(b'</html>', f'<script type="module" src="/{self.lang}/main.mjs"></script></html>'.encode())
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
