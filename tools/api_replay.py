"""Additional service tests. The fixture is private and uses only synthetic accounts."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json

from api_matrix import (ART, COMMENTS, FAVORITE, FOLLOW, PROFILE, SETTINGS, SLUG, TEXT, PATCH,
                        OPERATIONS, send, seed, shape, ME)
from article_locks import PAUSE, RESUME, WRITERS, eventually, hold
from auth_support import Client
from check_identity import clone

TICKET = 'realworld."IdempotencyRecord"'


def validate(port, sql):
    writer = Client(port).login()
    peer = Client(port).login("peer")
    for method, url, data, status, _ in OPERATIONS[2:9]:
        for key in (None, "", "a,b", "a b", "x"*129):
            send(writer, 400, method, url, data, key)
        send(writer, 403, method, url, data, "csrf", csrf=False)
        for suffix in ("?expectedActor=fixture-peer-id", "?expectedActor=x&expectedActor=x"):
            send(writer, 403, method, url+suffix, data, "wrong")
        send(writer, 413, method, url, key="large", raw=b"x"*102401)
    for raw in (b'{', b'{"comment":{"body":"x","body":"y"}}'):
        send(writer, 400, "POST", COMMENTS, raw=raw, key="json")
    for payload in ({}, {"comment": None}, {"comment": {}}, {"comment":{"body":""}}, {"comment":{"body":42}}):
        send(writer, 422, "POST", COMMENTS, payload, "invalid", error="VALIDATION_ERROR")
    for name in ("bad", "0", "-1", "01", "2147483648"):
        send(writer, 400, "DELETE", COMMENTS+"/"+name, key="invalid")
    for patch in [{"email": v} for v in (None, "", "a@", "a@b", "a..b@c.de", "@a.de", "a@b-.org", "a@.com",
                                           "a b@b.de", "x@y@a.com", "x@a.12", 1)] + [
            {"username": "ab"}, {"username": None}, {"username": 0}, {"bio": []}, {"image": {}}, {"password": 1}]:
        send(writer, 422, "PUT", SETTINGS, {"user": patch}, "invalid", error="VALIDATION_ERROR")
    send(writer, 400, "PUT", SETTINGS, key="json", raw=b'{"user":{"bio":null,"bio":"x"}}')
    for field, value in [("username","local_peer"), ("email","peer@example.invalid")]:
        send(writer, 409, "PUT", SETTINGS, {"user":{field:value}}, "conflict", error=field.upper()+"_ALREADY_EXISTS")
    for method in ("POST", "DELETE"):
        for url in (FAVORITE, FOLLOW):
            send(writer, 400, method, url, raw=b"[", key="json")
        send(writer, 404, method, "/api/profiles/nobody/follow", key="gone", error="USER_NOT_FOUND")
        send(writer, 404, method, ART+"/absent/favorite", key="gone", error="ARTICLE_NOT_FOUND")
    send(writer, 404, "GET", "/api/profiles/nobody", error="USER_NOT_FOUND")
    send(writer, 404, "POST", ART+"/absent/comments", TEXT, "gone", error="ARTICLE_NOT_FOUND")
    send(writer, 404, "DELETE", ART+"/absent/comments/1", key="gone", error="COMMENT_NOT_FOUND")
    send(peer, 404, "DELETE", ART+"/absent/comments/1", key="gone", error="COMMENT_NOT_FOUND")
    assert send(writer, 200, "GET", ART+"/absent/comments") == {"comments":[]}
    send(writer, 404, "GET", ART+"/absent/edit", error="ARTICLE_NOT_FOUND")
    for query in ("?offset=-1", "?limit=0", "?limit=1&limit=2", "?limit=1.001"):
        send(writer, 422, "GET", ART+"/feed"+query, error="VALIDATION_ERROR")
    assert sql("SELECT count(*) FROM "+TICKET) == "0"
    sql("TRUNCATE realworld.actions")
    current = send(writer, 200, "GET", SETTINGS)
    for body in ({"user":{}}, {"user":{"password":"discard-marker"}}):
        assert send(writer, 200, "PUT", SETTINGS, body, "empty") == current
    assert sql("SELECT count(*) FROM realworld.actions") == "0"
    assert sql(f"SELECT count(*) FROM {TICKET}") == "1"
    print("empty patch saved once, zero User updates OK")
    print("invalid bodies, keys, actor bindings, unique conflicts, CSRF, wrong parent, missing targets: zero reservations OK")


def visibility(port, sql):
    writer = Client(port).login()
    peer = Client(port).login("peer")
    guest = Client(port)
    guest.request("/api/auth/check-session")
    old = clone(writer)
    add = send(writer, 200, "POST", FAVORITE, {}, "join")
    follow = send(writer, 200, "POST", FOLLOW, {}, "join")
    assert add["article"]["favoritesCount"] == 1 and add["article"]["favorited"]
    assert follow["profile"]["following"]
    for method, url, data in [("POST", FAVORITE, {}), ("POST", FOLLOW, {})]:
        send(writer, 200, method, url, data, "again")
    assert sql('SELECT count(*) FROM realworld."Favorite"') == sql('SELECT count(*) FROM realworld."Follow"') == "1"
    for c in (guest, writer, peer):
        yes = c is writer
        for path in (ART, ART+"?favorited=local_writer", SLUG):
            result = send(c, 200, "GET", path)
            article = result["article"] if path == SLUG else result["articles"][0]
            assert article["favoritesCount"] == 1 and article["favorited"] == yes
            assert article["author"]["following"] == yes
        assert send(c, 200, "GET", COMMENTS)["comments"][0]["author"]["following"] == yes
        assert send(c, 200, "GET", PROFILE)["profile"]["following"] == yes
    assert send(writer, 200, "GET", ART+"/feed?limit=1&offset=1&tag=other") == {"articlesCount":1,"articles":[]}
    assert send(peer, 200, "GET", ART+"/feed") == {"articlesCount":0,"articles":[]}
    writer.login("peer")
    for url in (FAVORITE, FOLLOW):
        send(writer, 403, "POST", url+"?expectedActor=fixture-writer-id", {}, "join")
        send(old, 401, "POST", url, {}, "join")
    assert not send(old, 200, "GET", SLUG)["article"]["favorited"]
    writer.login()
    for method, url in (("DELETE", FAVORITE), ("DELETE", FOLLOW)):
        send(writer, 200, method, url, key="join")
        send(writer, 200, method, url, key="again")
    assert send(writer, 200, "POST", FAVORITE, key="join") == add
    assert send(writer, 200, "POST", FOLLOW, key="join") == follow
    assert not send(writer, 200, "GET", PROFILE)["profile"]["following"]
    assert send(writer, 200, "GET", SLUG)["article"]["favoritesCount"] == 0
    send(writer, 409, "POST", ART+"/other/favorite", key="join", error="IDEMPOTENCY_CONFLICT")
    send(writer, 409, "POST", "/api/profiles/other/follow", key="join", error="IDEMPOTENCY_CONFLICT")
    print("current viewer vs total, page count, switch, repeated set/unset and initial response after inverse change OK")


def replay(port, sql):
    writer = Client(port).login()
    peer = Client(port).login("peer")
    first = send(writer, 200, "POST", COMMENTS, TEXT, "comment")
    comment = first["comment"]["id"]
    assert send(writer, 200, "POST", COMMENTS, dict(TEXT, unknown="discard-marker"), "comment") == first
    send(writer, 409, "POST", COMMENTS, {"comment":{"body":"different"}}, "comment", error="IDEMPOTENCY_CONFLICT")
    second = send(writer, 200, "POST", COMMENTS, TEXT, "second")["comment"]["id"]
    assert second != comment
    assert [x["id"] for x in send(writer, 200, "GET", COMMENTS)["comments"]] == [second,comment,1]
    patch = {"user":{"username":"new_writer", "email":"new+1@example.invalid", "bio":None, "password":"discard-marker"}}
    original = send(writer, 200, "PUT", SETTINGS, patch, "patch")
    assert original["user"] == dict(email="new+1@example.invalid",username="new_writer",image=None,bio=None)
    assert writer.request(ME)["username"] == "new_writer"
    assert send(writer, 200, "POST", COMMENTS, TEXT, "comment") == first
    send(peer, 200, "PUT", SETTINGS, {"user":{"username":"local_writer"}}, "peer-name")
    send(peer, 403, "POST", COMMENTS+"?expectedActor=fixture-writer-id", TEXT, "comment")
    assert send(peer, 200, "POST", COMMENTS, TEXT, "comment")["comment"]["id"] != comment
    for method in ("POST","DELETE"):
        send(writer, 404, method, FOLLOW, key="join", error="USER_NOT_FOUND")
    send(writer, 200, "PUT", SETTINGS, {"user":{"username":"local_peer","bio":"later"}}, "new-name")
    send(writer, 404, "POST", FOLLOW, key="join", error="USER_NOT_FOUND")
    assert send(writer, 200, "PUT", SETTINGS, {"user":dict(reversed(list(patch["user"].items())[:-1]))}, "patch") == original
    assert send(writer, 200, "GET", SETTINGS)["user"]["bio"] == "later"
    for different in [dict(patch["user"],bio=""),{k:v for k,v in patch["user"].items() if k!="bio"}]:
        send(writer, 409, "PUT", SETTINGS, {"user":different}, "patch", error="IDEMPOTENCY_CONFLICT")
    sql(f'''UPDATE realworld."Comment" SET "userId"=2 WHERE id={comment}''')
    send(writer, 403, "POST", COMMENTS, TEXT, "comment", error="FORBIDDEN")
    sql(f'''UPDATE realworld."Comment" SET "userId"=1 WHERE id={comment}''')
    path = COMMENTS+"/"+str(comment)
    send(writer, 204, "DELETE", path, key="delete")
    send(writer, 204, "DELETE", path, key="delete")
    send(writer, 409, "DELETE", COMMENTS+"/"+str(second), key="delete", error="IDEMPOTENCY_CONFLICT")
    send(writer, 404, "POST", COMMENTS, TEXT, "comment", error="COMMENT_NOT_FOUND")
    rows = sql(f'''SELECT "responseBody" FROM {TICKET} WHERE "responseBody" IS NOT NULL''').splitlines()
    for row in rows:
        assert "discard-marker" not in row
        shape(json.loads(row))
    assert sql(f'''SELECT count(*) FROM {TICKET} WHERE length("inputDigest")<>64 OR "responseVersion"<>1
        OR ("httpStatus"=204)<>("responseBody" IS NULL) OR "resultKind" NOT IN ('deleted','comment','user','article','profile')''') == "0"
    sql('''DELETE FROM realworld."Article" WHERE slug='first' ''')
    send(writer, 404, "POST", FAVORITE, key="join", error="ARTICLE_NOT_FOUND")
    send(writer, 404, "POST", COMMENTS, TEXT, "second", error="ARTICLE_NOT_FOUND")
    sql('''UPDATE realworld."User" SET username='tmp' WHERE id=2;
        UPDATE realworld."User" SET username='local_writer',email='writer@example.invalid' WHERE id=1;
        UPDATE realworld."User" SET username='local_peer' WHERE id=2;''')
    print("renamed actor, reused names and targets, other owner, omission/null/empty, deletion, redaction OK")


def deadlines(port, sql):
    seed(sql)
    peer = Client(port).login("peer")
    for method, url, payload, code, _ in OPERATIONS[2:9]:
        send(peer, code, method, url, payload, "age")
    sql(f'''UPDATE {TICKET} SET "createdAt"=(now() AT TIME ZONE 'UTC')-interval '24 hours',
        "resultExpiresAt"=now() AT TIME ZONE 'UTC',"keyExpiresAt"=(now() AT TIME ZONE 'UTC')+interval '6 days' ''')
    for method, url, payload, _, _ in OPERATIONS[2:9]:
        send(peer, 409, method, url, payload, "age", error="RESULT_EXPIRED")
    assert sql(f'''SELECT count(*) FROM {TICKET} WHERE "responseBody" IS NULL''') == "7"
    sql(f'''UPDATE {TICKET} SET "createdAt"=(now() AT TIME ZONE 'UTC')-interval '7 days',
        "resultExpiresAt"=(now() AT TIME ZONE 'UTC')-interval '6 days',"keyExpiresAt"=now() AT TIME ZONE 'UTC' ''')
    for method, url, payload, code, _ in OPERATIONS[2:9]:
        send(peer, 404 if method == "DELETE" and "comments" in url else code, method, url, payload, "age")
    assert sql(f"SELECT count(*) FROM {TICKET}") == "6"
    print("all 7 operations: 24h refused and erased, 7d new execution or missing deleted comment OK")


def races(port, db):
    sql = db.sql
    seed(sql)
    one, two = Client(port).login(), Client(port).login("peer")
    sql(PAUSE)
    try:
        with ThreadPoolExecutor(2) as pool:
            def together(a,b):
                with hold(db):
                    first = pool.submit(send,*a)
                    eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event='advisory'"))
                    second = pool.submit(send,*b)
                    eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event<>'advisory'"))
                return first.result(),second.result()
            for method, url, payload, code, _ in OPERATIONS[2:9]:
                args = (two,code,method,url,payload,"simultaneous")
                a,b = together(args,args)
                assert a == b
            # A conflicting patch must see the winner after its row lock.
            a,b = together((one,200,"PUT",SETTINGS,{"user":{"username":"race_writer"}},"rename"),
                           (one,409,"PUT",SETTINGS,{"user":{"username":"other_name"}},"rename"))
            assert a["user"]["username"] == "race_writer" and b["errorCode"] == "IDEMPOTENCY_CONFLICT"
            a,b = together((one,200,"POST",FAVORITE,{},"a"),(two,200,"POST",FAVORITE,{},"b"))
            assert [a["article"]["favoritesCount"],b["article"]["favoritesCount"]] == [1,2]
            assert sql('SELECT count(*) FROM realworld."Comment"') == "1"
            with hold(db):
                conn = HTTPConnection("127.0.0.1",port,timeout=5)
                conn.request("POST",COMMENTS,json.dumps(TEXT),dict(one.headers(True),
                             **{"Content-Type":"application/json","Idempotency-Key":"cancelled"}))
                eventually(lambda: sql("SELECT pid"+WRITERS+" AND wait_event='advisory'"))
                conn.close()
            eventually(lambda: sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='rw_writer' AND state<>'idle'")=="0")
            assert sql(f'''SELECT count(*) FROM {TICKET} WHERE "requestKey"='cancelled' ''') == "0"
            assert len(send(one, 200, "GET", COMMENTS)["comments"]) == 1
    finally:
        sql(RESUME)
    sql('''REVOKE INSERT ON realworld."Comment" FROM writer''')
    try:
        send(one, 503, "POST", COMMENTS, TEXT, "rollback", error="RESULT_UNKNOWN")
        assert sql(f'''SELECT count(*) FROM {TICKET} WHERE "requestKey"='rollback' ''') == "0"
    finally:
        sql('''GRANT INSERT ON realworld."Comment" TO writer''')
    send(one, 200, "POST", COMMENTS, TEXT, "rollback")
    print("7 simultaneous pairs, serialized counts 1 then 2, cancellation and rollback OK")
