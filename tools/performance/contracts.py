"""Check outputs before measuring and on every observation, without logging payloads."""
from hashlib import sha256
import json
import time
from html.parser import HTMLParser
from itertools import count

from services import CHECK, call

LIST = "/api/articles"
DETAIL = LIST + "/first"
FAVORITE = DETAIL + "/favorite"
READS = dict(tags="/api/tags", articles=LIST, detail=DETAIL, comments=DETAIL+"/comments",
             profile="/api/profiles/local_peer")
IDS = count()


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def api(s, who, operation):
    method = {"add":"POST", "remove":"DELETE"}.get(operation, "GET")
    paths = dict(READS, feed=LIST+"/feed", session=CHECK, add=FAVORITE, remove=FAVORITE)
    path = paths[operation]
    headers = getattr(s, who).headers(True)
    if method != "GET" and s.name == "naxus":
        headers["Idempotency-Key"] = f"bench-{next(IDS)}"
    start = time.perf_counter_ns()
    status, _, raw = call(s.api, method, path, headers)
    ms = (time.perf_counter_ns()-start)/1e6
    assert status == 200, (s.name, who, operation, status)
    data = json.loads(raw)
    personal = who == "owner" and (s.name == "naxus" or operation in ("feed", "add", "remove"))
    if operation == "session":
        assert data["authenticated"] == (who == "owner")
        if who == "owner":
            assert data["user"]["username"] == "local_writer"
        data = {"authenticated":data["authenticated"]}
    elif "article" in data:
        if s.name == "naxus":
            assert data.pop("version") == 1
        item = data["article"]
        assert item["slug"] == "first" and item["title"] == "First" and item["body"] == "**detail**"
        assert item["favoritesCount"] == 1+(operation == "add")
        assert item["author"]["following"] is personal
        assert item["favorited"] == (operation == "add")
    elif operation in ("articles", "feed"):
        rows = data["articles"]
        assert len(rows) == data["articlesCount"] == 8
        assert [x["title"] for x in rows] == ["First"]+[f"Entry {i}" for i in range(2, 9)]
        assert [x["favoritesCount"] for x in rows] == [1, 1, 0, 0, 0, 0, 0, 0]
        assert [x["favorited"] for x in rows] == [False, personal]+[False]*6
        assert all(x["author"]["following"] is personal for x in rows)
    elif operation == "tags":
        assert data["tags"] == ["tag1", "tag2", "tag3", "日本語"]
    elif operation == "comments":
        assert len(data["comments"]) == 1 and data["comments"][0]["body"] == "sample comment"
        assert data["comments"][0]["author"]["following"] is personal
    elif operation == "profile":
        assert data["profile"]["following"] is personal
        assert data["profile"]["username"] == "local_peer"
    return dict(ms=ms, bytes=len(raw), digest=digest(data))


def state(s, on=False):
    query = """SELECT "userId","articleId" FROM realworld."Favorite" ORDER BY 1,2"""
    assert s.sql(query) == ("1|1\n" if on else "")+"1|2\n2|1"
    assert s.sql('SELECT "followerId","followingId" FROM realworld."Follow"') == "1|2"
    if s.name == "naxus":
        assert s.sql('SELECT min(version),max(version),count(*) FROM realworld."Article"') == "1|1|8"


class Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.ignore = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "template"):
            self.ignore = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template", "head"):
            self.ignore = False

    def handle_data(self, data):
        if not self.ignore:
            self.parts.append(data)


def ssr(s, lang, article, member):
    path = "/"+lang+("/article/first" if article else "")
    headers = {"Accept":"text/html", **(s.owner.headers() if member else {})}
    s.reads.clear()
    start = time.perf_counter_ns()
    status, fields, raw = call(s.port, "GET", path, headers)
    ms = (time.perf_counter_ns()-start)/1e6
    assert status == 200 and b"local_writer" not in raw
    assert not any(key.lower() == "set-cookie" for key, _ in fields)
    assert all(not v or v.encode() not in raw for v in s.owner.jar.values())
    assert all(b not in raw for b in (b"fixture-writer-id", b"fixture-peer-id", b"@example.invalid"))
    dom = Visible()
    dom.feed(raw.decode())
    body = "".join(dom.parts)
    assert "First" in body and "local_peer" in body
    if article:
        assert "sample comment" in body
    else:
        assert all(f"Entry {i}" in body for i in range(2, 9))
    assert sorted(s.reads) == sorted([DETAIL, DETAIL+"/comments"] if article else [LIST, "/api/tags"]), s.reads
    return dict(markdown=not article or b"<strong>detail</strong>" in raw, ms=ms, bytes=len(raw), reads=list(s.reads), digest=sha256(raw).hexdigest(),
                text=sha256(body.encode()).hexdigest())


def scenarios():
    for who in ("guest", "owner"):
        for op in [*READS, "session"]+(["feed", "add", "remove"] if who == "owner" else []):
            yield who, op


def records(s):
    return int(s.sql('SELECT count(*) FROM realworld."IdempotencyRecord"'))


MISMATCH = {"articles", "comments", "profile", "detail"}


def gate(versions, record):
    # Only the expected differences are permitted. Common JSON includes time,
    # array order, public totals and the result of the follow/favorite checks.
    expected = {}
    for s in versions.values():
        state(s)
        for who in ("guest", "owner"):
            status, _, _ = call(s.api, "GET", LIST+"/feed", getattr(s, who).headers(True))
            assert status == (401 if who == "guest" else 200)
    for who, op in scenarios():
        match = not (who == "owner" and op in MISMATCH)
        values = {}
        for name, s in versions.items():
            result = api(s, who, op)
            values[name] = result["digest"]
            if op in ("add", "remove"):
                state(s, on=op == "add")
        assert (len(set(values.values())) == 1) == match, (who, op)
        if match:
            expected[who, op] = values["angular"]
        record("contract", who+"."+op, match=match, **values)
    assert records(versions["naxus"]) == 2
    for s in versions.values():
        for lang in ("ja", "en"):
            for article in (True, False):
                case = lang+(".article" if article else ".home")
                first = ssr(s, lang, article, False)
                record("first", case, variant=s.name, **first)
                guest = ssr(s, lang, article, False)
                owner = ssr(s, lang, article, True)
                # Angular's async Markdown pipe may still be pending at serialization.
                # Count both variants. Missing markup is never a passing SSR sample.
                if s.name == "naxus" or not article or guest["markdown"] == owner["markdown"]:
                    assert guest["text"] == owner["text"], (case, s.name)
                same = guest["digest"] == owner["digest"]
                if s.name == "naxus":
                    assert same and first["markdown"] and guest["markdown"] and owner["markdown"]
                record("anonymous", case, variant=s.name, identical=same, guestMarkup=guest["markdown"], ownerMarkup=owner["markdown"],
                       guest=guest["digest"], owner=owner["digest"])
    return expected
