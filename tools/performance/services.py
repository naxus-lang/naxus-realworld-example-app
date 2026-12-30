"""Two loopback stacks, one socket-only PostgreSQL cluster, independent databases."""
from contextlib import contextmanager, ExitStack
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Thread
from types import SimpleNamespace
from urllib.parse import quote
import gzip
import os
import re
import shutil
import secrets
import socket
import subprocess as sp
import time

from prepare import APP, HERE, adapt, naxus, workspace
from article_db import database, SEED
from auth_support import Client, call, issuer, keypair
from identity.gateway import PrivateServer, serve
from cryptography.hazmat.primitives import serialization as pem
from tags_server import Gateway, gateway

SEED_ROWS = """
UPDATE realworld."User" SET "createdAt"='2026-01-01',"updatedAt"='2026-01-01';
UPDATE realworld."Article" SET body='**detail**', tags=ARRAY['tag1','日本語'],
 "createdAt"='2026-02-01',"updatedAt"='2026-02-01' WHERE slug='first';
INSERT INTO realworld."Article" (slug,title,description,body,tags,"userId","createdAt","updatedAt")
 SELECT 'entry-'||n,'Entry '||n,'概要 '||n,'Text '||n,ARRAY['tag'||(1+n%3)],2,
 '2026-02-01'::timestamp-n*interval '1 day','2026-02-01'::timestamp-n*interval '1 day'
 FROM generate_series(2,8) n;
INSERT INTO realworld."Comment" ("publicId","createdAt","updatedAt","articleId","userId",body)
 VALUES ('comment-fixture','2026-03-01','2026-03-01',1,2,'sample comment');
INSERT INTO realworld."Favorite" ("userId","articleId") VALUES (2,1),(1,2);
INSERT INTO realworld."Follow" ("followerId","followingId") VALUES (1,2);
ANALYZE;
"""
CHECK = "/api/auth/check-session"
VARIANTS = ("angular", "naxus")


def reference_db(db, fixed):
    def sql(stmt):
        return db.sql(stmt, db="postgres")
    assert sql("show listen_addresses") == ""
    sql("CREATE SCHEMA realworld; ALTER DATABASE postgres SET search_path=realworld,public")
    sql(next((fixed / "packages/database/prisma/migrations").glob("*/migration.sql")).read_text())
    sql('INSERT INTO realworld."User"' + SEED.split('INSERT INTO realworld."User"')[1])
    sql(SEED_ROWS)
    sql("""CREATE ROLE fixture_app LOGIN;
        GRANT USAGE ON SCHEMA realworld TO fixture_app;
        GRANT SELECT ON ALL TABLES IN SCHEMA realworld TO fixture_app;
        GRANT INSERT, DELETE ON realworld."Favorite" TO fixture_app""")
    return sql


@contextmanager
def node(cwd, entry, **options):
    ready = Queue()
    env = dict(PATH=os.environ["PATH"], HOME=str(cwd), NODE_ENV="production",
               NG_ALLOWED_HOSTS="localhost", **options)
    proc = sp.Popen(["node", "--require", HERE / "site.cjs", entry], cwd=cwd,
                    env=env, stdout=sp.PIPE, stderr=sp.STDOUT)
    reads = []

    def drain():
        for line in proc.stdout:
            if re.fullmatch(rb"private-ready [0-9]+\n", line):
                ready.put(int(line.split()[1]))
            elif re.fullmatch(rb"private-read /api/[a-z0-9/_-]+\n", line):
                reads.append(line.split()[1].decode())
        ready.put(None)
    thread = Thread(target=drain, daemon=True)
    thread.start()
    try:
        port = ready.get(timeout=25)
        if not port:
            raise RuntimeError("Startup failed in " + cwd.name)
        yield SimpleNamespace(port=port, proc=proc, reads=reads)
    finally:
        proc.terminate()
        proc.wait(8)
        thread.join(3)


class Observe(Gateway):
    def observe_initial(self, paths):
        self.server.reads.extend(paths)


class Delivery(BaseHTTPRequestHandler):
    """Use the same origin, cache policy, gzip level and HTTP version on both sides."""
    def log_message(self, *args):
        pass

    def forward(self):
        s = self.server.stack
        path = self.path.split("?")[0]
        api = path.startswith("/api/")
        if not (api or re.fullmatch(r"/(en|ja)(/[-.a-zA-Z0-9_/]*)?", path)) or ".." in path:
            self.send_response(204)
            self.end_headers()
            return
        if api and not re.fullmatch(r"/api/(articles(/[-a-z0-9]+(/(favorite|comments))?)?|tags|profiles/local_peer|auth/(check-session|me)|user)", path):
            return self.send_error(404)
        if self.command != "GET" and (path != "/api/articles/first/favorite" or
                                        self.headers.get("Origin") != s.origin):
            return self.send_error(403)
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 <= length <= 1024 or "Transfer-Encoding" in self.headers:
            return self.send_error(400)
        headers = {"Host":"localhost", "Accept-Encoding":"identity", "Accept":self.headers.get("Accept", "*/*")}
        if api:
            for key in ("Cookie", "Origin", "X-Xsrf-Token", "Idempotency-Key", "Content-Type"):
                if key in self.headers:
                    headers[key] = self.headers[key]
        status, fields, data = call(s.api if api else s.ui, self.command, self.path, headers,
                                    self.rfile.read(length) if length else None)
        mime = next((v for k, v in fields if k.lower() == "content-type"), "application/octet-stream")
        if mime.startswith("text/html"):
            s.markup = b"<strong>detail</strong>" in data
            assert not any(v and v.encode() in data for v in s.owner.jar.values())
            data = re.sub(rb'<link[^>]*rel="preconnect"[^>]*>', b'', data)
        # Separate timer diagnostic, never enabled for the paired comparison.
        if path in getattr(s, "control", {}):
            original, modified = s.control[path]
            assert original == data
            data = modified
            s.substitutions += 1
        static = path.endswith((".js", ".mjs", ".css", ".woff2"))
        compressed = "gzip" in self.headers.get("Accept-Encoding", "") and bool(data)
        if compressed:
            data = gzip.compress(data, compresslevel=6, mtime=0)
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline' 'unsafe-eval'; style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'self'")
        self.send_header("Cache-Control", "private, max-age=3600" if static else "no-store")
        if api:
            for key, value in fields:
                if key.lower() == "set-cookie":
                    self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)
    do_GET = do_POST = do_DELETE = forward


