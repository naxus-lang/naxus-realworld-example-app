"""M27.12. Run from the dedicated benchmark worktree. Report only loopback trial data."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess as sp
import time
from tempfile import TemporaryDirectory

from prepare import (PIN, angular, artifacts, check_inputs, copy_reference, diagnostic,
                     extract, naxus, verify, workspace)
from contracts import api, gate, records, ssr, state
from services import VARIANTS, stacks
from chrome import chrome, visit
from resources import node_startup, service_sample


def order(i):
    return VARIANTS if i%2 == 0 else VARIANTS[::-1]


def builds(fixed, source, emit, rounds):
    for i in range(-1, rounds):
        with TemporaryDirectory(dir=fixed.parent) as temp:
            root = Path(temp)
            copy_reference(fixed, root/"angular")
            workspace(root/"naxus", 19273)
            verify(source, root/"angular")
            for phase in ("new", "repeat"):
                for pos, name in enumerate(order(i)):
                    folder = root/name
                    job = angular if name == "angular" else naxus
                    start = time.perf_counter_ns()
                    job(folder)
                    elapsed = (time.perf_counter_ns()-start)/1e6
                    emit("build", phase, variant=name, i=i, pos=pos, ms=elapsed, files=artifacts(folder, name))
                    print("build", phase, i, name, round(elapsed), flush=True)
            verify(source, root/"angular")
            diagnostic(root/"angular")


def http(versions, emit, expected, rounds):
    writes = records(versions["naxus"])
    for i in range(-2, rounds):
        for (who, op), correct in expected.items():
            for pos, name in enumerate(order(i)):
                data = api(versions[name], who, op)
                assert data["digest"] == correct, (name, who, op)
                emit("api", who+"."+op, variant=name, i=i, pos=pos, **data)
    for s in versions.values():
        state(s)
    assert records(versions["naxus"]) == writes+2*(rounds+2)
    for i in range(-2, rounds//2):
        for lang in ("ja", "en"):
            for article in (False, True):
                for pos, name in enumerate(order(i)):
                    data = ssr(versions[name], lang, article, False)
                    assert data["markdown"] or name == "angular"
                    emit("ssr", lang+(".article" if article else ".home"), variant=name, i=i, pos=pos, **data)
    # Add rows only after finishing the original scenario, in both disposable DBs.
    for s in versions.values():
        s.sql("""INSERT INTO realworld."Article" (slug,title,body,tags,"userId")
              SELECT 'many-'||n,'Many '||n,'Text',ARRAY['tag1','tag2','tag3','日本語'],2
              FROM generate_series(9,1024) n; ANALYZE realworld."Article" """)
        assert s.sql('SELECT count(*) FROM realworld."Article"') == "1024"
    for i in range(-2, rounds):
        for pos, name in enumerate(order(i)):
            data = api(versions[name], "guest", "tags")
            assert data["digest"] == expected["guest", "tags"]
            emit("api", "guest.tags1024", variant=name, i=i, pos=pos, **data)


def browser_trials(versions, emit, rounds):
    writes = records(versions["naxus"])
    with chrome() as browser:
        for i in range(-1, rounds):
            for lang in ("ja", "en"):
                for member in (False, True):
                    for pos, name in enumerate(order(i)):
                        s = versions[name]
                        for cold in (True, False):
                            case = ".".join([lang, "owner" if member else "guest", "cold" if cold else "warm"])
                            data = visit(browser, s, lang, member, cold)
                            emit("browser", case, variant=name, i=i, pos=pos, **data)
                            if member:
                                state(s)
            print("browser", i, flush=True)
    assert records(versions["naxus"]) == writes+8*(rounds+1)


def resources(versions, emit, rounds):
    for i in range(-1, rounds):
        for mode, n in (("api", 6), ("ssr", 4)):
            for pos, name in enumerate(order(i)):
                data = service_sample(versions[name], mode, n)
                emit("resource", mode, i=i, pos=pos, variant=name, **data)
        emit("diagnostic", "node", i=i, ms=node_startup())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "gate", "build", "http", "browser", "resource", "sensitivity"))
    parser.add_argument("--fixed", required=True, type=Path)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=4)
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Assertions required")
    phase = args.phase
    source = args.source.resolve()
    fixed = args.fixed.resolve()
    assert 1 <= args.rounds <= {"http":20, "browser":4, "resource":6}.get(phase, 10)
    assert Path.cwd().name == "naxus-benchmarks"
    assert fixed.parent == Path.cwd().parent/"proof" and not (fixed/".git").exists()
    assert source != fixed and not fixed.is_relative_to(source)
    if phase != "prepare":
        assert (fixed/".benchmark-input").read_text() == PIN
    assert args.out.resolve().is_relative_to(Path.cwd()/"out/perf")
    sdk = Path(shutil.which("naxus")).resolve().parents[1]
    check_inputs(source, sdk)
    with args.out.open("x") as stream:
        def emit(kind, case, **kwargs):
            row = dict(kind=kind, case=case, stamp=time.time(), **kwargs)
            stream.write(json.dumps(row, separators=(",", ":"))+"\n")
            stream.flush()
        emit("start", phase, source=PIN, rounds=args.rounds, platform=platform.platform(),
             node=sp.check_output(["node", "-v"], text=True).strip(), python=platform.python_version(),
             postgres=sp.check_output(["pg_config", "--version"], text=True).strip(),
             load=os.getloadavg())
        try:
            if phase == "prepare":
                extract(source, fixed)
                angular(fixed)
                (fixed/'.benchmark-input').write_text(PIN)
            verify(source, fixed)
            emit("startup", "js-yaml", **diagnostic(fixed))
            if phase == "build":
                builds(fixed, source, emit, args.rounds)
            elif phase != "prepare":
                with stacks(fixed) as versions:
                    expected = gate(versions, emit)
                    print("verified", len(expected), "common operations", flush=True)
                    if phase == "http":
                        http(versions, emit, expected, args.rounds)
                    if phase in ("browser", "gate"):
                        browser_trials(versions, emit, args.rounds if phase == "browser" else 0)
                    if phase == "sensitivity":
                        from sensitivity import sensitivity
                        assert args.rounds == 6
                        sensitivity(versions, fixed, emit)
                    if phase == "resource":
                        resources(versions, emit, args.rounds)
                    for s in versions.values():
                        assert all(p.poll() is None for p in s.procs)
                        assert s.owner.request("/api/auth/check-session")["authenticated"]
                    emit("database", "writes", records=records(versions["naxus"]))
            verify(source, fixed)
            emit("end", phase, load=os.getloadavg())
        except Exception as e:
            emit("failure", phase, error=type(e).__name__)
            raise


if __name__ == "__main__":
    main()
