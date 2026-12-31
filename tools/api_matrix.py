"""Exercise the inventory through server sessions. Do not log request data or cookies."""
from collections import Counter
from hashlib import sha256
import json
import re

from auth_support import Client, call
from check_identity import (ACCESS, REFRESH, PENDING, CSRF, FLOW, XSRF, CHECK, ME, CALLBACK, RENEW,
                            LOOKUP, REGISTER, LOGOUT, TOKENS, attributes, clone)
from check_workspace import ROOT

ART = "/api/articles"
SLUG = ART + "/first"
COMMENTS = SLUG + "/comments"
FAVORITE = SLUG + "/favorite"
PROFILE = "/api/profiles/local_peer"
FOLLOW = PROFILE + "/follow"
SETTINGS = "/api/user"
DRAFT = {"article": {"title": "移植", "description": "概要", "body": "本文", "tagList": ["a", "a"]}}
TEXT = {"comment": {"body": "コメント 日本語 𠮷"}}
PATCH = {"user": {"bio": "changed", "image": None}}
OPERATIONS = [
    ("POST", ART, DRAFT, 201, "Article INSERT"),
    ("PUT", SLUG, {"article": {"title": "新版"}}, 200, "Article UPDATE"),
    ("POST", COMMENTS, TEXT, 200, "Comment INSERT"),
    ("DELETE", COMMENTS + "/1", None, 204, "Comment DELETE"),
    ("PUT", SETTINGS, PATCH, 200, "User UPDATE"),
    ("POST", FAVORITE, {}, 200, "Favorite INSERT"),
    ("POST", FOLLOW, {}, 200, "Follow INSERT"),
    ("DELETE", FAVORITE, None, 200, "Favorite DELETE"),
    ("DELETE", FOLLOW, None, 200, "Follow DELETE"),
    ("DELETE", SLUG, None, 204, "Article DELETE"),
]
STATES = ("guest", "owner", "other", "expired", "revoked")
PUBLIC = {"username", "bio", "image", "following"}
ARTICLE = {"slug", "title", "body", "description", "tagList", "createdAt", "updatedAt",
           "author", "favoritesCount", "favorited"}
COMMENT = {"id", "body", "createdAt", "updatedAt", "author"}
PRIVATE = {"username", "email", "bio", "image"}


def shape(value):
    if value is None:
        return
    if "user" in value:
        assert set(value) == {"user"} and set(value["user"]) == PRIVATE
    elif "profile" in value:
        assert set(value) == {"profile"} and set(value["profile"]) == PUBLIC
    elif "comment" in value:
        assert set(value) == {"comment"} and set(value["comment"]) == COMMENT
        assert set(value["comment"]["author"]) == PUBLIC and type(value["comment"]["id"]) is int
    else:
        assert set(value) == {"version", "article"} and type(value["version"]) is int
        assert set(value["article"]) == ARTICLE and set(value["article"]["author"]) == PUBLIC


def send(client, status, method, path, data=None, key=None, version=None, *, error=None, raw=None, csrf=True):
    headers = client.headers(articles=True)
    if key is not None:
        headers["Idempotency-Key"] = key
    if version is not None:
        headers["Article-Version"] = str(version)
    if not csrf:
        headers.pop("X-Xsrf-Token")
    if data is not None:
        raw = json.dumps(data, ensure_ascii=False).encode()
    if raw is not None:
        headers["Content-Type"] = "application/json"
    actual, fields, body = call(client.port, method, path, headers, raw)
    assert actual == status, (method, path.split("?")[0], status, actual)
    assert not attributes(fields)
    if actual == 204:
        assert body == b"" and not any(k.lower() in ("content-type", "content-length", "transfer-encoding") for k, _ in fields)
        return None
    if not body:
        assert actual == 400
        return None
    assert any(k.lower() == "content-type" and v.startswith("application/json") for k, v in fields)
    value = json.loads(body)
    if error:
        assert value["errorCode"] == error
    if method != "GET" and status < 300:
        shape(value)
    return value


def audit(sql):
    sql('''CREATE TABLE realworld.actions(event text);
        CREATE FUNCTION realworld.count_action() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
        SET search_path=pg_catalog AS $$ BEGIN
        INSERT INTO realworld.actions VALUES(TG_TABLE_NAME||' '||TG_OP);
        RETURN NULL; END $$;''' + "".join(
        f'''CREATE TRIGGER count_action AFTER INSERT OR UPDATE OR DELETE ON realworld."{name}"
        FOR EACH ROW EXECUTE FUNCTION realworld.count_action();'''
        for name in ("Article", "Comment", "User", "Favorite", "Follow", "RefreshToken", "Account")))


