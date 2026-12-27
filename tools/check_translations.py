"""Check the same Naxus message service used by both client builds."""
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import re
import subprocess
from check_codes import wire_values
from check_workspace import build, copy_workspace, ROOT, PROFILES
from locales import LANGUAGES, translated, local_build, JAPANESE
from route_pages import manifest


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
            program, routes, _ = local_build(ROOT, mode, lang, manifest)
            assert len(routes) == 15 and ('["/'+lang+'",').encode() in program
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
                build(root,"client",mode)
                actual = subprocess.check_output(["node",root/".naxus/out/client"/mode/"main.mjs"],text=True).splitlines()
                assert actual == [catalog[v] if en else v for v in [*labels.values(),"予期しないエラーが発生しました"]]
                print(lang, mode, "17 shared + unexpected + 3 retry codes, 13 validation reasons and unknown fallback OK")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream",type=Path)
    verify(parser.parse_args().upstream)
