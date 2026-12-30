"""Check the same Naxus message service used by both client builds."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import re
import subprocess
from check_codes import browser_command, browser_probe, wire_values
from check_workspace import build, copy_workspace, ROOT, PROFILES
from locales import LANGUAGES, translated, local_build, JAPANESE
from route_pages import CLIENT, SERVER


def checked_routes(client, program, mode):
    # The SDK writes 14 registered paths. The fifteenth matcher slot is
    # reserved for a miss, with no separately registered fallback page.
    record = client.parents[1] / ".naxus/cache/client" / ("web-" + mode)
    kind, host, _, js, _, version, table = record.read_text().split("\n", 6)
    assert kind == "web-v1 " + mode
    assert host == "index.html " + sha256((client / "index.html").read_bytes()).hexdigest()
    assert js == "main.mjs " + sha256(program).hexdigest()
    assert version == "routes " + sha256(table.encode()).hexdigest()
    pages = [row.split() for row in table.splitlines() if row.startswith("page ")]
    routes = [row.split() for row in table.splitlines() if row.startswith("route ")]
    assert len(pages) == len(routes) == 14
    names = set()
    for i, (page, route) in enumerate(zip(pages, routes), 1):
        path = page[4]
        assert route == ["route", str(i), re.sub(r":\w+", ":s0", path), path]
        names.add("RootRoute" if path == "/" else page[2].removesuffix("Component") + "Route")
    assert names == (CLIENT | SERVER) - {"notFound"}
    assert program.count(b'["",null],') == 1
    return [page[4] for page in pages]


def verify(upstream):
    f = ROOT / "apps/client/i18n/error-text.nx"
    src = f.read_text()
    pairs = re.findall(r'if \(code == "(.*?)"\) \{ return "(.*?)"; \}',src)
    labels = dict(pairs)
    assert len(pairs) == len(labels)
    codes = set(wire_values()) | {"UNEXPECTED_ERROR"}
    assert codes.union({"RESULT_EXPIRED","ARTICLE_VERSION_CONFLICT","IDEMPOTENCY_CONFLICT"}) == {
        key for key in labels if key.isupper()}
    catalog = json.loads((f.parent/"en.json").read_text())
    print(len(catalog),"English translations, including language self-name")
    for lang in LANGUAGES:
        en = lang == "en"
        if upstream:
            pinned = subprocess.check_output(["git","-C",upstream,"show",
                f"2a8ad3312b7cbcbdbfe6b12dc9aa68273d98a95d:apps/client/public/i18n/error/{lang}.json"])
            errors = json.loads(pinned)["errorCodes"]
            assert codes == errors.keys()
            for code, message in errors.items():
                actual = catalog[labels[code]] if en else labels[code]
                assert actual == message + " (" + code + ")"
        for mode in PROFILES:
            program, routes, _ = local_build(ROOT, mode, lang,
                                             lambda client, js: checked_routes(client, js, mode))
            assert routes[:2] == ["/", "/" + lang]
            assert all(path.startswith("/" + lang + "/") for path in routes[2:])
            assert ('["/'+lang+'",').encode() in program
            if en:
                assert not JAPANESE.search(program.decode().replace("日本語",""))
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                copy_workspace(root, fixture=False)
                client = root/"apps/client"
                if en:
                    (client/"i18n/error-text.nx").write_text(translated(src,catalog,False))
                (client/"main.nx").write_text(
                    'import { ErrorText } from "./i18n/error-text.nx";\n'
                    'class App { constructor(private label: ErrorText) {}\n  run() {\n' +
                    ''.join('console.log(this.label.describe("' + k + '"));\n' for k in [*labels,"UNKNOWN_EXTERNAL_TEXT"]) +
                    'return 0.0;\n  }\n}\n')
                browser_probe(client, (client / "main.nx").read_text())
                build(root,"client",mode)
                actual = subprocess.check_output(browser_command(root/".naxus/out/client"/mode),text=True).splitlines()
                assert actual == [catalog[v] if en else v for v in [*labels.values(),"予期しないエラーが発生しました"]]
                print(lang, mode, "17 shared + unexpected + 3 retry codes, 13 validation reasons and unknown fallback OK")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream",type=Path)
    verify(parser.parse_args().upstream)