def seed(sql):
    sql('''SET TIME ZONE 'UTC'; TRUNCATE realworld."Article",realworld."Comment",realworld."Favorite",realworld."Follow",
        realworld."IdempotencyRecord",realworld."SessionAccess",realworld."RefreshToken" RESTART IDENTITY;
        INSERT INTO realworld."Article" (slug,title,description,body,tags,"userId")
        VALUES ('first','First','概要','本文',ARRAY['tag1','tag2','tag3'],2);
        INSERT INTO realworld."Comment" ("publicId","updatedAt","articleId","userId",body)
        VALUES ('initial-comment',now(),1,2,'seed');
        UPDATE realworld."User" SET bio=CASE WHEN id=1 THEN '日本語' END,image=NULL;''')


def principal(port, sql, state):
    if state == "guest":
        c = Client(port)
        c.request(CHECK)
        assert attributes(c.fields) == {CSRF: True, XSRF: True}
        return c
    c = Client(port).login("writer" if state == "other" else "peer")
    if state == "expired":
        # Browsers stop sending the 15-minute cookie before the 14-day DB expiry.
        # check_identity also checks a retained cookie past the database deadline.
        del c.jar[ACCESS]
        sql(f'''UPDATE {TOKENS} SET "expiresAt"=(now() AT TIME ZONE 'UTC')-interval '1 second' ''')
    if state == "revoked":
        clone(c).request(LOGOUT, 200, {})
    return c


