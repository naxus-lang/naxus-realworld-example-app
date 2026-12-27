"""Compare the Native schema with both fixed upstream sources. Run in a fresh directory."""
from collections import Counter
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
MIGRATIONS = HERE.parents[1] / "migrations"
PIN = "2a8ad33:packages/database/prisma/"


def compare(source, catalog):
    def read(path):
        return subprocess.check_output(["git", "-C", source, "show", PIN + path], text=True)

    prisma = read("schema.prisma")
    sql = read("migrations/20251225173241_init/migration.sql")
    models = dict(re.findall(r"model (\w+) \{(.*?)\n\}", prisma, re.S))
    rows = [line.split("|") for line in catalog.splitlines()]
    assert Counter(row[0] for row in rows) == {
        "table": 7, "column": 42, "primary": 7, "unique": 7, "index": 11, "foreign": 9, "relation": 9,
    }
    tables = [row[2] for row in rows if row[:2] == ["table", "realworld"]]
    assert tables == list(models) and len(tables) == 7
    relations = {row[1]: row[2:] for row in rows if row[0] == "relation"}
    assert len(relations) == 9
    expected = []
    for table, model in models.items():
        assert '@@schema("realworld")' in model
        fields = []
        scalar = []
        for kind, owner, *parts in rows:
            if owner != table:
                continue
            if kind == "column":
                name, ty, nulls, default = parts
                native = {"integer": "Int", "timestamp(3)": "DateTime", "text": "String", "text[]": "String[]"}[ty]
                if nulls == "nullable" and ty != "text[]":
                    native += "?"
                scalar.append((name, native))
                field = f'"{name}" ' + ("SERIAL" if default == "serial" else ty.upper())
                if nulls == "required":
                    field += " NOT NULL"
                if default and default != "serial":
                    field += " DEFAULT " + default
                fields.append(field)
            elif kind in ("primary", "unique", "index"):
                key, names, method, order = parts
                assert (method, order) == ("btree", "asc")
                cols = ",".join(f'"{name}"' for name in names.split(","))
                if kind == "primary":
                    fields.append(f'CONSTRAINT "{key}" PRIMARY KEY ({cols})')
                else:
                    prefix = "UNIQUE " if kind == "unique" else ""
                    expected.append(f'CREATE {prefix}INDEX "{key}" ON "{table}"({cols})')
            elif kind == "foreign":
                key, col, target, ref, delete, update = parts
                expected.append(f'ALTER TABLE "{table}" ADD CONSTRAINT "{key}" FOREIGN KEY ("{col}") '
                                f'REFERENCES "{target}"("{ref}") ON DELETE {delete} ON UPDATE {update}')
                forward, inverse = relations[key]
                edge = re.search(rf'^\s*{forward}\s+{target}\s+@relation\((.*)\)', model, re.M)[1]
                assert f"fields: [{col}], references: [{ref}], onDelete: Cascade" in edge
                alias = re.match(r'"(\w+)"', edge)
                suffix = rf'\s+@relation\("{alias[1]}"\)' if alias else ""
                assert re.search(rf'^\s*{inverse}\s+{table}\[\]{suffix}\s*$', models[target], re.M)
            else:
                raise AssertionError(kind)
        assert scalar == re.findall(r'^\s*(\w+)\s+((?:Int|DateTime|String)(?:\?|\[\])?)', model, re.M)
        expected.append(f'CREATE TABLE "{table}" (' + ",".join(fields) + ")")
    actual = re.sub(r"--[^\n]*", "", sql).strip().rstrip(";").split(";")
    def normalize(items):
        return sorted(re.sub(r"\s+", "", item) for item in items)
    assert normalize(actual) == normalize(expected)
    print("2a8ad33: 7 tables, 42 columns, 7 primary keys, 18 indexes, 9 foreign keys and relation pairs")


def run(*cmd, cwd, status=0):
    p = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, timeout=60)
    assert p.returncode == status, p
    return p.stdout + p.stderr


