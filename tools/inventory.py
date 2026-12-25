"""Extract the declarations used by this specific Angular/NestJS revision."""
import argparse
from collections import Counter
from pathlib import Path
import re
import subprocess

PIN = "2a8ad3312b7cbcbdbfe6b12dc9aa68273d98a95d"
OUTPUT = Path(__file__).resolve().parents[1] / "docs/inventory.md"


def inventory(source):
    def git(*args):
        return subprocess.check_output(["git", "-C", source, *args], text=True)

    def read(path):
        return git("show", PIN + ":" + path)

    paths = git("ls-tree", "-r", "--name-only", PIN).splitlines()
    lines = ["# 移植元の宣言一覧", "", f"対象コミット {PIN}", "",
             "tools/inventory.py で生成します。実行結果や移植済みの件数は含みません。"]

    def section(name, values):
        lines.extend(["", f"## {name}（{len(values)}）", ""])
        lines.extend("- " + v for v in values)

    client = "apps/client/src/app/"
    modes = dict(re.findall(r"path: '([^']*)',\s*renderMode: RenderMode\.(\w+)",
                            read(client + "app.routes.server.ts")))
    pages = []
    for route in re.findall(r"path: '([^']*)'", read(client + "app.routes.ts")):
        children = [route]
        if route == "error":
            children = ["error/" + p for p in re.findall(
                r"path: '([^']*)'", read(client + "error/error.routes.ts"))]
        for child in children:
            pages.append(f"/{child}  ({modes.get(route, modes['**'])})")
    section("画面とフォールバック（言語接頭辞を除く）", pages)

    prefix = re.search(r"setGlobalPrefix\('([^']+)'\)", read("apps/server/src/main.ts"))[1]
    endpoints = {}
    for path in paths:
        if not (path.startswith("apps/server/src/") and path.endswith(".controller.ts")):
            continue
        code = read(path)
        base = re.search(r"@Controller\((?:'([^']*)')?\)", code)[1]
        for verb, suffix in re.findall(r"@(Get|Post|Put|Delete|Patch)\((?:'([^']*)')?\)", code):
            url = "/".join(filter(None, (prefix, base, suffix)))
            key = f"{verb.upper()} /{url}"
            if key in endpoints:
                raise ValueError(key)
            endpoints[key] = path
    section("HTTP API", [f"{k}  ({v})" for k, v in sorted(endpoints.items())])
    schema = read("packages/database/prisma/schema.prisma")
    models = re.findall(r"^model (\w+) ", schema, re.M)
    section("PostgreSQL モデル", models)
    codes = re.findall(r"^  ([A-Z_]+): '\1',", read("packages/error-code/src/error-code.ts"), re.M)
    section("共有エラーコード", codes)
    tests = Counter("/".join(p.split("/")[:2]) for p in paths if p.endswith((".spec.ts", ".test.ts")))
    section("試験ファイルの配置", [f"{k}  {v} 件" for k, v in sorted(tests.items())])
    section("GitHub Actions", [p for p in paths if p.startswith(".github/workflows/")])
    counts = (len(pages), len(endpoints), len(models), len(codes), sum(tests.values()))
    if counts != (13, 27, 7, 17, 177):
        raise ValueError(counts)
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    result = inventory(args.source)
    if args.check:
        if OUTPUT.read_text() != result:
            raise SystemExit("docs/inventory.md が固定版と一致しません")
        print("OK", PIN)
    else:
        OUTPUT.write_text(result)
