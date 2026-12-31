"""Build each actual entry and isolate all destructive probes in disposable copies."""
from hashlib import sha256
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

import boundaries
from check_codes import browser_command, browser_probe, method, wire_values

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = ["VALIDATION_ERROR", "2", "日本語"]
PROFILES = ("debug", "release")


def cli(root, app, *args):
    return subprocess.run(["naxus", "--package", app, *args], cwd=root, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)


def success(result):
    if result.returncode:
        raise RuntimeError(result.stdout)


def build(root, app, profile):
    success(cli(root, app, "build", *(["--release"] if profile == "release" else [])))


def run(root, app, profile, expected):
    out = root / ".naxus/out" / app / profile
    command = browser_command(out) if app == "client" else [out / app]
    actual = subprocess.check_output(command, cwd=root, text=True, timeout=10).splitlines()
    if actual != expected:
        raise ValueError((app, profile, actual, expected))


def copy_workspace(root, *, fixture=True, omit=()):
    shutil.copyfile(ROOT / "naxus.workspace.toml", root / "naxus.workspace.toml")
    for folder in boundaries.MEMBERS.values():
        shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns(".naxus", *omit))

    # Retain the M27.2 command-line ownership and isolation checks. The live
    # programs now need a browser and a loopback HTTP server (check_tags.py).
    if fixture:
        for app in boundaries.APPS:
            shutil.copyfile(ROOT / "tools/fixtures/workspace.nx", root / boundaries.MEMBERS[app] / "main.nx")


def transport_pages(client):
    # Match the two pages present in the pinned M27.3 transport tests.
    (client / "app-component.nx").write_text(
        '@Component({ selector: "app-root", templateUrl: "./app.html" }) class AppComponent {}\n')
    (client / "app-routes.nx").write_text("""import { Routes } from "@naxus/router/routes";
import { HomeComponent } from "./home-component.nx";
import { RegisterComponent } from "./auth/register-component.nx";

@Routes({ pages: [
  { path: "/", component: HomeComponent },
  { path: "/register", component: RegisterComponent }
] })
class AppRoutes {}
""")
    index = client / "index.html"
    index.write_text(index.read_text().replace('<main id="app"></main>', '<main><app-root id="app"></app-root></main>'))
    action = client / "auth/register-component.nx"
    action.write_text(action.read_text().replace('import { HomeRoute } from "../home-route.nx";\n', "")
                      .replace('this.router.replace<HomeRoute>()', 'this.router.replace("/")'))
    link = client / "auth/register.html"
    link.write_text(link.read_text().replace('[routerLink]="HomeRoute"', '[routerLink]="/"'))


def copy_transport_fixture(root):
    """Keep the M27.3 wire oracle isolated from the database-backed routes.

    Use the historical article handlers and editors only in a temporary copy.
    Pin the matching old session fixtures here too. The live
    article application is exercised separately by check_article_replay.py.
    """
    # Automatic discovery must see exactly the seven historical controllers.
    # The current database-backed controllers need a different ArticleWrite.
    copy_workspace(root, fixture=False, omit=("*-controller.nx",))
    for rel in ("apps/server/tags/tag-source.nx", "apps/server/tags/tags-controller.nx",
                "apps/server/favorite-article/favorite-article-controller.nx",
                "apps/server/article-write.nx", "apps/server/auth/auth-controller.nx",
                "apps/server/auth/session-cookies.nx", "apps/server/auth/registration-controller.nx",
                "apps/client/tags/tags.html", "apps/client/auth/register.html", "apps/client/articles/article-row.nx",
                "apps/client/home.html", "apps/client/home-component.nx", "apps/client/auth/session.html",
                "apps/client/auth/session-component.nx", "apps/client/auth/register-component.nx",
                "apps/client/index.html", "apps/client/app.html", "apps/client/tags/tags-component.nx"):
        (root / rel).write_bytes(subprocess.check_output(["git", "show", "4c8d0dc:" + rel], cwd=ROOT))
    transport_pages(root / "apps/client")
    for feature in ("create-article", "edit-article", "articles"):
        for path in (ROOT / "apps/server" / feature / (feature + "-controller.nx"),
                     ROOT / "apps/client" / feature / (feature + "-component.nx"),
                     ROOT / "apps/client" / feature / (feature + ".html")):
            relative = path.relative_to(ROOT)
            (root / relative).write_bytes(subprocess.check_output(
                ["git", "show", "4c8d0dc:" + relative.as_posix()], cwd=ROOT))


    update_transport_server(root / "apps/server")


