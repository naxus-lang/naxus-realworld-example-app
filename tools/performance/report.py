"""Validate complete AB/BA pairs. A lost round never becomes a zero or an unpaired mean."""
import argparse
from collections import Counter, defaultdict
import csv
from itertools import permutations, product
import json
import math
from pathlib import Path
from statistics import median

NAMES = ("angular", "naxus")
CONTRACTS = {f"{actor}.{op}" for actor in ("guest", "owner")
             for op in ("tags", "articles", "detail", "comments", "profile", "session")}
CONTRACTS.update(("owner.feed", "owner.add", "owner.remove"))
DIFFERENT = {"owner."+op for op in ("articles", "detail", "comments", "profile")}
VISITS = {".".join(keys) for keys in product(("ja", "en"), ("guest", "owner"), ("cold", "warm"))}
ROUTES = {".".join(keys) for keys in product(("ja", "en"), ("home", "article"))}
PLAN = dict(prepare=("prepare", 4), gate=("gate", 4), compile=("build", 4),
            http1=("http", 20), http2=("http", 20), resource=("resource", 6),
            chrome1=("browser", 4), chrome2=("browser", 4), chrome3=("browser", 4))


def stats(a, b):
    assert a and len(a) == len(b)
    both = {}
    for name, values in zip(NAMES, (a, b)):
        assert all(math.isfinite(x) and x >= 0 for x in values)
        xs = sorted(values)
        for suffix, x in [("min", xs[0]), ("p50", median(xs)), ("p95", xs[math.ceil(.95*len(xs))-1]), ("max", xs[-1])]:
            both[name+"_"+suffix] = x
    diffs = [y-x for x, y in zip(a, b)]
    return dict(n=len(a), **both, delta=median(b)-median(a),
                percent=100*(median(b)/median(a)-1) if median(a) else None,
                paired=median(diffs), negative=sum(x < 0 for x in diffs), positive=sum(x > 0 for x in diffs))


def validate_run(rows, phase, n):
    assert rows[0]["kind"] == "start" and rows[0]["rounds"] == n and rows[0]["case"] == phase
    assert rows[-1]["kind"] == "end" and rows[-1]["case"] == phase
    assert all(x["kind"] != "failure" for x in rows)
    assert all(x["stamp"] <= y["stamp"] for x, y in zip(rows, rows[1:]))
    assert sum(x["kind"] == "startup" for x in rows) == 1
    if phase not in ("prepare", "build"):
        checks = [x for x in rows if x["kind"] == "contract"]
        assert len(checks) == len(CONTRACTS) and {x["case"] for x in checks} == CONTRACTS
        for x in checks:
            assert x["match"] == (x["case"] not in DIFFERENT) == (x["angular"] == x["naxus"])
        for kind in ("first", "anonymous"):
            assert Counter((x["case"], x["variant"]) for x in rows if x["kind"] == kind) == Counter(product(ROUTES, NAMES))
        assert all(x["identical"] for x in rows if x["kind"] == "anonymous" and x["variant"] == "naxus")
        writes = 2+dict(http=2*(n+2), gate=8, browser=8*(n+1), resource=0, sensitivity=0)[phase]
        assert [x["records"] for x in rows if x["kind"] == "database"] == [writes]


