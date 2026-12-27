"""Run the private server against both approved migrations and an isolated issuer."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from api_matrix import matrix
from api_parity import contracts
from api_outages import cut_comments, lost_results
from api_replay import validate, visibility, replay, deadlines, races
from article_db import COMPILER, database
from auth_support import authenticated, issuer
from check_article_replay import workers
from check_workspace import PROFILES, build, copy_workspace, ROOT
import boundaries


def run(profile, count):
    print(profile, count, "workers", flush=True)
    with TemporaryDirectory() as tmp, database() as (db, env), issuer() as keys:
        root = Path(tmp)
        copy_workspace(root, fixture=False)
        workers(root, COMPILER, count)
        build(root, "client", profile)
        with authenticated(root, profile, env, keys) as (port, _):
            matrix(port, keys, db.sql)
            validate(port, db.sql)
            visibility(port, db.sql)
            replay(port, db.sql)
            deadlines(port, db.sql)
            contracts(port, keys, db.sql)
            races(port, db)
            lost_results(root, profile, port, keys, db.sql)
        cut_comments(root, profile, db, env, keys)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    boundaries.check(ROOT)
    for profile in PROFILES:
        for count in (1, 4):
            run(profile, count)
            if args.quick:
                raise SystemExit