def update_transport_server(server):
    """Keep historical responses and use today's public HTTP imports and int width."""
    for path in server.rglob("*.nx"):
        original = path.read_text()
        lines = []
        for line in original.splitlines(keepends=True):
            # Only the pinned handlers used the old per-class HTTP paths.
            # Native login imports request helpers, not controller classes.
            if (line.startswith("import { ") and ' from "@naxus/http/' in line
                    and not (path == server / "auth/login-flows.nx"
                             and ' from "@naxus/http/request-io"' in line)):
                name = line.split()[2]
                assert (name, "@naxus/http") in boundaries.sdk_exports("server"), (path, name)
                line = f'import {{ {name} }} from "@naxus/http";\n'
            elif path == server / "main.nx" and 'Controller } from "./' in line:
                # Use the real runtime port option with the pinned handlers.
                continue
            lines.append(line)
        source = "".join(lines)
        if path == server / "articles/articles-controller.nx":
            upper = "      if (4294967295 < value) { above = true; }\n"
            assert upper in source
            source = source.replace(upper, "").replace("4294967295", "2147483647")
        if source != original:
            path.write_text(source)


def fingerprints(root, app):
    out = root / ".naxus/out" / app
    return {f.relative_to(out): sha256(f.read_bytes()).digest()
            for f in out.rglob("*") if f.is_file()}


def probe_workspace(root):
    copy_workspace(root)
    client = root / boundaries.MEMBERS["client"]
    browser_probe(client, (client / "main.nx").read_text())


def isolation(root, app, other):
    probe_workspace(root)
    for profile in PROFILES:
        build(root, other, profile)
        build(root, app, profile)
    before = fingerprints(root, other)
    entry = root / boundaries.MEMBERS[app] / ("probe.nx" if app == "client" else "main.nx")
    values = wire_values()
    calls = "".join(f"console.log(this.codes.{method(v)}());\n" for v in values)
    last = "console.log(result.tags[1]);"
    entry.write_text(entry.read_text().replace(last, last + "\n" + calls))
    for profile in PROFILES:
        build(root, app, profile)
        run(root, app, profile, EXPECTED + values)
        if not before or fingerprints(root, other) != before:
            raise ValueError(f"{app} build changed {other}")
        run(root, other, profile, EXPECTED)
    print(app, "17 codes OK; edit preserved", other, "debug + release")


def shared_edit(root):
    probe_workspace(root)
    codes = root / boundaries.MEMBERS["error-code"] / "src/error-code.nx"
    original = codes.read_text()
    for value in (EXPECTED[0], "TEMPORARY_CODE", EXPECTED[0]):
        codes.write_text(original.replace(EXPECTED[0], value))
        for app in boundaries.APPS:
            for profile in PROFILES:
                build(root, app, profile)
                run(root, app, profile, [value, *EXPECTED[1:]])
    print("Both consumers picked up the shared error-code edit and its reversal")


def reject(root, app, reason, diagnostic=None):
    try:
        boundaries.check(root)
    except ValueError as error:
        if reason not in str(error):
            raise
    else:
        raise ValueError(f"{app}: policy accepted {reason}")
    result = cli(root, app, "check")
    if diagnostic and (result.returncode == 0 or diagnostic not in result.stdout):
        raise ValueError((app, diagnostic, result.stdout))
    if result.returncode < 0:
        raise RuntimeError(result)
    print(app, reason, "rejected by policy; SDK:", diagnostic or
          ("accepted" if result.returncode == 0 else result.stdout.strip()))