def validate_rows(rows, phase, n):
    validate_run(rows, phase, n)
    cases = {}
    if phase == "http":
        cases["api"] = (CONTRACTS-DIFFERENT | {"guest.tags1024"}, range(-2, n))
        cases["ssr"] = (ROUTES, range(-2, n//2))
    if phase in ("browser", "gate"):
        cases["browser"] = (VISITS, range(-1, n if phase == "browser" else 0))
    if phase == "build":
        cases["build"] = ({"new", "repeat"}, range(-1, n))
    if phase == "resource":
        cases["resource"] = ({"api", "ssr"}, range(-1, n))
        assert [r["i"] for r in rows if r["kind"] == "diagnostic"] == list(range(-1, n))
    grouped = defaultdict(list)
    oracle = {x["case"]:x["angular"] for x in rows if x["kind"] == "contract" and x["match"]}
    for r in rows:
        k = r["kind"]
        if k == "diagnostic" or "i" not in r:
            continue
        assert k in cases and r["variant"] in NAMES
        grouped[k, r["case"], r["i"]].append(r)
        if k == "resource":
            assert r["operations"] == {"api":6, "ssr":4}[r["case"]] and r["samples"] >= 2
        if k == "api":
            assert r["digest"] == oracle[r["case"].replace("tags1024", "tags")]
        if k == "browser":
            assert not (r["outside"] or r["errors"] or r["pending"])
            assert all(c["status"] == 200 for c in r["calls"]+r["actions"])
            assert r["ready"] >= r["fcp"] > 0 and r["visible"]
            assert r["lang"] == r["case"].split(".")[0]
            assert (r["jsBytes"] > 0) == r["case"].endswith(".cold")
            if ".owner." in r["case"]:
                assert r["removeShown"] == (r["variant"] == "naxus")
                assert [c["method"] for c in r["actions"] if c["method"] != "GET"] == ["POST", "DELETE"]
        if k in ("browser", "ssr") and r["variant"] == "naxus":
            assert r["markdown"]
    assert set(grouped) == {(k, c, i) for k, (names, indices) in cases.items() for c in names for i in indices}
    for (_, _, i), pair in grouped.items():
        assert [r["pos"] for r in pair] == [0, 1]
        assert tuple(r["variant"] for r in pair) == (NAMES if i%2 == 0 else NAMES[::-1])
    return {k:sorted(pair, key=lambda x:x["variant"]) for k, pair in grouped.items() if k[2] >= 0}


def metrics(r):
    kind = r["kind"]
    if kind == "browser":
        out = {k:r[k] for k in ("fcp", "ready", "ttfb", "htmlEnd", "bodyBytes", "jsBytes", "jsDecoded",
                              "htmlBytes", "requests", "initial", "open", "back", "add") if k in r}
        auth = [c for c in r["calls"] if c["path"] == "/api/auth/check-session"]
        assert len(auth) == 1
        out.update(sessionStart=auth[0]["start"], sessionHeaders=auth[0]["headers"],
                   apiCalls=len(r["calls"]), ssrCalls=len(r["ssr"]))
        return out
    if kind == "resource":
        return {k:v for k, v in r.items() if k.endswith(("MiB", "Ms"))}
    return {k:r[k] for k in ("ms", "bytes") if k in r}


def write(path, rows):
    assert rows
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({k:round(v, 6) if isinstance(v, float) else v for k, v in row.items()})


def summarize(root, dest):
    data = defaultdict(list)
    counts = Counter()
    calls = Counter()
    builds = defaultdict(set)
    ledger = []
    diagnostics = []
    for name, (phase, n) in PLAN.items():
        rows = [json.loads(line) for line in (root/(name+".jsonl")).read_text().splitlines()]
        pairs = validate_rows(rows, phase, n)
        ledger.append(dict(batch=name, seconds=rows[-1]["stamp"]-rows[0]["stamp"], pairs=len(pairs),
                           lines=len(rows), phase=phase, start=rows[0]["stamp"], end=rows[-1]["stamp"]))
        for r in rows:
            if r["kind"] == "diagnostic" and r["i"] >= 0:
                diagnostics.append(r["ms"])
            if r["kind"] == "first" and r["case"].endswith(".article"):
                counts["first", r["case"], r["variant"], "markdown", r["markdown"]] += 1
        for (kind, case, i), pair in pairs.items():
            a, b = map(metrics, pair)
            assert a.keys() == b.keys()
            for k in a:
                data[kind, case, k].append((name, i, a[k], b[k]))
            for r in pair:
                variant = r["variant"]
                if kind == "build":
                    for f, h in r["files"].items():
                        builds[variant, f].add(h)
                if kind == "browser":
                    for field in ("removeShown", "reused", "markdown"):
                        if field in r:
                            counts[kind, case, variant, field, r[field]] += 1
                    for part in ("calls", "actions"):
                        for entry in r[part]:
                            calls[case, variant, part, entry["method"], entry["path"]] += 1
                    for path in r["ssr"]:
                        calls[case, variant, "ssr", "GET", path] += 1
                if kind == "ssr" and case.endswith(".article"):
                    counts[kind, case, variant, "markdown", r["markdown"]] += 1
    assert all(len(v) == 1 for (k, f), v in builds.items() if f.endswith((".mjs", ".js")))
    dest.mkdir(parents=True, exist_ok=True)
    tables = []
    order = []
    for (kind, case, k), values in sorted(data.items()):
        def aggregate(rows):
            return dict(kind=kind, case=case, metric=k, **stats([x[2] for x in rows], [x[3] for x in rows]))
        tables.append(aggregate(values))
        for batch in sorted({x[0] for x in values}):
            for first, variant in enumerate(NAMES):
                order.append(dict(batch=batch, first=variant, **aggregate([x for x in values if x[0] == batch and x[1]%2 == first])))
    write(dest/"stats.csv", tables)
    write(dest/"order.csv", order)
    write(dest/"ledger.csv", ledger)
    write(dest/"outcomes.csv", [dict(kind=k, case=c, variant=v, field=f, value=b, count=n)
                             for (k, c, v, f, b), n in sorted(counts.items())])
    write(dest/"calls.csv", [dict(case=c, variant=v, part=p, method=m, path=u, count=n)
                            for (c, v, p, m, u), n in sorted(calls.items())])
    print("complete pairs", sum(x["pairs"] for x in ledger), "metric rows", len(tables),
          "node startup ms", round(median(diagnostics), 3), "n", len(diagnostics))
    print("build outputs and digest counts", [(f, len(hashes)) for (_, f), hashes in builds.items()])


def timer_control(rows):
    validate_run(rows, "sensitivity", 6)
    assert sorted(r["case"] for r in rows if r["kind"] == "control" and r["source"] != r["adjusted"]) == ["en", "ja"]
    measured = [r for r in rows if r["kind"] == "sensitivity"]
    orders = list(permutations(("angular", "zero", "naxus")))
    assert [(r["i"], r["case"], r["pos"], r["variant"]) for r in measured] == [
        (i, lang, pos, v) for i in range(-1, 6) for lang in ("ja", "en") for pos, v in enumerate(orders[i])]
    for r in measured:
        assert r["lang"] == r["case"] and r["visible"] and r["jsBytes"] > 0
        assert r["ready"] >= r["fcp"] > 0 and not (r["outside"] or r["pending"] or r["errors"])
        assert all(c["status"] == 200 and c["method"] == "GET" for c in r["calls"]+r["actions"])
    table = []
    for lang in ("ja", "en"):
        triples = []
        for i in range(6):
            group = [r for r in measured if r["i"] == i and r["case"] == lang]
            triples.append({r["variant"]:r for r in group})
        for key in ("ttfb", "fcp", "ready", "open", "back"):
            for variant in ("angular", "zero", "naxus"):
                values = [group[variant][key] for group in triples]
                table.append(dict(lang=lang, metric=key, variant=variant, n=len(values), minimum=min(values),
                                  p50=median(values), maximum=max(values)))
    return table


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    summarize(args.root, args.dest)
    control = args.root/"timer.jsonl"
    write(args.dest/"timer.csv", timer_control([json.loads(line) for line in control.read_text().splitlines()]))