def observe(route, state, status, result, cookies, sql):
    # Compare complete JSON independently of generated timestamps/slugs and
    # the additional article version. Only digests and field names leave the test.
    def normalize(value, field=""):
        if isinstance(value, list):
            return [normalize(x) for x in value]
        if isinstance(value, dict):
            return {k: normalize(v, k) for k, v in value.items() if k != "version"}
        if field in ("createdAt", "updatedAt"):
            return "time"
        if field == "slug" and value != "first":
            return "generated"
        return value

    text = json.dumps(normalize(result), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    events = sql("SELECT event FROM realworld.actions ORDER BY event").splitlines()
    sql("TRUNCATE realworld.actions")
    print("observed", json.dumps(dict(state=state, route=route, status=status, digest=sha256(text.encode()).hexdigest(),
                                     keys=sorted(result or {}), cookies=sorted(cookies), actions=events)))
    return events


def auth_paths(c, state, sql, report, observed):
    valid = state in ("owner", "other")
    expected = "local_writer" if state == "other" else "local_peer"
    for url in [CHECK, ME, LOOKUP, REGISTER, RENEW, LOGOUT]:
        method = "POST" if url in (REGISTER, RENEW, LOGOUT) else "GET"
        status = 400 if url == REGISTER else 401 if not valid and url in (ME, RENEW) else 200
        before = int(sql(f"SELECT count(*) FROM {TOKENS}"))
        response = clone(c)
        result = response.request(url, status, ({"username": "valid"} if url == REGISTER else {}) if method == "POST" else None)
        cookies = attributes(response.fields)
        if url == CHECK:
            assert result["authenticated"] == valid
            if valid:
                assert result["user"]["username"] == expected
        if url == ME and valid:
            assert result["username"] == expected and set(result) == {"username", "id"}
        if url == LOOKUP:
            assert result is None
        if url == LOGOUT or (url == RENEW and state in ("expired", "revoked")):
            if url == LOGOUT:
                assert result == {"success": True}
            assert cookies == {CSRF: True, XSRF: True, ACCESS: False, REFRESH: False, PENDING: False}
        elif url == RENEW and valid:
            assert result == {"success": True} and cookies == {ACCESS: True}
        else:
            assert not cookies
        removed = int(url == LOGOUT and before > 0)
        assert int(sql(f"SELECT count(*) FROM {TOKENS}")) == before - removed
        report[method + " " + url] = status
        observed.update(observe(method+" "+url, state, status, result, cookies, sql))
    flow = clone(c)
    cancel = flow.start("deny")
    assert attributes(flow.fields) == {FLOW: True}
    observed.update(observe("GET /api/auth/login/google", state, 302, None, attributes(flow.fields), sql))
    assert flow.request(cancel, 302).startswith("/login?error=")
    assert attributes(flow.fields) == {FLOW: False}
    observed.update(observe("GET "+CALLBACK, state, 302, None, attributes(flow.fields), sql))
    report["GET /api/auth/login/google"] = report["GET " + CALLBACK] = 302
    return ["RefreshToken DELETE"] * int(valid or state == "expired")


def matrix(port, keys, sql):
    inventory = set(re.findall(r"^- ((?:POST|GET|PUT|DELETE) /api/\S+)  ", (ROOT/"docs/inventory.md").read_text(), re.M))
    assert len(inventory) == 27
    audit(sql)
    results = {}
    for state in STATES:
        seed(sql)
        c = principal(port, sql, state)
        valid = state in ("owner", "other")
        owner = state == "owner"
        report = {}
        sql("TRUNCATE realworld.actions")
        changes = []
        observed = Counter()
        for index, (method, path, data, success, change) in enumerate(OPERATIONS):
            if index == 7:
                # Read after the two additions, before their matching removals.
                for url in ("/api/tags", ART, SLUG, SLUG+"/edit", ART+"/feed", COMMENTS, PROFILE, SETTINGS, "/api/sitemap"):
                    status = 200
                    if url in (SETTINGS, ART+"/feed", SLUG+"/edit") and not valid:
                        status = 401
                    elif url == SLUG+"/edit" and not owner:
                        status = 403
                    result = send(c, status, "GET", url)
                    report["GET " + url] = status
                    observed.update(observe("GET "+url, state, status, result, [], sql))
                    if status != 200:
                        assert result["errorCode"] == ("FORBIDDEN" if status == 403 else "UNAUTHORIZED")
                        continue
                    if url == "/api/tags":
                        assert result == {"tags": (["a"] if valid else []) + ["tag1", "tag2", "tag3"]}
                    if url == SETTINGS:
                        shape(result)
                        assert result["user"]["email"] == ("peer" if owner else "writer") + "@example.invalid"
                    if url == PROFILE:
                        shape(result)
                        assert result["profile"]["following"] == valid
                    if url == COMMENTS:
                        assert len(result["comments"]) == 1 + int(valid) - int(owner)
                        for comment in result["comments"]:
                            shape({"comment": comment})
                            assert comment["author"]["following"] == (valid and comment["author"]["username"] == "local_peer")
                    if url in (ART, ART+"/feed", SLUG, SLUG+"/edit"):
                        if "article" in result:
                            shape(result)
                            assert result["version"] == 1 + int(owner)
                            entry = result["article"]
                        else:
                            assert result["articlesCount"] == len(result["articles"]) == 1 + int(valid if url == ART else owner)
                            entry = next(a for a in result["articles"] if a["slug"] == "first")
                        assert entry["favorited"] == valid and entry["favoritesCount"] == int(valid)
                        assert entry["author"]["following"] == valid
                    if url == "/api/sitemap":
                        assert len(result["articles"]) == 1 + int(valid)
                        assert all(set(a) == {"slug", "updatedAt"} and a["updatedAt"].endswith("Z") for a in result["articles"])
            status = success if valid else 401
            if state == "other" and index in (1, 3, 9):
                status = 403
            version = (2 if index == 9 and owner else 1) if index in (1, 9) else None
            send(c, 400 if valid or state == "revoked" else 401, method, path, data, version=version)
            result = send(c, status, method, path, data, "matrix", version)
            report[method + " " + path] = status
            observed.update(observe(method+" "+path, state, status, result, [], sql))
            if status < 300:
                assert send(c, status, method, path, data, "matrix", version) == result
                changes.append(change)
                if index == 9:
                    changes.append("Comment DELETE")  # cascade
            else:
                assert result["errorCode"] == ("UNAUTHORIZED" if status == 401 else "FORBIDDEN")
        assert int(sql('SELECT count(*) FROM realworld."IdempotencyRecord"')) == (10 if owner else 7 if valid else 0)
        changes.extend(auth_paths(c, state, sql, report, observed))
        assert observed == Counter(changes), (state, observed, changes)
        results[state] = {k.replace("/first", "/:slug").replace("/local_peer", "/:username").replace("/comments/1", "/comments/:id"): v
                          for k, v in report.items()}
        assert set(results[state]) == inventory, inventory ^ set(results[state])
        print("matrix", state, "27/27", dict(observed), flush=True)
    for route in sorted(inventory):
        print("route", route, *(results[s][route] for s in STATES))
    seed(sql)