def negative(root, app, other):
    copy_workspace(root)
    base = root / boundaries.MEMBERS[app]
    manifest = base / "naxus.toml"
    normal = manifest.read_text()
    manifest.write_text(normal + f'\n[dev-dependencies]\n{other} = "workspace:{other}"\n')
    reject(root, app, "dependency boundary")
    for package in ("contracts", "error-code"):
        manifest.write_text(normal.replace(f'{package} = "workspace:{package}"', ""))
        reject(root, app, "dependency boundary", "NX2612")
    manifest.write_text(normal + f'{other} = "workspace:{other}"\n')
    reject(root, app, "dependency boundary")
    manifest.write_text(normal)

    entry = base / "main.nx"
    source = entry.read_text()
    for type_name, source_path in boundaries.sdk_exports(other):
        entry.write_text(f'import {{ {type_name} }} from "{source_path}";\n' + source)
        reject(root, app, "non-public import")
    for type_name, source_path in boundaries.sdk_exports(app):
        entry.write_text(f'import {{ Wrong{type_name} }} from "{source_path}";\n' + source)
        reject(root, app, "non-public import")
    entry.write_text(source)
    for public in boundaries.PUBLIC:
        imported = source
        if public not in source:
            imported = f'import {{ {boundaries.PUBLIC[public]} }} from "{public}";\n' + source
        package, file = public.split("/")
        entry.write_text(imported.replace(public, f"../../packages/{package}/src/{file}.nx"))
        reject(root, app, "non-public import", "NX2612")
        entry.write_text(imported.replace(boundaries.PUBLIC[public], "Internal"))
        reject(root, app, "non-public import", "unknown export")
    entry.write_text(source)

    for package in ("contracts", "error-code"):
        shared = root / boundaries.MEMBERS[package] / "naxus.toml"
        original = shared.read_text()
        shared.write_text(original + f'\n[dependencies]\n{app} = "workspace:{app}"\n')
        reject(root, app, f"{package}: dependency boundary", "workspace cycle")
        # Break the cycle. The architecture still forbids this edge.
        manifest.write_text(normal.replace(f'{package} = "workspace:{package}"', ""))
        entry.write_text("class App { run() { return 0.0; } }\n")
        reject(root, app, f"{package}: dependency boundary")
        manifest.write_text(normal)
        entry.write_text(source)
        shared.write_text(original)
        # A valid, otherwise usable class behind an unlisted path.
        hidden = shared.parent / "src/internal.nx"
        hidden.parent.mkdir(exist_ok=True)
        hidden.write_text('class Internal { validationError(): string { return "hidden"; } }\n')
        entry.write_text(source.replace("error-code/error-code", package + "/internal")
                         .replace("ErrorCode", "Internal"))
        reject(root, app, "non-public import", "unknown export")
        entry.write_text(source)
        hidden.unlink()


def dependency_imports(root, app, other):
    """Check the SDK itself using a disposable application and unit test."""
    copy_workspace(root)
    base = root / boundaries.MEMBERS[app]
    manifest = base / "naxus.toml"
    main = base / "main.nx"
    unit = base / "src/imports.test.nx"
    unit.parent.mkdir(exist_ok=True)
    sample = """import { Test, Expect } from '@naxus/test';
class ImportsTest {
  @Test("public dependencies") probe() { Expect.equal(1, 1); }
}
"""
    cli_main = "class App { run() { return 0.0; } }"
    normal = manifest.read_text().split("[dependencies]")[0]
    package = root / boundaries.MEMBERS["contracts"]
    hidden = package / "src/hidden.nx"
    hidden.write_text("class Hidden {}")
    for development in (False, True):
        table = "dev-dependencies" if development else "dependencies"
        command = "test" if development else "check"
        consumer = unit if development else main
        main.write_text(cli_main)
        for dependency, name, source, reason in [
            ("contracts", "TagsDto", "contracts/tags-dto", None),
            ("contracts", "Hidden", "contracts/hidden", "unknown export"),
            ("contracts", "Hidden", "contracts/tags-dto", "unknown export"),
            (other, "App", other, "cannot import application"),
        ]:
            manifest.write_text(normal + f'[{table}]\n{dependency}="workspace:{dependency}"\n')
            consumer.write_text(f'import {{ {name} }} from "{source}";\n' +
                                (sample if development else cli_main))
            result = cli(root, app, command)
            if reason:
                assert result.returncode == 1 and reason in result.stdout, result
            else:
                success(result)
                if development:
                    assert "1 passed" in result.stdout, result
        # A development edge can close a cycle through a normal dependency.
        reverse = root / boundaries.MEMBERS[other] / "naxus.toml"
        before = reverse.read_text()
        reverse.write_text(before + f'{app}="workspace:{app}"\n')
        cycle = cli(root, app, command)
        assert cycle.returncode == 1 and "cycle" in cycle.stdout, cycle
        reverse.write_text(before)
        print(app, table, "shared exports, application boundary and cycle OK")


