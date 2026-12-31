"""M27.4.8. Real application, API, private PostgreSQL and browser checks."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import boundaries
from article_locks import ARTICLE, TICKET, WRITERS, PAUSE, RESUME, eventually, hold
from article_ui import browser
from article_outages import outages
from article_db import COMPILER, database, prune_tool
from check_create_article import DRAFT, POST, fetch, wire
from check_workspace import PROFILES, ROOT, build, copy_workspace
from auth_support import authenticated, issuer, Client

TEXT = dict(DRAFT, title="同じ記事 𠮷", tagList=["a,b", '"', "日本語", "a,b", "", "NULL", "a\\b"])


class Api:
    def __init__(self, port):
        self.port = port
        self.writer = Client(port).login()
        self.peer = Client(port).login("peer")
        self.headers = self.writer.headers(articles=True)

    def send(self, method, key=None, slug=None, version=None, data=None, *, who="writer", query="", raw=None):
        h = dict(self.headers)
        if who == "peer":
            h = self.peer.headers(articles=True)
        if who == "guest":
            h["Cookie"] = "; ".join(k+"="+v for k,v in self.writer.jar.items()
                                    if k in ("csrf-session-id","XSRF-TOKEN"))
        if who == "csrf":
            del h["X-Xsrf-Token"]
        if key is not None:
            h["Idempotency-Key"] = key
        if version is not None:
            h["Article-Version"] = str(version)
        if method in ("POST", "PUT"):
            h["Content-Type"] = "application/json"
            if raw is None:
                raw = wire({"article": TEXT if data is None else data})
        path = POST + ("/" + slug if slug else "") + query
        status, headers, body = fetch(self.port, method, path, raw, h)
        if status == 204:
            assert not body and not any(n.lower() in ("content-type", "transfer-encoding", "content-length") for n, _ in headers)
        return status, body

    def expect(self, status, *args, error=None, **kwargs):
        actual, data = self.send(*args, **kwargs)
        assert actual == status, (args, status, actual, data[:240])
        if data:
            result = json.loads(data)
            if error:
                assert result["errorCode"] == error, result
            return result

    def duplicate(self, name, path, data):
        c = HTTPConnection("127.0.0.1", self.port, timeout=6)
        try:
            c.putrequest("PUT", path)
            headers = dict(self.headers, **{"Content-Type": "application/json", "Content-Length": len(data),
                                          "Article-Version": "1", "Idempotency-Key": "duplicate"})
            for k, v in headers.items():
                c.putheader(k, v)
            c.putheader(name.lower(), "1")
            c.endheaders(data)
            assert c.getresponse().status == 400
        finally:
            c.close()


def ticket(key):
    return f""" FROM {TICKET} WHERE "requestKey"='{key}' """


def exercise(api, db, prune, env):
    ask, sql = api.expect, db.sql
    for key in (None, "", "a b", "a,b", "x"*129):
        ask(400, "POST", key)
    ask(401, "POST", "a", who="guest")
    ask(403, "POST", "a", who="csrf")
    ask(422, "POST", "a", data=dict(TEXT, title=""))
    ask(400, "POST", "a", raw=b'{"article":{"title":"x","title":"y"}}')
    assert sql('SELECT count(*) FROM '+TICKET) == "0"
    code, original = api.send("POST", "a")
    assert code == 201, (code, original)
    obj = json.loads(original)
    slug = obj["article"]["slug"]
    assert obj["version"] == 1 and set(obj) == {"article", "version"}
    item = obj["article"]
    assert set(item) == set(TEXT) | {"author","favorited","favoritesCount","createdAt","updatedAt","slug"}
    assert all(item[k] == v for k, v in TEXT.items())
    assert item["author"] == dict(username="local_writer", bio="日本語", image=None, following=False)
    assert ask(200, "GET", slug=slug) == obj
    reordered = json.dumps(dict(article=dict(reversed(list(TEXT.items()))), cookie="ignored"), indent=2).encode()
    assert api.send("POST", "a", raw=reordered) == (201, original)
    assert sql(f'SELECT count(*) FROM {ARTICLE} WHERE "userId"=1') == "1"
    assert sql('SELECT "responseBody"'+ticket("a")).encode() == original
    assert sql('''SELECT length("inputDigest"), "resultExpiresAt"-"createdAt", "keyExpiresAt"-"createdAt"'''
               + ticket("a")) == "64|1 day|7 days"
    ask(409, "POST", "a", data=dict(TEXT, body="other"), error="IDEMPOTENCY_CONFLICT")
    ask(422, "POST", "a", data=dict(TEXT, body=None))
    ask(401, "POST", "a", who="guest")
    second = ask(201, "POST", "b")["article"]["slug"]
    assert slug != second and sql(f'SELECT count(*) FROM {ARTICLE} WHERE "userId"=1') == "2"
    assert ask(200, "GET", query="?author=local_writer&limit=1&offset=2") == {"articlesCount": 2, "articles": []}
    assert ask(200, "GET", query="?tag=a%2Cb")["articlesCount"] == 2
    peer = ask(201, "POST", "a", who="peer")["article"]
    assert peer["author"]["username"] == "local_peer" and peer["slug"] != slug
    assert sql('SELECT count(*)'+ticket("a")) == "2"
    for name in ("Idempotency-Key", "Article-Version"):
        api.duplicate(name, POST+"/"+slug, wire({"article": {}}))
    for method in ("PUT", "DELETE"):
        for version in (None, "", "0", "-1", "+1", "01", "1.0", "2147483648", "1,2"):
            ask(400, method, "bad", slug, version)
        ask(400, method, None, slug, 1)
        ask(403, method, "bad", slug, 1, who="peer")
        ask(404, method, "bad", "missing", 1)
    assert sql('SELECT count(*)'+ticket("bad")) == "0"
    print("create 1 replay / 2 distinct, raw result, list, separate actor, key/version validation OK", flush=True)

    sql(f"""INSERT INTO realworld."Favorite" ("userId","articleId") SELECT 2,id FROM {ARTICLE} WHERE slug='{slug}'""")
    assert ask(200, "GET", query="?favorited=local_peer")["articlesCount"] == 1
    edit = ("PUT", "a", slug, 1, dict(description=None, body=""))
    changed = ask(200, *edit)
    assert changed["version"] == 2 and changed["article"]["description"] is None
    assert changed["article"]["tagList"] == TEXT["tagList"] and changed["article"]["favoritesCount"] == 1
    assert ask(200, "PUT", "a", slug, 1, dict(body="", description=None, tagList=["ignored"])) == changed
    for target, version, patch in [(slug, 1, dict(body="")), (slug, 2, edit[-1]), (second, 1, edit[-1])]:
        ask(409, "PUT", "a", target, version, patch, error="IDEMPOTENCY_CONFLICT")
    ask(409, "DELETE", "old", slug, 1, error="ARTICLE_VERSION_CONFLICT")
    ask(409, "PUT", "old", slug, 1, {}, error="ARTICLE_VERSION_CONFLICT")
    assert sql('SELECT count(*)'+ticket("old")) == "0"
    assert ask(200, "PUT", "edit", slug, 2, dict(title="新版"))["version"] == 3
    assert ask(200, *edit) == changed and api.send("POST", "a") == (201, original)
    sql(f"""UPDATE {ARTICLE} SET "userId"=2 WHERE slug='{slug}'""")
    ask(403, *edit)
    ask(403, "POST", "a")
    sql(f"""UPDATE {ARTICLE} SET "userId"=1 WHERE slug='{slug}'""")
    for _ in range(2):
        ask(204, "DELETE", "a", slug, 3)
    ask(409, "DELETE", "a", second, 3, error="IDEMPOTENCY_CONFLICT")
    ask(409, "DELETE", "a", slug, 2, error="IDEMPOTENCY_CONFLICT")
    ask(404, "DELETE", "new", slug, 3)
    ask(404, "POST", "a")
    ask(404, *edit)
    assert sql('SELECT count(*) FROM realworld."Favorite"') == "0"
    assert sql('SELECT "responseBody" IS NULL'+ticket("a")+"AND operation='article.delete'") == "t"
    print("partial update, 409, ownership recheck, original replay before version, delete replay and cascade OK", flush=True)

    no_tags = {k:v for k,v in TEXT.items() if k != "tagList"}
    assert ask(201, "POST", "absent", data=no_tags)["article"]["tagList"] == []
    ask(409, "POST", "absent", data=dict(no_tags, tagList=None), error="IDEMPOTENCY_CONFLICT")
    for bad in ("", "null", 0, {}, [None]):
        ask(422, "POST", "invalid-tags", data=dict(no_tags, tagList=bad))
    for field in ("title", "description", "body"):
        missing = dict(no_tags, tagList=None)
        del missing[field]
        ask(422, "POST", "invalid-tags", data=missing)
        for value in ("", None):
            ask(422, "POST", "invalid-tags", data=dict(no_tags, tagList=None, **{field: value}))
    raw = wire({"article": dict(no_tags, tagList=None)})
    escaped = raw.replace(b'"tagList"', br'"tag\u004cist"')
    assert escaped != raw
    ask(400, "POST", "invalid-tags", raw=escaped.replace(
        br'"tag\u004cist"', br'"tagList":null,"tag\u004cist"'))
    assert sql('SELECT count(*)'+ticket("invalid-tags")) == "0"
    created = ask(201, "POST", "null", data=dict(no_tags, tagList=None))
    assert created["article"]["tagList"] == []
    assert ask(201, "POST", "null", raw=escaped) == created
    ask(409, "POST", "null", data=no_tags, error="IDEMPOTENCY_CONFLICT")
    sql(f"""UPDATE {TICKET} SET "resultExpiresAt"=clock_timestamp() AT TIME ZONE 'UTC' WHERE "requestKey" IN ('b','null')""")
    ask(409, "POST", "b", error="RESULT_EXPIRED")
    assert sql('SELECT "responseBody" IS NULL'+ticket("b")) == 't'
    assert sql('SELECT "responseBody" IS NULL'+ticket("null")) == 'f'
    subprocess.run([prune], env=env, check=True)
    assert sql('SELECT "responseBody" IS NULL'+ticket("null")) == 't'
    sql(f"""UPDATE {TICKET} SET "keyExpiresAt"=clock_timestamp() AT TIME ZONE 'UTC' WHERE "requestKey" IN ('b','null')""")
    assert ask(201, "POST", "b")["article"]["slug"] != second
    subprocess.run([prune], env=env, check=True)
    assert sql('SELECT count(*)'+ticket("null")) == '0'
    assert sql('SELECT count(*)'+ticket("b")) == '1'
    assert not any(secret in sql('SELECT * FROM '+TICKET) for secret in
                   ("fixture-xsrf", "fixture-session", "fixture-writer", "ignored", "@example.invalid"))
    for value in ("ARRAY['a',NULL]", "ARRAY[['a'],['b']]"):
        sql(f"""UPDATE {ARTICLE} SET tags={value} WHERE slug='{second}'""")
        ask(503, "GET", slug=second)
        ask(503, "GET", query="?author=local_writer")
        ask(503, "PUT", "invalid-array", second, 1, {"title":"invalid"})
        assert sql('SELECT count(*)'+ticket("invalid-array")) == "0"
        assert sql(f"""SELECT version,title FROM {ARTICLE} WHERE slug='{second}'""") == "1|" + TEXT["title"]
    sql(f"""UPDATE {ARTICLE} SET tags=NULL WHERE slug='{second}'""")
    assert ask(200,"GET",slug=second)["article"]["tagList"] == []
    print("invalid text arrays abort before publication, no article or key change OK", flush=True)
    print("missing/null, 24h refusal + lazy and scheduled erasure, 7d reuse + deletion, redaction OK", flush=True)


def races(api, db):
    # Pause the leader after both writes but before publication. Observe the
    # two independent backend pids and wait for the follower, never guess by sleep.
    sql = db.sql
    sql(PAUSE)
    with ThreadPoolExecutor(2) as pool:
        def pair(first, follow, abort=False):
            with hold(db):
                a = pool.submit(api.send, *first)
                pid = eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event='advisory'"))
                b = pool.submit(api.send, *follow)
                other = eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event<>'advisory'"))
                assert pid != other and not b.done()
                if abort:
                    assert sql("SELECT pg_terminate_backend("+pid+")") == "t"
                    assert a.result()[0] == 503
                    eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event='advisory'") == other)
            return a.result(), b.result()

        for test in ("same","rollback","different"):
            before = int(sql("SELECT count(*) FROM "+ARTICLE))
            first = ("POST", test)
            other = first if test != "different" else ("POST", test, None, None, dict(TEXT, body="changed"))
            a,b = pair(first,other,test=="rollback")
            assert int(sql("SELECT count(*) FROM "+ARTICLE)) == before + 1
            assert sql('SELECT count(*)'+ticket(test)) == '1'
            if test == "same":
                assert a == b and a[0] == 201
            elif test == "rollback":
                assert b[0] == 201 and api.send(*first) == b
            else:
                assert a[0] == 201 and b[0] == 409
        for test, method in (("edit-race","PUT"), ("delete-race","DELETE")):
            slug = api.expect(201,"POST","start-"+test)["article"]["slug"]
            first = ("PUT", test, slug, 1, {"title":"winner"})
            a,b = pair(first, (method, "loser-"+test, slug, 1))
            assert a[0] == 200 and b[0] == 409
            assert sql('SELECT count(*)'+ticket("loser-"+test)) == "0"
            assert api.expect(200,"GET",slug=slug)["article"]["title"] == "winner"
        delete = ("DELETE","winner-delete",slug,2)
        a,b = pair(delete,("PUT","gone",slug,2,{"body":"other"}))
        assert a[0] == 204 and b[0] == 404 and api.send(*delete) == a
        with hold(db):
            # Disconnect the HTTP peer while the driver is waiting for a
            # statement, then let the worker observe it before COMMIT.
            conn = HTTPConnection("127.0.0.1", api.port, timeout=6)
            conn.request("POST",POST,wire({"article": TEXT}),dict(api.headers, **{
                "Content-Type":"application/json","Idempotency-Key":"peer-gone"}))
            eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event='advisory'"))
            conn.close()
        eventually(lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='rw_writer' AND state<>'idle'")=="0")
        assert sql("SELECT count(*)"+ticket("peer-gone"))=="0"
        api.expect(201,"POST","peer-gone")
        with hold(db):
            # The real request deadline is shorter than the HTTP read timeout.
            api.expect(503,"POST","timeout",error="RESULT_UNKNOWN")
        assert sql("SELECT count(*)"+ticket("timeout"))=="0"
        api.expect(201,"POST","timeout")
        print("HTTP peer loss before COMMIT and transaction timeout released both writes, explicit recovery OK",flush=True)
    sql(RESUME)
    print("two blocked connections: same and different inputs, leader rollback, edit/edit, edit/delete, delete/edit OK", flush=True)


def workers(root, compiler, count):
    if count == 4:
        return
    folder = root / "apps/server"
    source = (compiler / "examples/web/http-config.nx").read_text()
    assert source.count("limits(4,") == 1
    (folder / "http-config.nx").write_text(source.replace("limits(4,", f"limits({count},"))
    main = folder / "main.nx"
    app = main.read_text()
    assert app.count("private server: HttpServer)") == app.count("return this.server.listen(") == 1
    main.write_text('import { HttpConfig } from "./http-config.nx";\n' + app.replace(
        "private server: HttpServer)", "private server: HttpServer, private config: HttpConfig)").replace(
        "return this.server.listen(", "this.config.configure();\n    return this.server.listen("))


def run(profile, count, args):
    with TemporaryDirectory() as tmp, database(args.compiler) as (db, env), issuer(browser=not args.native_only) as keys, ExitStack() as clients:
        root = Path(tmp)
        copy_workspace(root, fixture=False)
        workers(root,args.compiler,count)
        prune = prune_tool(db.sdk, root, profile)
        print(profile, count, "workers", flush=True)
        try:
            with authenticated(root, profile, env, keys) as port:
                api = Api(port)
                exercise(api, db, prune, env)
                races(api, db)
                page = None
                if not args.native_only and (count == 4 or args.quick):
                    page = clients.enter_context(browser(root, profile, api, db, args, keys))
                original = api.send("POST","restart")
                assert original[0] == 201
            with authenticated(root, profile, env, keys) as port:
                assert Api(port).send("POST","restart") == original
            print("same result after server restart OK", flush=True)
            outages(root, profile, db, env, Api, page, keys)
        except Exception:
            print("Article verification failed. Database diagnostics withheld.", flush=True)
            raise


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=COMPILER)
    parser.add_argument("--chrome", default=os.environ.get("CHROME","/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--native-only",action="store_true")
    parser.add_argument("--screenshots", type=Path, help="new folder for Release browser evidence")
    parser.add_argument("--quick",action="store_true")
    options = parser.parse_args()
    boundaries.check(ROOT)
    for profile in PROFILES:
        for count in (1,4):
            run(profile,count,options)
            if options.quick:
                sys.exit(0)
