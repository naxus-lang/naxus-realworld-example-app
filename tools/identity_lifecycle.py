"""Exercise durable sessions, concurrent revocation and uncertain auth commits."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory

from article_locks import hold, eventually
from article_outages import drop
from auth_support import Client, authenticated, call
from identity.credentials import Credentials, PENDING

AUTH = "/api/auth/"
CHECK, ME, REGISTER, LOOKUP, LOGOUT, RENEW = (AUTH + name for name in (
    "check-session", "me", "register", "pending-registration", "logout", "refresh"))
TOKENS = 'realworld."RefreshToken"'


def revoke_race(port, db):
    # Pause DELETE after locking its token. A concurrent refresh cannot
    # publish a session for a deleted row, even with a still valid JWT.
    c = Client(port).login()
    db.sql(f'''CREATE FUNCTION realworld.wait_revoke() RETURNS trigger LANGUAGE plpgsql AS $$
               BEGIN PERFORM pg_advisory_xact_lock(73148); RETURN OLD; END $$;
               CREATE TRIGGER pause_revoke AFTER DELETE ON {TOKENS}
               FOR EACH ROW EXECUTE FUNCTION realworld.wait_revoke()''')
    try:
        h = dict(c.headers(), **{"Content-Type":"application/json"})
        locks = " FROM pg_stat_activity WHERE application_name='rw_auth' AND wait_event_type='Lock'"
        with ThreadPoolExecutor(2) as pool:
            with hold(db):
                first = pool.submit(call, port, "POST", LOGOUT, h, b"{}")
                eventually(lambda: db.sql("SELECT pid" + locks + " AND wait_event='advisory'"))
                second = pool.submit(call, port, "POST", RENEW, h, b"{}")
                eventually(lambda: db.sql("SELECT pid" + locks + " AND wait_event<>'advisory'"))
                assert not first.done() and not second.done()
            assert first.result()[0] == 200 and second.result()[0] == 401
        assert not c.request(CHECK)["authenticated"]
    finally:
        db.sql(f'DROP TRIGGER pause_revoke ON {TOKENS}; DROP FUNCTION realworld.wait_revoke()')
    print("two DB sessions, explicit renewal behind uncommitted revocation denied OK")


def durability(root, profile, db, env, keys, active, pending):
    provider = keys.oauth.provider
    keys = Credentials(provider, keys.private_key, keys.csrf_key)
    sock = Path(env["PGHOST"])
    filename = ".s.PGSQL." + env["PGPORT"]
    original = Path(env["PGSERVICEFILE"]).read_text()
    # Recreate the adapter (no process-local session cache), Native and PG.
    subprocess.run(["pg_ctl","-D",sock/"data","-m","fast","-w","-l",sock/"server.log","restart"],
                   env=env, stdout=subprocess.DEVNULL, check=True)
    with authenticated(root, profile, env, keys) as (port, _):
        pending.port = port
        assert pending.request(LOOKUP) is None
        pending.request(REGISTER, 401, {"username":"not_registered"})
        active.port = port
        assert active.request(ME)["id"] == "fixture-writer-id"
        active.request(RENEW, 200, {})
        db.sql("""DELETE FROM realworld."User" WHERE id=1""")
        assert not active.request(CHECK)["authenticated"]
        active.request(ME, 401)
        active.request(RENEW, 401, {})
    print("fresh adapter with same keys, Native and PostgreSQL restart, pending reset, account removal cascade OK")

    for after in (False, True):
        name = "late" if after else "early"
        provider.people[name] = (name + "-sub", name + "@example.invalid")
        with authenticated(root, profile, env, keys) as (port, _):
            client = Client(port).login(name, "/register")
        with TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(Path(folder)/filename))
            listener.listen()
            listener.settimeout(8)
            service = Path(folder)/"interrupted.conf"
            service.write_text(original.replace("[realworld_auth]\nhost="+str(sock), "[realworld_auth]\nhost="+folder))
            with authenticated(root, profile, dict(env, PGSERVICEFILE=str(service)), keys) as (port, _):
                with ThreadPoolExecutor(1) as pool:
                    interruption = pool.submit(drop, listener, str(sock/filename), after)
                    client.port = port
                    client.request(REGISTER, 503, {"username":name})
                    assert PENDING in client.jar
                    interruption.result()
        with authenticated(root, profile, env, keys) as (port, _):
            client.port = port
            assert not client.request(CHECK)["authenticated"]
            assert client.request(LOOKUP)["email"] == name + "@example.invalid"
            count = db.sql(f'''SELECT count(*) FROM realworld."User" u JOIN realworld."Account" a ON a."userId"=u.id
                               JOIN {TOKENS} t ON t."userId"=u.id WHERE u.username='{name}' ''')
            assert int(count) == int(after)
            # Resolve with a new interactive login, never by resending registration.
            client.login(name, "/" if after else "/register")
            assert client.request(CHECK)["authenticated"] == after
        print(name, "auth COMMIT cut, 503 without session issuance, passive recheck and fresh login OK")