def initial_generator():
    # The tests compile a private copy next to a mutable copy of the declaration.
    return (HERE / "initial.nx").read_text().replace("../../migrations/schema.nx", "./schema.nx")


def test(sdk, source, tmp):
    compiler = sdk / "bin/naxus-compiler"
    baseline = None
    # Follow has two edges to User. Its two inverse names must remain distinct.
    bad = tmp / "duplicate"
    (bad / "generated").mkdir(parents=True)
    declaration = (MIGRATIONS / "schema.nx").read_text()
    generator = initial_generator()
    (bad / "main.nx").write_text(generator)
    (bad / "schema.nx").write_text(declaration.replace('"following", "followers"', '"following", "following"'))
    run(compiler, "build", bad / "main.nx", sdk, "schema", cwd=bad)
    assert run("./schema/naxus", cwd=bad, status=1).strip() == "duplicate relation User.following"
    assert not list((bad / "generated").iterdir())
    print("duplicate inverse relation rejected before generation")
    for mode, flags in (("debug", []), ("release", ["--release"])):
        root = tmp / mode
        out = root / "generated"
        out.mkdir(parents=True)
        (root / "schema.nx").write_text(declaration)
        (root / "main.nx").write_text(generator)
        run(compiler, "build", root / "main.nx", sdk, "schema", *flags, cwd=root)
        catalog = run("./schema/naxus", cwd=root)
        compare(source, catalog)
        files = {p.name: p.read_bytes() for p in out.iterdir()}
        assert len(files) == 28
        repeat = root / "repeat"
        (repeat / "generated").mkdir(parents=True)
        assert run("../schema/naxus", cwd=repeat) == catalog
        assert {p.name: p.read_bytes() for p in (repeat / "generated").iterdir()} == files
        if baseline:
            assert (catalog, files) == baseline
        baseline = catalog, files
        # Four extra booleans carry SQL nullability in the seven read types.
        entry = root / "main.nx"
        entry.write_text((HERE / "all-tables.nx").read_text())
        run(compiler, "build", entry, sdk, "all", *flags, cwd=root)
        assert run("./all/naxus", cwd=root).splitlines() == ["10", "7", "11", "7", "3", "3", "5"]
        program = (HERE / "rows.nx").read_text()
        entry.write_text(program)
        run(compiler, "build", entry, sdk, "consumer", *flags, cwd=root)
        assert run("./consumer/naxus", cwd=root) == "ok\n"
        print(mode, "read/insert/update OK")
    setting = 'setUpdate_title(blank, "new")'
    for old, new, reason in [
        ("article.id", "article.missing", "unknown field"),
        ("id: 1,", 'id: "1",', "field type mismatch"),
        ("id: 1,", "", "missing or extra fields"),
        ('"body", 2)', '"body")', "no matching overload createInsert"),
        ('"body", 2)', '"body", "2")', "userId"),
        ("insert.slug", "insert.id", "unknown field"),
        ("update.title", "update.id", "unknown field"),
        ("setUpdate_title", "setUpdate_missing", "unresolved method"),
        ("setUpdate_title", "setUpdate_id", "unresolved method"),
        (setting, "clearUpdate_title(blank)", "unresolved method"),
        (setting, "setUpdate_title(blank, null)", "null"),
        (setting, "setUpdate_title(blank, 10)", "Int"),
        (setting, 'setUpdate_title(insert, "new")', "ArticleInsert"),
        (setting, 'setUpdate_title(other, "new")', "FavoriteUpdate"),
        ("setInsert_tags(insert, tags)", 'setInsert_tags(insert, "x")', "List:string"),
    ]:
        assert program.count(old) == 1, old
        entry.write_text(program.replace(old, new))
        error = run(compiler, "compile", entry, sdk / "packages", "bad.ll", cwd=root, status=1)
        assert "main.nx" in error and reason in error and not (root / "bad.ll").exists(), error
        print("rejected", new, error.splitlines()[-1])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    with TemporaryDirectory() as directory:
        test(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(directory).resolve())