@contextmanager
def deliver(s):
    with PrivateServer(("127.0.0.1", 0), Delivery) as srv:
        srv.stack = s
        s.port = srv.server_port
        s.origin = f"http://127.0.0.1:{s.port}"
        thread = Thread(target=srv.serve_forever, args=(.05,))
        thread.start()
        try:
            yield
        finally:
            srv.shutdown()
            thread.join()


@contextmanager
def stacks(fixed):
    with ExitStack() as stack:
        enter = stack.enter_context
        root = Path(enter(TemporaryDirectory())) / "source"
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
            workspace(root)
            naxus(root)
            out = root / ".naxus/out/client/release"
            (out / "main.mjs").write_bytes((out / "ja/main.mjs").read_bytes())
        db, env = enter(database())
        assert db.sql("show listen_addresses") == "" and env["PGHOST"].startswith("/")
        db.sql(SEED_ROWS)
        sql = reference_db(db, fixed)
        bridge = secrets.token_hex(32)
        native = sp.Popen([root / ".naxus/out/server/release/server", "--port", str(port)], cwd=root,
                          env=dict(env, REALWORLD_BRIDGE=bridge), stdout=sp.DEVNULL, stderr=sp.DEVNULL)
        stack.callback(native.wait, timeout=10)
        stack.callback(native.terminate)
        for _ in range(200):
            assert native.poll() is None
            try:
                call(port, "GET", "/ready")
                break
            except ConnectionRefusedError:
                time.sleep(.025)
        else:
            raise TimeoutError("Native did not listen on the reserved port")
        keys = enter(issuer())
        api = enter(serve(port, bridge, keys))
        web = enter(gateway(root, "release", api, Observe))
        web.reads = []
        nx = SimpleNamespace(name="naxus", sql=db.sql, api=api, ui=web.server_port,
                             reads=web.reads, procs=[native])
        enter(deliver(nx))
        keys.oauth.provider.origin = nx.origin
        nx.owner = Client(api).login()
        key = keypair()
        adapt(fixed)
        url = "postgresql://fixture_app@localhost:"+env["PGPORT"]+"/postgres?host="+quote(env["PGHOST"], safe="")
        nest = enter(node(fixed / "apps/server", "dist/loopback.js", DATABASE_URL=url,
                          CSRF_SECRET=secrets.token_hex(24),
                          JWT_PRIVATE_KEY=key.private_bytes(pem.Encoding.PEM, pem.PrivateFormat.PKCS8,
                                                          pem.NoEncryption()).decode(),
                          JWT_PUBLIC_KEY=key.public_key().public_bytes(pem.Encoding.PEM,
                                             pem.PublicFormat.SubjectPublicKeyInfo).decode()))
        # The fixed server injects analytics into its CSR files at startup.
        # Preserve the original build, and keep all external traffic blocked.
        client = fixed / "apps/client"
        copy = Path(enter(TemporaryDirectory(dir=client / "dist")))
        shutil.copytree(client / "dist/local", copy / "local")
        ngweb = enter(node(client, copy / "local/server/server.mjs", LOCAL_API=str(nest.port)))
        ng = SimpleNamespace(name="angular", sql=sql, api=nest.port, ui=ngweb.port,
                             reads=ngweb.reads, procs=[nest.proc, ngweb.proc])
        enter(deliver(ng))
        ng.owner = Client(ng.api)
        ng.owner.request(CHECK)
        # PostgreSQL creates an ephemeral fixture in the isolated reference DB.
        # Nest itself authenticates the session and issues the access cookie.
        ng.owner.jar["refresh-token"] = sql("""INSERT INTO realworld."RefreshToken" (token,"userId","expiresAt")
            VALUES (gen_random_uuid()::text,1,now()+interval '1 day') RETURNING token""")
        ng.owner.request("/api/auth/refresh", data={})
        for s in (ng, nx):
            s.guest = Client(s.api)
            assert not s.guest.request(CHECK)["authenticated"]
            assert s.owner.request(CHECK)["authenticated"]
            assert "access-token" in s.owner.jar
            assert s.sql('SELECT count(*) FROM realworld."RefreshToken" WHERE "userId"=1 AND "expiresAt">now()') == "1"
        ng.all_procs = nx.all_procs = ng.procs + nx.procs
        yield {"angular":ng, "naxus":nx}
