"""Private loopback demo only. The application never deploys its own schema."""
from contextlib import contextmanager
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import os
import shutil
import subprocess

from check_workspace import ROOT

COMPILER = ROOT.parent / "naxus/compiler"
SEED = """
CREATE ROLE rw_read LOGIN;
CREATE ROLE rw_auth LOGIN;
GRANT USAGE ON SCHEMA realworld TO rw_auth;
GRANT SELECT, INSERT ON realworld."User", realworld."Account" TO rw_auth;
GRANT SELECT, INSERT, DELETE ON realworld."RefreshToken" TO rw_auth;
GRANT SELECT, INSERT, DELETE ON realworld."SessionAccess" TO rw_auth;
-- PostgreSQL requires UPDATE on a column for FOR UPDATE SKIP LOCKED in prune.
GRANT UPDATE ("expiresAt") ON realworld."SessionAccess" TO rw_auth;
GRANT SELECT ON realworld."SessionAccess" TO writer, rw_read;
GRANT UPDATE ("createdAt") ON realworld."RefreshToken" TO rw_auth, writer;
GRANT SELECT (id, "userId", "expiresAt") ON realworld."RefreshToken" TO writer, rw_read;
GRANT USAGE ON SEQUENCE realworld."User_id_seq", realworld."Account_id_seq", realworld."RefreshToken_id_seq" TO rw_auth;
GRANT USAGE ON SCHEMA realworld TO writer, rw_read;
GRANT SELECT ON realworld."Article", realworld."Favorite", realworld."Follow" TO writer, rw_read;
GRANT SELECT (id, "publicId", username, bio, image) ON realworld."User" TO writer, rw_read;
GRANT SELECT (email) ON realworld."User" TO writer, rw_read;
GRANT UPDATE ("updatedAt", username, email, bio, image) ON realworld."User" TO writer;
GRANT SELECT ON realworld."Comment" TO writer, rw_read;
GRANT INSERT, DELETE ON realworld."Comment", realworld."Favorite", realworld."Follow" TO writer;
GRANT USAGE ON SEQUENCE realworld."Comment_id_seq" TO writer;
GRANT INSERT, UPDATE, DELETE ON realworld."Article" TO writer;
GRANT USAGE ON SEQUENCE realworld."Article_id_seq" TO writer;
GRANT SELECT, INSERT, UPDATE, DELETE ON realworld."IdempotencyRecord" TO writer;
SET TIME ZONE 'UTC';
INSERT INTO realworld."User" ("publicId","updatedAt",username,email,bio) VALUES
 ('fixture-writer-id',now(),'local_writer','writer@example.invalid','日本語'),
 ('fixture-peer-id',now(),'local_peer','peer@example.invalid',NULL);
INSERT INTO realworld."Account" ("userId","updatedAt",provider,sub,email)
 SELECT id,now(),'google','local-subject-0'||id,email FROM realworld."User";
INSERT INTO realworld."Article" (slug,title,description,body,tags,"userId")
 VALUES ('first','First','概要','本文',NULL,2);
"""

def prune_tool(sdk, root, profile):
    subprocess.run([sdk / "bin/naxus-compiler", "build", ROOT / "tools/prune/main.nx", sdk, root / "prune",
                    *(["--release"] if profile == "release" else [])], cwd=root, check=True)
    return root / "prune/naxus"


@contextmanager
def database(compiler=COMPILER):
    support = run_path(str(compiler / "scripts/bootstrap/test-pg-deployment.py"))
    sdk = Path(shutil.which("naxus")).resolve().parents[1]
    port = int(os.environ.get("RW_TEST_PGPORT", "53810"))
    if not 1 <= port <= 65535:
        raise ValueError("Invalid RW_TEST_PGPORT")
    with TemporaryDirectory() as tmp, support["cluster"](port) as (env, sql):
        support["setup"](sql)
        project = support["Project"](sdk, Path(tmp), env)
        support["privileges"](project)
        shutil.copytree(ROOT / "migrations", project.dir)
        project.run("deploy", contains=["applied initial", "applied replay", "applied sessions"])
        project.run("status")
        project.sql(SEED)
        # The server receives only dedicated application profiles.
        service = Path(tmp) / "application.conf"
        service.write_text("".join(
            f"[realworld_{name}]\nhost={env['PGHOST']}\nport={env['PGPORT']}\n"
            f"dbname={project.db}\nuser={role}\n"
            for name, role in [("reader", "rw_read"), ("writer", "writer"), ("auth", "rw_auth")]))
        yield project, dict(env, PGSERVICEFILE=str(service))
