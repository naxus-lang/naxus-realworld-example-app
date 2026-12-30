"""Check the shared wire values using two isolated Naxus consumers."""
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def method(code):
    first, *rest = code.lower().split("_")
    return first + "".join(part.title() for part in rest)


def wire_values():
    values = re.findall(r"^- ([A-Z_]+)$", (ROOT / "docs/inventory.md").read_text(), re.M)
    if len(values) != 17 or len(set(values)) != 17:
        raise ValueError(values)
    return values


def browser_probe(app, source):
    """Execute the same fixture body when the SDK mounts the registered root."""
    (app / "main.nx").write_text(
        'import { WebApplication } from "@naxus/app";\n'
        'import { Probe } from "./probe.nx";\n'
        '@WebApplication({ root: Probe }) class App { run() { return 0.0; } }\n')
    (app / "index.html").write_text("<app-probe></app-probe>")
    (app / "probe.html").write_text("<p></p>")
    (app / "probe.nx").write_text(source.replace(
        "class App {", '@Component({ selector: "app-probe", templateUrl: "./probe.html" }) class Probe {'
    ).replace("run()", "onInit(): void").replace("return 0.0;", ""))


def browser_command(out):
    # These CLI assertions observe stdout only. Supply a host for the empty
    # template without inspecting or modifying the generated module.
    host = """
        globalThis.document = {
          querySelectorAll: tag => tag === "app-probe" ? [{replaceChildren(){}, appendChild(){}}] : [],
          createElement: () => ({})
        };
        await import(process.argv[1]);
    """
    return ["node", "--input-type=module", "--eval", host, (out / "main.mjs").as_uri()]


def verify(tmp):
    values = wire_values()
    shutil.copytree(ROOT / "packages/error-code", tmp / "packages/error-code")
    (tmp / "naxus.workspace.toml").write_text(
        '[members]\nclient="apps/client"\nserver="apps/server"\nerror-code="packages/error-code"\n')
    calls = "".join(f"console.log(this.codes.{method(v)}());\n" for v in values)
    for name in ("client", "server"):
        app = tmp / "apps" / name
        app.mkdir(parents=True)
        (app / "naxus.toml").write_text(
            f'name="{name}"\nversion="1"\ntype="application"\n'
            'entry="main.nx"\n[dependencies]\nerror-code="workspace:error-code"\n')
        (app / "main.nx").write_text(
            'import { ErrorCode } from "error-code/error-code";\n'
            'class App { constructor(private codes: ErrorCode) {} run(){\n'
            + calls + 'return 0.0;} }\n')
        if name == "client":
            browser_probe(app, (app / "main.nx").read_text())
    for name in ("client", "server"):
        cli = ["naxus", "--package", name]
        subprocess.run(cli + ["check"], cwd=tmp, check=True, timeout=60)
        for profile in ("debug", "release"):
            flags = ["--release"] if profile == "release" else []
            subprocess.run(cli + ["build", *flags], cwd=tmp, check=True, timeout=60)
            out = tmp / ".naxus/out" / name / profile
            cmd = browser_command(out) if name == "client" else [out / name]
            actual = subprocess.check_output(cmd, cwd=tmp, text=True, timeout=10).splitlines()
            if actual != values:
                raise ValueError((name, profile, actual))
            print(name, profile, len(values), "OK")


if __name__ == "__main__":
    with TemporaryDirectory() as temp:
        verify(Path(temp).resolve())
