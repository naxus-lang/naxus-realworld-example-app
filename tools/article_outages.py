"""Cut the actual async writer's libpq connection on either side of COMMIT."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import select
import socket
import subprocess
from tempfile import TemporaryDirectory

from auth_support import authenticated


def drop(listener, target, after):
    connection, _ = listener.accept()
    with connection, socket.socket(socket.AF_UNIX) as db:
        db.connect(target)
        committing = False
        while True:
            ready, _, _ = select.select([connection, db], [], [], 6)
            assert ready, "timeout before COMMIT"
            peer = ready[0]
            packet = peer.recv(65536)
            assert packet, "link closed before injection"
            if peer is connection:
                if b"COMMIT\0" in packet:
                    committing = True
                    if not after:
                        return
                db.sendall(packet)
            else:
                if committing and b"COMMIT\0" in packet:
                    return
                connection.sendall(packet)


def outages(root, profile, db, env, api_type, page, keys):
    filename = ".s.PGSQL." + env["PGPORT"]
    sock = Path(env["PGHOST"])
    original = Path(env["PGSERVICEFILE"]).read_text()
    for after in (False, True):
        name = "cut-after" if after else "cut-before"
        before = int(db.sql('SELECT count(*) FROM realworld."Article"'))
        with TemporaryDirectory() as folder, socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(Path(folder)/filename))
            listener.listen()
            listener.settimeout(8)
            service = Path(folder)/"interrupted.conf"
            service.write_text(original.replace("[realworld_writer]\nhost="+str(sock),
                                                "[realworld_writer]\nhost="+folder))
            with authenticated(root, profile, dict(env, PGSERVICEFILE=str(service)), keys) as (port, _), ThreadPoolExecutor(1) as pool:
                api = api_type(port)
                interruption = pool.submit(drop, listener, str(sock/filename), after)
                if page:
                    key, raw = page[0](port, name)
                else:
                    key, raw = name, None
                    api.expect(503, "POST", key, error="RESULT_UNKNOWN")
                interruption.result()
        count = f"""SELECT count(*) FROM realworld."IdempotencyRecord" WHERE "requestKey"='{key}'"""
        assert int(db.sql(count)) == int(after)
        assert int(db.sql('SELECT count(*) FROM realworld."Article"')) == before + int(after)
        saved = db.sql(count.replace("count(*)", '"responseBody"')).encode() if after else None
        # Restart PostgreSQL as well as the process. Only a durable record can answer.
        subprocess.run(["pg_ctl", "-D", sock/"data", "-w", "-m", "fast", "-l", sock/"server.log", "restart"],
                       env=env, stdout=subprocess.DEVNULL, check=True)
        with authenticated(root, profile, env, keys) as (port, _):
            api = api_type(port)
            if page:
                result = page[1](port)
                print(profile, name, "Chrome 503, restart, manual replay with unchanged key and body OK", flush=True)
            else:
                status, result = api.send("POST", key)
                assert status == 201
            assert api.send("POST", key, raw=raw) == (201, result)
            if after:
                assert result == saved
            response = json.loads(result)
            assert int(db.sql(count)) == 1
            assert int(db.sql('SELECT count(*) FROM realworld."Article"')) == before + 1
            slug = response["article"]["slug"]
            assert db.sql(count + f" AND target='{slug}'") == "1"
        print(name, "503, PostgreSQL and application restart, same-key replay -> one article and result OK", flush=True)
