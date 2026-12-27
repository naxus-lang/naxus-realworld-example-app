"""Observe committed state through new requests before explicitly replaying any write."""
from concurrent.futures import ThreadPoolExecutor
from http.client import RemoteDisconnected
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory

from api_matrix import (ART, SLUG, COMMENTS, PROFILE, FAVORITE, SETTINGS, TEXT, OPERATIONS,
                        seed, send)
from api_replay import TICKET
from article_outages import drop
from auth_support import Client, authenticated
from tags_server import Gateway, gateway


class DropResult(Gateway):
    def forward_response(self, status, headers, raw):
        if self.headers.get("Idempotency-Key") == "lost":
            self.server.observed.append(status)
            self.close_connection = True
            return
        super().forward_response(status, headers, raw)


def lost_results(root, profile, api, keys, sql):
    seed(sql)
    with gateway(root, profile, api, DropResult) as web:
        keys.oauth.provider.origin = web.origin
        web.observed = []
        c = Client(web.server_port).login("peer")
        for i, (method, path, payload, code, _) in enumerate(OPERATIONS):
            version = 1 if i == 1 else 2 if i == 9 else None
            try:
                send(c, code, method, path, payload, "lost", version)
            except RemoteDisconnected:
                pass
            else:
                raise AssertionError("expected loss of the committed response")
            assert len(web.observed) == i+1 and web.observed[-1] == code
            # Reconcile via a read only. Even when indistinguishable, do not
            # create a new request key. The next send below models a manual retry.
            if i == 0:
                assert send(c, 200, "GET", ART)["articlesCount"] == 2
            elif i == 1:
                assert send(c, 200, "GET", SLUG+"/edit")["version"] == 2
            elif i in (2, 3):
                assert len(send(c, 200, "GET", COMMENTS)["comments"]) == (2 if i == 2 else 1)
            elif i == 4:
                assert send(c, 200, "GET", SETTINGS)["user"]["bio"] == "changed"
            elif i in (5, 7):
                assert send(c, 200, "GET", SLUG)["article"]["favorited"] == (i == 5)
            elif i in (6, 8):
                assert send(c, 200, "GET", PROFILE)["profile"]["following"] == (i == 6)
            else:
                send(c, 404, "GET", SLUG, error="ARTICLE_NOT_FOUND")
            assert len(web.observed) == i+1
            assert int(sql("SELECT count(*) FROM "+TICKET)) == i+1
            before = sql("SELECT count(*) FROM realworld.actions")
            send(ClientAt(api, c), code, method, path, payload, "lost", version)
            assert before == sql("SELECT count(*) FROM realworld.actions")
    print("10 committed responses dropped at site, 10 GET reconciliations, explicit same-key replays, no second changes OK")


class ClientAt(Client):
    def __init__(self, port, other):
        super().__init__(port)
        self.jar = dict(other.jar)


def cut_comments(root, profile, db, env, keys):
    seed(db.sql)
    folder = Path(env["PGHOST"])
    name = ".s.PGSQL." + env["PGPORT"]
    settings = Path(env["PGSERVICEFILE"]).read_text()
    for after in (False, True):
        key = "committed" if after else "aborted"
        with TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(Path(tmp)/name))
            listener.listen()
            listener.settimeout(10)
            service = Path(tmp)/"cut.conf"
            service.write_text(settings.replace("[realworld_writer]\nhost="+str(folder),
                                                "[realworld_writer]\nhost="+tmp))
            with authenticated(root,profile,dict(env,PGSERVICEFILE=str(service)),keys) as (api,_), ThreadPoolExecutor(1) as pool:
                client = Client(api).login()
                worker = pool.submit(drop, listener, str(folder/name), after)
                send(client, 503, "POST", COMMENTS, TEXT, key, error="RESULT_UNKNOWN")
                worker.result()
        subprocess.run(["pg_ctl","-D",folder/"data","-w","-m","fast","-l",folder/"server.log","restart"],
                       env=env, check=True, stdout=subprocess.DEVNULL)
        with authenticated(root,profile,env,keys) as (api,_):
            c = ClientAt(api, client)
            query = f''' FROM {TICKET} WHERE "requestKey"='{key}' '''
            assert int(db.sql("SELECT count(*)"+query)) == int(after)
            observed = send(c,200,"GET",COMMENTS)["comments"]
            assert len(observed) == (3 if after else 1)
            response = send(c,200,"POST",COMMENTS,TEXT,key)
            if after:
                assert response["comment"] == observed[0]
            assert json_result(db.sql, query) == response
            assert len(send(c,200,"GET",COMMENTS)["comments"]) == (3 if after else 2)
        print("comment", key, "503, PostgreSQL and Native restart, read then manual replay OK")


def json_result(sql, query):
    import json
    return json.loads(sql('SELECT "responseBody"'+query))