def modules(root):
    for member in ("contracts", "error-code"):
        success(cli(root, member, "check"))
        for profile in PROFILES:
            build(root, member, profile)
            out = root / ".naxus/out" / member / profile
            definition = (out / (member + ".nxi")).read_text()
            actual = [line[4:] for line in definition.splitlines() if line.startswith("// /")]
            expected = [path.split("/", 1)[1] + "/" + name for path, name in boundaries.PUBLIC.items()
                        if path.startswith(member + "/")]
            assert sorted(actual) == sorted(expected), (actual, expected)
            if member == "contracts":
                assert "params?: JsonParams;" in definition and "bio?: string;" in definition
            assert not (out / member).exists() and not list(out.glob("*.mjs")), out
        attempt = cli(root, member, "run")
        assert attempt.returncode == 1 and "module has no application entry" in attempt.stdout, attempt
        print(member, "public declarations checked, debug + release, no executable")


def auth_imports(root):
    """Each member of an import list must be allowed at its own call site."""
    copy_workspace(root, fixture=False)
    boundaries.check(root)
    server = root / "apps/server"
    for file, sources in boundaries.AUTH_IMPORTS.items():
        used = set(boundaries.imports(server / file))
        for source, names in sources.items():
            assert {name for name, path in used if path == source} == names, (file, source)

    def reject_import(path, line, reason):
        original = path.read_text() if path.exists() else None
        path.write_text(line + "\n" + (original or ""))
        try:
            boundaries.check(root)
        except ValueError as error:
            assert str(error) == f"{path}: {reason}", error
        else:
            raise AssertionError((path, line))
        finally:
            if original is None:
                path.unlink()
            else:
                path.write_text(original)

    for member in boundaries.APPS:
        base = root / boundaries.MEMBERS[member]
        probe = base / "auth/import-probe.nx"
        for source, name in (("@naxus/process/environment", "Environment"),
                             ("@naxus/http/request-io", "nx_web_now")):
            reject_import(probe, f'import {{ {name} }} from "{source}";',
                          f"non-public import {name} from {source}")

    login = server / "auth/google-login.nx"
    for names, denied in (("SignInHttps, /* second */ JsonDocument", "JsonDocument"),
                          ("Wrong, FormField", "Wrong"), ("SignInHttps, FormField, AuthCrypto", "AuthCrypto"),
                          ("SignInHttps FormField", None), ("SignInHttps,", None)):
        reason = f"non-public import {denied} from @naxus/http-client" if denied else "unsupported import syntax"
        reject_import(login, f'import {{ {names} }} from "@naxus/http-client";', reason)
    # Exercise the legacy HTTP import translation without requiring Git
    # history or substituting the old handlers for the application.
    fixture = root / "transport/auth"
    fixture.mkdir(parents=True)
    current = server / "auth/login-flows.nx"
    shutil.copyfile(current, fixture / current.name)
    handler = fixture / "auth-controller.nx"
    handler.write_text('import { Get } from "@naxus/http/get";\n')
    update_transport_server(fixture.parent)
    assert (fixture / current.name).read_bytes() == current.read_bytes()
    assert handler.read_text() == 'import { Get } from "@naxus/http";\n'
    boundaries.check(root)
    print("Native authentication imports checked by member, file, name and source")


def main():
    boundaries.check(ROOT)
    with TemporaryDirectory() as temp:
        auth_imports(Path(temp).resolve())
    modules(ROOT)
    for app in boundaries.APPS:
        success(cli(ROOT, app, "check"))
        for profile in PROFILES:
            build(ROOT, app, profile)
            print(app, profile, "application built")
    with TemporaryDirectory() as temp:
        shared_edit(Path(temp).resolve())
    for app, other in (("client", "server"), ("server", "client")):
        for probe in (isolation, negative, dependency_imports):
            with TemporaryDirectory() as temp:
                probe(Path(temp).resolve(), app, other)


if __name__ == "__main__":
    main()
