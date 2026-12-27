"""Build each route table and its UI from the same Naxus sources."""
from pathlib import Path
import json
import re
import shutil
from tempfile import TemporaryDirectory

from boundaries import MEMBERS, TOKENS
from check_workspace import build

LANGUAGES = ("en", "ja")
JAPANESE = re.compile("[ぁ-龥（）、。　「」]")
TEXT = re.compile(r'[^<>{}"@\n]+')
PREFIX = re.compile(r'^/(en|ja)(?=/|$)')


def preferred(header):
    choices = []
    for entry in header.split(","):
        item = re.fullmatch(r"\s*(en|ja)(?:-[a-z0-9-]+)?\s*(?:;\s*q=(0(?:\.\d{0,3})?|1(?:\.0{0,3})?))?\s*", entry.lower())
        if item and (quality := float(item[2] or 1)):
            choices.append((item[1], quality))
    return max(choices, key=lambda pair: pair[1], default=("en", 0))[0]


def translated(source, dictionary, template):
    def label(m):
        raw = m[0]
        if not template and not raw.startswith('"'):
            return raw
        value = raw if template else raw[1:-1]
        if not JAPANESE.search(value):
            return raw
        key = value.strip(" \t")
        replacement = dictionary[key]
        if re.search(r'[<>{}"@\\\r\n]', replacement):
            raise ValueError("Unexpected syntax in translation")
        return raw.replace(key, replacement)
    return (TEXT if template else TOKENS).sub(label, source)


def local_build(root, profile, lang, manifest):
    # Never transform data from the API, generated JS or a shared checkout.
    with TemporaryDirectory() as tmp:
        dest = Path(tmp).resolve()
        shutil.copyfile(root / "naxus.workspace.toml", dest / "naxus.workspace.toml")
        for folder in MEMBERS.values():
            shutil.copytree(root / folder, dest / folder, ignore=shutil.ignore_patterns(".naxus"))
        client = dest / "apps/client"
        catalog = json.loads((client / "i18n/en.json").read_text())
        for path in client.rglob("*"):
            if path.suffix not in (".nx", ".html") or "favorite-article" in path.parts:
                continue
            source = path.read_text()
            if path.name.endswith("-route.nx"):
                source, count = re.subn(r'(@Route\(\{ path: ")(/[^"]*)"', lambda m:
                    m[1] + "/" + lang + (m[2] if m[2] != "/" else "") + '"', source)
                if count != 1:
                    raise ValueError("Unrecognized route declaration")
            if lang == "en":
                source = translated(source, catalog, path.suffix == ".html")
            path.write_text(source)
        # The SDK requires a root entry even though the gateway redirects it.
        (client / "root-route.nx").write_text('import { Route } from "@naxus/router/route";\n@Route({ path: "/" })\nclass RootRoute {}\n')
        table = client / "app-routes.nx"
        table.write_text('import { RootRoute } from "./root-route.nx";\n' +
                         table.read_text().replace("@Routes({", "@Routes({\n  RootRoute: MissingComponent,"))
        build(dest, "client", profile)
        program = (dest / ".naxus/out/client" / profile / "main.mjs").read_bytes()
        return program, manifest(client, program), (client / "index.html").read_bytes()
