"""Signed OIDC, app JWT, Native and disposable PostgreSQL. No external login."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import time

import jwt
from article_db import COMPILER, database, prune_tool
from auth_support import Client, authenticated, call, issuer, CALLBACK
from check_article_replay import workers
from check_create_article import DRAFT, wire
from check_workspace import PROFILES, copy_workspace
from google_contract import google_contract
from identity_lifecycle import revoke_race, durability
from session_delivery import delivery
from session_fixture import ACCESS, REFRESH, PENDING, FLOW, CSRF, XSRF, LIFETIME, digest

AUTH = "/api/auth/"
CHECK, ME, REGISTER, LOOKUP, LOGOUT, RENEW = (AUTH + name for name in (
    "check-session", "me", "register", "pending-registration", "logout", "refresh"))
TOKENS = 'realworld."RefreshToken"'
USER = 'realworld."User"'
ACCOUNT = 'realworld."Account"'
GUEST = {"authenticated": False}


def attributes(fields, secure=True):
    found = {}
    for name, line in fields:
        if name.lower() != "set-cookie":
            continue
        (key, cookie), = SimpleCookie(line).items()
        assert key not in found and not cookie["domain"]
        assert cookie["path"] == ("/api/auth" if key in (REFRESH, FLOW) else "/")
        assert cookie["samesite"] == "Lax" and bool(cookie["secure"]) == secure
        assert bool(cookie["httponly"]) == (key != XSRF)
        if cookie.value:
            assert cookie["max-age"] == str(LIFETIME[key] or "")
        else:
            assert cookie["max-age"] == "0" and "1970" in cookie["expires"]
        found[key] = bool(cookie.value)
    return found


def clone(c):
    new = Client(c.port)
    new.jar = dict(c.jar)
    return new


def oauth(port, keys, sql):
    c = Client(port)
    assert c.request(CHECK) == GUEST
    assert attributes(c.fields) == {CSRF: True, XSRF: True}
    assert call(port, "HEAD", CHECK, c.headers())[2] == b""
    assert c.request(LOOKUP) is None
    assert c.request(REGISTER, 400, {"username": "valid"})
    assert c.request(ME, 401)["errorCode"] == "UNAUTHORIZED"
    assert call(port, "GET", ME, {"Cookie": "access=1.fixture-writer-id; bridge=" + "0"*64})[0] == 401
    assert call(port, "GET", LOOKUP, {"X-Provider-Email": "writer@example.invalid"})[2] == b""
    assert call(port, "GET", ME, {"Cookie": "access-token=fixture-writer; refresh-token=fixture-refresh",
                                  "X-Provider-Sub": "ignored"})[0] == 401
    assert c.request(CALLBACK + "?code=local", 302) == "/login?error=invalid_token"
    c.login("deny", "/login?error=access_denied")
    # The separate short-lived native process in google_contract exercises
    # state expiry without modifying the running server's memory.
    path = c.start("writer")
    assert attributes(c.fields) == {FLOW: True}
    assert Client(port).request(path, 302).endswith("invalid_token")
    assert clone(c).request(path + "&state=other", 302).endswith("invalid_token")
    assert clone(c).request(path + "&code=other", 302).endswith("invalid_token")
    saved = clone(c)
    assert c.request(path, 302) == "/"
    assert attributes(c.fields) == {CSRF: True, XSRF: True, FLOW: False, PENDING: False, ACCESS: True, REFRESH: True}
    assert saved.request(path, 302).endswith("invalid_token")
    provider = keys.provider
    assert provider.exchanges == 1
    for fault in ("missing", "signature", "kid", "iss", "aud", "azp", "nonce", "sub", "email", "email_verified", "exp", "iat"):
        provider.fault = fault
        Client(port).login("new", "/login?error=" + ("no_id_token" if fault == "missing" else "invalid_token"))
    provider.fault = ""
    assert sql("SELECT count(*) FROM " + TOKENS) == "1"
    assert c.request(CHECK)["user"]["username"] == "local_writer" and not attributes(c.fields)
    assert c.request(ME) == {"id":"fixture-writer-id", "username":"local_writer"} and not attributes(c.fields)
    claims = jwt.decode(c.jar[ACCESS], keys.private_key.public_key(), algorithms=["RS256"],
                        audience=ACCESS, issuer="realworld")
    assert claims["sub"] == "fixture-writer-id" and claims["binding"] == digest(c.jar[CSRF])
    assert claims["exp"] - claims["iat"] == 900 and type(claims["sid"]) is int
    assert set(claims) == {"aud", "iss", "sub", "sid", "jti", "iat", "exp", "binding"}
    assert attributes(Client(port).login("collision", "/register").fields) == {
        CSRF: True, XSRF: True, FLOW: False, PENDING: True, ACCESS: False, REFRESH: False}
    print("OIDC one use, browser binding, denial, duplicate parameters, 12 exchange/ID failures, "
          "direct Native and fixture refusal, HEAD, host-only and Secure attributes OK")
    return c


def expired(keys, token, purpose):
    claims = jwt.decode(token, keys.private_key.public_key(), algorithms=["RS256"], audience=purpose)
    claims["exp"] = int(time.time()) - 1
    claims["iat"] = claims["exp"] - LIFETIME[purpose]
    return jwt.encode(claims, keys.private_key, algorithm="RS256", headers={"typ": purpose + "+jwt"})


def refresh(c, keys, sql, prune, env):
    before = sql(f'SELECT id, "expiresAt" FROM {TOKENS}')
    assert sql(f'''SELECT length(token), "expiresAt" - "createdAt" BETWEEN interval '14 days' - interval '1 second'
            AND interval '14 days' + interval '1 second' FROM {TOKENS}''') == "64|t"
    assert sql(f"SELECT token FROM {TOKENS}") == digest(c.jar[REFRESH] + "." + c.jar[CSRF])
    for kind in (ACCESS, REFRESH, PENDING):
        assert kind not in c.request(CHECK)["user"]
    access = c.jar[ACCESS]
    for name in (ACCESS, REFRESH, CSRF, XSRF):
        headers = c.headers()
        headers["Cookie"] += "; " + name + "=duplicate"
        for method, uri in (("GET", ME), ("POST", RENEW)):
            status, fields, _ = call(c.port, method, uri, headers)
            assert status == 400 and not attributes(fields)
    separate = Client(c.port)
    assert separate.request(CHECK) == GUEST
    separate.jar.update({ACCESS: access, REFRESH: c.jar[REFRESH]})
    assert separate.request(CHECK) == GUEST
    separate.request(ME, 401)
    separate.request(RENEW, 401, {})
    assert not attributes(separate.fields)[ACCESS]
    for value in ("", access[:-6] + "broken", expired(keys, access, ACCESS),
                  keys.sign(PENDING, c.jar[CSRF], sub="other", email="new@example.invalid"),
                  keys.sign(ACCESS, c.jar[CSRF], sub="fixture-peer-id", sid=1)):
        other = clone(c)
        other.jar[ACCESS] = value
        only = clone(other)
        del only.jar[REFRESH]
        assert only.request(CHECK) == GUEST
        only.request(ME, 401)
        assert not attributes(only.fields)
        assert other.request(CHECK)["authenticated"] and not attributes(other.fields)
        assert other.request(ME)["id"] == "fixture-writer-id" and attributes(other.fields) == {ACCESS: True}
    missing = clone(c)
    del missing.jar[REFRESH]
    assert missing.request(RENEW, 401, {})["errorCode"] == "" and not attributes(missing.fields)
    assert missing.request(CHECK)["authenticated"]
    invalid = clone(c)
    invalid.jar[REFRESH] = "unrecognized"
    assert invalid.request(RENEW, 401, {})["errorCode"] == ""
    assert all(attributes(invalid.fields)[k] is False for k in (ACCESS, REFRESH, PENDING))
    for uri in (LOGOUT, RENEW, REGISTER, "/api/articles"):
        body = wire({"article": DRAFT}) if uri == "/api/articles" else b"{}"
        for bad in ("", "wrong", "0"*64):
            h = dict(c.headers(), **{"X-Xsrf-Token":bad, "Content-Type":"application/json"})
            assert call(c.port, "POST", uri, h, body)[0] == 403
    cross = clone(c)
    cross.jar[CSRF] = "0"*64
    cross.request(LOGOUT, 403, {})
    h = dict(c.headers(), Origin="https://other.invalid")
    assert call(c.port, "POST", LOGOUT, h)[0] == 403
    assert c.request(RENEW, 200, {}) == {"success": True}
    assert attributes(c.fields) == {ACCESS: True} and c.jar[ACCESS] != access

    def renew(_):
        client = clone(c)
        assert client.request(RENEW, 200, {}) == {"success": True} and attributes(client.fields) == {ACCESS: True}
        return client.jar[ACCESS]

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(renew, range(8)))
    assert len(set(results)) == 8
    assert sql(f'SELECT id, "expiresAt" FROM {TOKENS}') == before
    sql(f'UPDATE {TOKENS} SET "expiresAt"=clock_timestamp() AT TIME ZONE \'UTC\'')
    assert c.request(CHECK) == GUEST
    c.request(ME, 401)
    c.request(RENEW, 401, {})
    subprocess.run([prune], env=env, check=True)
    assert sql(f"SELECT count(*) FROM {TOKENS}") == "0"
    print("JWT type/signature/expiration/session mismatch, explicit and guard refresh, "
          "CSRF refusals, 8 simultaneous renewals without extension, DB expiry and prune OK")


def registration(port, keys, sql):
    c = Client(port).login("collision", "/register")
    assert c.request(REGISTER, 409, {"username":"unused"})["errorCode"] == "EMAIL_ALREADY_EXISTS"
    snapshot = clone(c)
    c.request(LOGOUT, 200, {})
    assert snapshot.request(LOOKUP) is None
    snapshot.request(REGISTER, 401, {"username":"unused"})
    c.login("new", "/register")
    assert c.request(LOOKUP) == {"email":"new@example.invalid"}
    assert c.request(CHECK) == GUEST
    assert sql(f"SELECT count(*) FROM {USER}") == "2"
    for token in (expired(keys, c.jar[PENDING], PENDING), c.jar[PENDING] + "x",
                  keys.sign(ACCESS, c.jar[CSRF], sid=1, sub="other")):
        other = clone(c)
        other.jar[PENDING] = token
        assert other.request(LOOKUP) is None
        other.request(REGISTER, 401, {"username":"real_user"})
    # Even a correctly signed token must match this listener's issuance record.
    other = clone(c)
    other.jar[PENDING] = keys.sign(PENDING, c.jar[CSRF], sub="local-subject-03", email="new@example.invalid")
    assert other.request(LOOKUP) is None
    other.request(REGISTER, 401, {"username":"real_user"})
    c.request(REGISTER, 422, {"username":"a!"})
    assert c.request(REGISTER, 409, {"username":"local_writer"})["errorCode"] == "USERNAME_ALREADY_EXISTS"
    # A failing last insert must roll back both related rows and keep pending valid.
    sql(f"REVOKE INSERT ON {TOKENS} FROM rw_auth")
    try:
        c.request(REGISTER, 503, {"username":"real_user"})
        assert not attributes(c.fields)
        assert c.request(LOOKUP) == {"email":"new@example.invalid"}
    finally:
        sql(f"GRANT INSERT ON {TOKENS} TO rw_auth")
    for table in (USER, ACCOUNT):
        assert sql("SELECT count(*) FROM "+table) == "2"
    prior = clone(c)
    rival = Client(port).login("new", "/register")

    def register(client):
        status, headers, body = call(port, "POST", REGISTER, dict(client.headers(), **{"Content-Type":"application/json"}),
                                     b'{"username":"real_user","id":"ignored"}')
        if status == 201:
            assert all(attributes(headers)[k] for k in (ACCESS, REFRESH))
            assert attributes(headers)[PENDING] is False
            assert set(json.loads(body)) == {"id","email","username"}
        return status

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(register, (c,rival))) == [201,409]
    assert sql(f"SELECT count(*) FROM {TOKENS}") == "1"
    assert sql(f"SELECT count(*) FROM {ACCOUNT}") == sql(f"SELECT count(*) FROM {USER}") == "3"
    # Neither simulated recipient received the response. Do not resubmit registration.
    assert prior.request(CHECK) == GUEST
    c = Client(port).login("new")
    me = c.request(ME)
    assert me == {"id":sql(f'''SELECT "publicId" FROM {USER} WHERE username='real_user' '''), "username":"real_user"}
    assert c.request(CHECK)["user"]["email"] == "new@example.invalid"
    headers = dict(c.headers(True), **{"Content-Type":"application/json", "Idempotency-Key":"third"})
    code, _, body = call(port, "POST", "/api/articles", headers, wire({"article":DRAFT}))
    assert code == 201 and json.loads(body)["article"]["author"]["username"] == "real_user"
    assert sql(f'''SELECT count(*) FROM realworld."IdempotencyRecord" i JOIN {USER} u ON i."actorId"=u.id
                   WHERE u.username='real_user' AND i."requestKey"='third' ''') == "1"
    print("registration pending, duplicate username/email, atomic rollback, concurrent 201/409, "
          "lost registration response, login again and third subject article OK")
    return c


def ownership(c, sql):
    port = c.port
    before = clone(c)
    c.login("writer")
    assert before.request(CHECK) == GUEST
    before.request(ME,401)
    # Retry the very same confirmed result with the revoked session, then
    # after authenticating again as that subject. Neither creates another row.
    def replay(client):
        headers = dict(client.headers(True), **{"Content-Type":"application/json", "Idempotency-Key":"third"})
        return call(port, "POST", "/api/articles", headers, wire({"article":DRAFT}))

    prior = sql("""SELECT "responseBody" FROM realworld."IdempotencyRecord" WHERE "requestKey"='third' """)
    assert prior and replay(before)[0] == 401
    status, _, body = replay(Client(port).login("new"))
    assert status == 201 and body == prior.encode()
    assert sql("""SELECT count(*) FROM realworld."Article" a JOIN realworld."User" u
                  ON a."userId"=u.id WHERE u.username='real_user' """) == "1"
    print("saved result after switch: revoked access 401, new login same subject 201, exactly one article OK")
    peer = Client(port).login("peer")
    sql('INSERT INTO realworld."Favorite" ("userId","articleId") VALUES(1,1)')
    for client, state in ((c, True), (peer, False), (Client(port), False)):
        detail = client.request("/api/articles/first")["article"]
        page = client.request("/api/articles?author=local_peer")["articles"]
        assert page == [detail] and detail["favoritesCount"] == 1 and detail["favorited"] == state
    h = dict(peer.headers(True), **{"Content-Type":"application/json", "Idempotency-Key":"operation"})
    assert call(port, "POST", "/api/articles?expectedActor=fixture-writer-id", h, wire({"article":DRAFT}))[0] == 403
    sql(f"""UPDATE {USER} SET username='renamed' WHERE id=1""")
    assert c.request(ME) == {"id":"fixture-writer-id","username":"renamed"}
    old = clone(c)
    assert c.request(LOGOUT, 200, {}) == {"success": True}
    assert set(c.jar) == {CSRF, XSRF} and c.request(CHECK) == GUEST
    assert old.request(CHECK) == GUEST and not old.request("/api/articles/first")["article"]["favorited"]
    old.request(ME,401)
    h = dict(old.headers(True), **{"Content-Type":"application/json", "Idempotency-Key":"expired"})
    assert call(port,"POST","/api/articles",h,wire({"article":DRAFT}))[0] == 401
    old.request(RENEW,401,{})
    assert peer.request(CHECK)["authenticated"]
    assert c.request(LOGOUT, 200, {}) == {"success": True}
    sql(f"UPDATE {USER} SET username='local_writer' WHERE id=1")
    print("switch revokes old browser, optional GET count=1 with true/false/guest, preflight switch, "
          "rename, logout, stale access denied, separate account retained OK")


def run(profile, count, args):
    print(profile, count, "workers")
    with TemporaryDirectory() as tmp, database() as (db, env), issuer() as keys:
        root = Path(tmp)
        copy_workspace(root, fixture=False)
        workers(root, COMPILER, count)
        prune = prune_tool(db.sdk, root, profile)
        with authenticated(root, profile, env, keys) as port:
            c = oauth(port, keys, db.sql)
            refresh(c, keys, db.sql, prune, env)
            c = registration(port, keys, db.sql)
            ownership(c, db.sql)
            revoke_race(port, db)
            delivery(root, profile, port, keys, attributes)
            active = Client(port).login()
            pending = Client(port).login("collision", "/register")
            assert pending.request(LOOKUP)["email"] == "writer@example.invalid"
        google_contract(root, profile, env, attributes)
        durability(root, profile, db, env, keys, active, pending)
    if not args.native_only and count == 4:
        from identity_browser import browser
        with TemporaryDirectory() as tmp, database() as (db, env), issuer(browser=True) as keys:
            root = Path(tmp)
            copy_workspace(root, fixture=False)
            with authenticated(root, profile, env, keys) as port:
                browser(root, profile, db, keys, port, args.chrome)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("requires assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME","/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--native-only", action="store_true")
    parser.add_argument("--quick", action="store_true")
    options = parser.parse_args()
    for mode in PROFILES:
        for number in ((4,) if options.quick else (1,4)):
            run(mode, number, options)
        if options.quick:
            break
