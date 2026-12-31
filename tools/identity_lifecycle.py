"""Exercise durable sessions, concurrent revocation and uncertain auth commits."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import select
import socket
import subprocess
from tempfile import TemporaryDirectory

from article_locks import hold, eventually
from auth_support import Client, authenticated, call
from session_fixture import PENDING, ACCESS

AUTH = "/api/auth/"
CHECK, ME, REGISTER, LOOKUP, LOGOUT, RENEW = (AUTH + name for name in (
    "check-session", "me", "register", "pending-registration", "logout", "refresh"))
TOKENS = 'realworld."RefreshToken"'


def revoke_race(port, db):
    # Pause DELETE after locking its token. A concurrent refresh cannot
    # publish a session for a deleted row, even with a still valid access handle.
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
    provider = keys.provider
    sock = Path(env["PGHOST"])
    filename = ".s.PGSQL." + env["PGPORT"]
    original = Path(env["PGSERVICEFILE"]).read_text()
    # Restart the Native listener and PG. Only the database session persists.
    subprocess.run(["pg_ctl","-D",sock/"data","-m","fast","-w","-l",sock/"server.log","restart"],
                   env=env, stdout=subprocess.DEVNULL, check=True)
    with authenticated(root, profile, env, keys) as port:
        pending.port = port
        assert pending.request(LOOKUP) is None
        pending.request(REGISTER, 401, {"username":"not_registered"})
        active.port = port
        prior = active.jar[ACCESS]
        assert active.request(ME)["id"] == "fixture-writer-id"
        assert active.jar[ACCESS] == prior
        active.request(RENEW, 200, {})
        db.sql("""DELETE FROM realworld."User" WHERE id=1""")
        assert not active.request(CHECK)["authenticated"]
        active.request(ME, 401)
        active.request(RENEW, 401, {})
    print("Native and PostgreSQL restart, pending reset, account removal cascade OK")

    for after in (False, True):
        name = "late" if after else "early"
        provider.people[name] = (name + "-sub", name + "@example.invalid")
        with TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(Path(folder)/filename))
            listener.listen()
            listener.settimeout(8)
            service = Path(folder)/"interrupted.conf"
            service.write_text(original.replace("[realworld_auth]\nhost="+str(sock), "[realworld_auth]\nhost="+folder))
            with authenticated(root, profile, dict(env, PGSERVICEFILE=str(service)), keys) as port:
                with ThreadPoolExecutor(1) as pool:
                    interruption = pool.submit(cut_registration, listener, str(sock/filename), after)
                    client = Client(port).login(name, "/register")
                    client.request(REGISTER, 503, {"username":name})
                    assert PENDING in client.jar and not any(k.lower() == "set-cookie" for k, _ in client.fields)
                    interruption.result(timeout=10)
                assert not client.request(CHECK)["authenticated"]
                assert client.request(LOOKUP)["email"] == name + "@example.invalid"
        with authenticated(root, profile, env, keys) as port:
            client.port = port
            assert not client.request(CHECK)["authenticated"]
            assert client.request(LOOKUP) is None
            count = db.sql(f'''SELECT count(*) FROM realworld."User" u JOIN realworld."Account" a ON a."userId"=u.id
                               JOIN {TOKENS} t ON t."userId"=u.id WHERE u.username='{name}' ''')
            assert int(count) == int(after)
            # Resolve with a new interactive login, never by resending registration.
            client.login(name, "/" if after else "/register")
            assert client.request(CHECK)["authenticated"] == after
        print(name, "auth COMMIT cut, 503 without session issuance, passive recheck and fresh login OK")


def cut_registration(listener, target, after):
    # The pending cookie must be obtained in the same API process as the
    # attempted registration. Forward the login transaction normally, then
    # cut only the registration transaction, even if a new worker owns it.
    peers, upstream = {}, set()
    registering = committing = None
    try:
        while True:
            ready, _, _ = select.select([listener, *peers], [], [], 8)
            assert ready, "timeout before registration COMMIT"
            for peer in ready:
                if peer == listener:
                    client, _ = listener.accept()
                    db = socket.socket(socket.AF_UNIX)
                    db.connect(target)
                    peers[client], peers[db] = db, client
                    upstream.add(db)
                    continue
                if peer not in peers:
                    continue
                packet = peer.recv(65536)
                other = peers[peer]
                if not packet:
                    for item in (peer, other):
                        del peers[item]
                        upstream.discard(item)
                        item.close()
                    continue
                if peer not in upstream:
                    if b'INSERT INTO realworld."User"' in packet:
                        registering = peer
                    if peer == registering and b"COMMIT\0" in packet:
                        if not after:
                            return
                        committing = other
                elif peer == committing and b"COMMIT\0" in packet:
                    return
                other.sendall(packet)
    finally:
        for connection in peers:
            connection.close()
