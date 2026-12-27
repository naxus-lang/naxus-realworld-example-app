"""Re-run the fixed Nest controller scenarios with real sessions and PostgreSQL."""
from api_matrix import ART, COMMENTS, DRAFT, FAVORITE, FOLLOW, PROFILE, SETTINGS, SLUG, TEXT, seed, send
from auth_support import Client
from check_identity import REGISTER


def contracts(port, keys, sql):
    seed(sql)
    guest = Client(port)
    guest.request("/api/auth/check-session")
    owner = Client(port).login("peer")
    writer = Client(port).login()
    missing = ART + "/absent"
    group = "article-edit"

    def request(line, actor, status, method, path, payload=None, version=None, error=None):
        key = f"case-{group}-{line}" if method != "GET" else None
        result = send(actor, status, method, path, payload, key, version, error=error)
        print("parity", group, line, status)
        return result

    def invalid(line, method, path, payload, field, code):
        data = request(line, writer, 422, method, path, payload, error="VALIDATION_ERROR")
        assert data["message"] == "Validation Failed"
        assert {"field": field, "code": code} in data["errors"]

    for line, field in [(217, "title"), (241, "description"), (263, "body")]:
        article = DRAFT["article"].copy()
        del article[field]
        invalid(line, "POST", ART, {"article": article}, "article." + field, field.upper() + "_REQUIRED")
    invalid(519, "POST", COMMENTS, {"comment": {}}, "comment.body", "COMMENT_BODY_REQUIRED")
    current = request(287, owner, 200, "GET", SLUG+"/edit")
    assert current["version"] == 1 and current["article"]["slug"] == "first"
    request(299, writer, 403, "GET", SLUG+"/edit", error="FORBIDDEN")
    request(310, owner, 404, "GET", missing+"/edit", error="ARTICLE_NOT_FOUND")
    patch = {"article": {"title": "Edited"}}
    for method, forbidden, absent, body in [("PUT", 345, 364, patch), ("DELETE", 396, 409, None)]:
        request(forbidden, writer, 403, method, SLUG, body, 1, "FORBIDDEN")
        request(absent, owner, 404, method, missing, body, 1, "ARTICLE_NOT_FOUND")
    for line, method in [(446, "POST"), (484, "DELETE")]:
        request(line, owner, 404, method, missing+"/favorite", error="ARTICLE_NOT_FOUND")
    request(538, writer, 404, "POST", missing+"/comments", TEXT, error="ARTICLE_NOT_FOUND")
    request(570, writer, 403, "DELETE", COMMENTS+"/1", error="FORBIDDEN")
    request(584, writer, 404, "DELETE", COMMENTS+"/999", error="COMMENT_NOT_FOUND")
    assert sql('SELECT count(*) FROM realworld."IdempotencyRecord"') == "0"
    obj = request(185, owner, 201, "POST", ART, DRAFT)
    assert obj["article"]["title"] == DRAFT["article"]["title"]
    slug = obj["article"]["slug"]
    changed = request(322, owner, 200, "PUT", SLUG, patch, 1)
    assert changed["version"] == 2 and changed["article"]["title"] == "Edited"
    assert request(423, writer, 200, "POST", FAVORITE)["article"]["favorited"]

    group = "profile"
    public = request(124, guest, 200, "GET", PROFILE)["profile"]
    assert public["username"] == "local_peer" and public["bio"] is None and not public["following"]
    for line, method, path in [(157, "GET", ""), (189, "POST", "/follow"), (224, "DELETE", "/follow")]:
        request(line, writer, 404, method, "/api/profiles/absent"+path, error="USER_NOT_FOUND")
    followed = request(169, writer, 200, "POST", FOLLOW)["profile"]
    assert followed["username"] == "local_peer" and followed["following"]
    assert request(138, writer, 200, "GET", PROFILE)["profile"]["following"]

    group = "article-list"
    def page(line, query, total, expected, actor=guest):
        data = request(line, actor, 200, "GET", ART + query)
        assert data["articlesCount"] == total
        assert [a["slug"] for a in data["articles"]] == expected
        return data["articles"]

    page(134, "", 2, [slug, "first"])
    page(148, "?tag=a", 1, [slug])
    page(161, "?author=local_peer", 2, [slug, "first"])
    articles = page(174, "?favorited=local_writer", 1, ["first"])
    assert articles[0]["favoritesCount"] == 1 and not articles[0]["favorited"]
    page(187, "?offset=1&limit=1", 2, ["first"])
    page(200, "?author=local_writer", 0, [])
    page(216, "/feed", 2, [slug, "first"], writer)
    page(230, "/feed?offset=1&limit=1", 2, ["first"], writer)
    page(243, "/feed", 0, [], owner)
    assert request(259, guest, 200, "GET", "/api/tags")["tags"] == ["a", "tag1", "tag2", "tag3"]

    group = "article"
    article = request(130, guest, 200, "GET", SLUG)["article"]
    assert article["slug"] == "first" and article["title"] == "Edited"
    assert article["author"]["username"] == "local_peer"
    # The upstream case at line 144 uses an anonymous request despite its title.
    assert request(144, guest, 200, "GET", SLUG)["article"]["author"]["following"] is False
    assert send(writer, 200, "GET", SLUG)["article"]["author"]["following"] is True
    request(162, guest, 404, "GET", missing, error="ARTICLE_NOT_FOUND")
    comments = request(174, guest, 200, "GET", COMMENTS)["comments"]
    assert len(comments) == 1 and comments[0]["body"] == "seed"
    assert comments[0]["author"]["username"] == "local_peer"
    assert request(193, guest, 200, "GET", ART+"/"+slug+"/comments")["comments"] == []
    assert request(209, guest, 200, "GET", missing+"/comments")["comments"] == []

    group = "sitemap"
    rows = request(95, guest, 200, "GET", "/api/sitemap")["articles"]
    assert [row["slug"] for row in rows] == [slug, "first"]
    group = "profile"
    unfollowed = request(203, writer, 200, "DELETE", FOLLOW)["profile"]
    assert unfollowed["username"] == "local_peer" and not unfollowed["following"]
    group = "article-edit"
    assert not request(460, writer, 200, "DELETE", FAVORITE)["article"]["favorited"]
    comment = request(498, writer, 200, "POST", COMMENTS, TEXT)["comment"]
    assert comment["body"] == TEXT["comment"]["body"]
    request(558, writer, 204, "DELETE", COMMENTS+"/"+str(comment["id"]))
    request(384, owner, 204, "DELETE", SLUG, version=2)
    assert send(guest, 200, "GET", "/api/tags")["tags"] == ["a"]
    send(owner, 204, "DELETE", ART+"/"+slug, key="last", version=1)
    group = "article-list"
    assert request(272, guest, 200, "GET", "/api/tags") == {"tags": []}
    group = "sitemap"
    assert request(109, guest, 200, "GET", "/api/sitemap") == {"articles": []}

    group = "user"
    user = request(134, writer, 200, "GET", SETTINGS)["user"]
    assert user["username"] == "local_writer" and user["email"] == "writer@example.invalid"
    assert user["bio"] == "日本語"
    invalid(215, "PUT", SETTINGS, {"user": {"email": "invalid-email"}}, "user.email", "EMAIL_INVALID")
    invalid(235, "PUT", SETTINGS, {"user": {"username": "ab"}}, "user.username", "USERNAME_TOO_SHORT")
    for line, values in [(159, {"username": "edited_writer", "bio": "profile update"}),
                         (189, {"email": "edited@example.invalid"})]:
        result = request(line, writer, 200, "PUT", SETTINGS, {"user": values})
        assert values.items() <= result["user"].items()
        assert values.items() <= send(writer, 200, "GET", SETTINGS)["user"].items()
    # A missing principal cannot authenticate in the real schema. The upstream
    # mock injects one and expects 404. Exercise the actual session boundary.
    sql("""UPDATE realworld."User" SET username='local_writer',email='writer@example.invalid' WHERE id=1;
           DELETE FROM realworld."RefreshToken" WHERE "userId"=1""")
    request(147, writer, 401, "GET", SETTINGS, error="UNAUTHORIZED")
    request(256, writer, 401, "PUT", SETTINGS, {"user": {"bio": "refused"}}, error="UNAUTHORIZED")
    assert sql('SELECT bio FROM realworld."User" WHERE id=1') == "profile update"

    provider = keys.oauth.provider
    provider.people = provider.people.copy()
    for index, (line, name) in enumerate([(111, "validuser123"), (123, "abc"), (135, "user_name_123")]):
        who = f"register{index}"
        provider.people[who] = (who, who+"@example.invalid")
        pending = Client(port).login(who, "/register")
        if index == 0:
            for case, payload, code in [(59, {}, "USERNAME_REQUIRED"), (72, {"username": ""}, "USERNAME_REQUIRED"),
                                        (85, {"username": "ab"}, "USERNAME_TOO_SHORT"),
                                        (98, {"username": "user@name"}, "USERNAME_INVALID_FORMAT")]:
                data = pending.request(REGISTER, 422, payload)
                assert data["message"] == "Validation Failed"
                assert {"field": "username", "code": code} in data["errors"]
                if case == 98:
                    assert len(data["errors"]) == 1
                print("parity auth", case, 422)
                if case == 72:
                    assert len(data["errors"]) >= 2 and all(e["field"] == "username" for e in data["errors"])
                    print("parity auth", 147, 422)
        registered = pending.request(REGISTER, 201, {"username": name})
        assert registered["username"] == name and set(registered) == {"username", "id", "email"}
        print("parity auth", line, 201)
    print("controller cases: real sessions, 10 writes, tag lifecycle, filters, pagination, registration OK")
