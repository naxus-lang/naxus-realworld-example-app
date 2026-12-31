"""Read real public tags during a Native request and inspect the rendered home page."""
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from article_db import COMPILER, database
from check_delivery import ports, request, running
from check_initial_views import generate
from check_public_get import FIELDS
from check_tags import set_tags
from check_workspace import PROFILES, ROOT, build


class Topics(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.labels = []
        self.active = False
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "button" and dict(attrs).get("class") == "topic":
            self.labels.append("")
            self.active = True

    def handle_data(self, text):
        if self.active:
            self.labels[-1] += text

    def handle_endtag(self, tag):
        if tag == "button":
            self.active = False


def check(root, db, settings):
    version = generate(root)[0]
    client = root / "apps/client"
    # Use the existing isolated HTTP harness. No application listener or
    # production route table is changed by this integration test.
    fixture = COMPILER / "scripts/bootstrap/fixtures/public-get"
    for name in ("main.nx", "page-data.nx"):
        shutil.copyfile(fixture / name, client / name)
    shutil.copyfile(client / "initial/public-reads.nx", client / "public-reads.nx")
    shutil.copyfile(ROOT / "tools/fixtures/initial-tags.nx", client / "page-controller.nx")
    baseline = {}
    for profile in PROFILES:
        for member in ("server", "client"):
            build(root, member, profile)
        out = root / ".naxus/out"
        server = out / "server" / profile / "server"
        renderer = out / "client" / profile / "client"
        api, web = ports()
        env = {"PGSERVICEFILE": settings["PGSERVICEFILE"]}

        def read(fields):
            status, _, headers, body = request(web, "/test/page", fields=fields)
            assert status == 200, (status, body[:120])
            assert not any(k.lower() in ("set-cookie", "location") for k, _ in headers)
            assert b"fixture" not in body
            html = body.decode()
            assert 'data-nx-route="0"' in html and f'data-nx-version="{version}"' in html
            assert Topics(html).labels == expected
            return body

        with running(renderer, web, {}, "--api-port", str(api)):
            for stage, seed in enumerate((["one", "two"], [], ["日本語 + &", "𠮷", "<tag>"])):
                # Only the isolated test setup writes fixtures, while the API
                # is down. Each page must be read afresh after restart.
                set_tags(db.sql, seed)
                status, _, _, body = request(web, "/test/page", fields=FIELDS)
                assert (status, body) == (503, b"unavailable")
                with running(server, api, env):
                    status, _, _, raw = request(api, "/api/tags")
                    assert status == 200
                    expected = json.loads(raw)["tags"]
                    assert set(expected) == set(seed) and len(expected) == len(seed)
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        pages = list(pool.map(read, ({}, FIELDS, {}, FIELDS)))
                    baseline.setdefault(stage, pages[0])
                    assert all(page == baseline[stage] for page in pages)
        print(profile, version, "public tags in HTML, concurrent requests, outage and restart passed")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Python assertions required")
    with database() as (db, settings), TemporaryDirectory() as folder:
        check(Path(folder).resolve(), db, settings)
