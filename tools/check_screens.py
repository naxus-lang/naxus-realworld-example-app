"""M27.8. Current client, same-origin gateway, local issuer, Native and isolated PostgreSQL."""
import argparse
import base64
import json
import os
from pathlib import Path

import boundaries
from check_shell import TRACE, held, run
from check_workspace import PROFILES, ROOT


def screens(web, db, ev, call, until, capture):
    def wait(expression):
        try:
            until(lambda: ev("Boolean(" + expression + ")"), 6)
        except AssertionError:
            print("Timeout", expression, ev("window.audit"), web.traffic[-5:], flush=True)
            raise

    def see(text):
        wait("document.body?.innerText.includes(" + json.dumps(text) + ")")

    def node(css):
        return "document.querySelector(" + json.dumps(css) + ")"

    def click(css):
        wait(node(css))
        ev(node(css) + ".click()")

    def input_value(css, value, event="input"):
        wait(node(css))
        ev("(()=>{const n=" + node(css) + ";n.value=" + json.dumps(value) +
           ";n.dispatchEvent(new Event('" + event + "',{bubbles:true}))})()")

    def idle():
        wait("document.querySelector('footer') && !document.querySelector('#busy')")
        assert ev("audit.errors===0 && audit.late===0"), ev("audit")

    def direct(path):
        loads = ev("Number(sessionStorage.loads||0)")
        call("Page.navigate", url=web.origin + "/ja" + ("" if path == "/" else path))
        wait(f"Number(sessionStorage.loads)>{loads} && document.querySelector('footer')")
        idle()

    def shot(name):
        if capture:
            data = call("Page.captureScreenshot", format="png")["result"]["data"]
            (capture / (name + ".png")).write_bytes(base64.b64decode(data))

    def count(method, path):
        return web.traffic.count((method, path))

    def rows(table):
        assert table in ("Favorite", "Follow", "Comment", "IdempotencyRecord")
        return int(db.sql(f'SELECT count(*) FROM realworld."{table}"'))

    def route(query):
        wait("location.search===" + json.dumps(query))
        idle()

    call("Emulation.setDeviceMetricsOverride", width=1140, height=930, deviceScaleFactor=1, mobile=False)
    call("Page.addScriptToEvaluateOnNewDocument", source=TRACE)
    db.sql("""UPDATE realworld."Article" SET tags=ARRAY['tag1','日本語 + &'] WHERE slug='first';
        INSERT INTO realworld."Article" (slug,title,description,body,tags,"userId")
        VALUES ('second','Second','新しい記事','別の本文',ARRAY['tag1'],2),
               ('third','Third','もう一つ','別の本文',ARRAY['tag2'],1)""")
    # Reproduce Chrome focusing a fresh document after registering listeners
    # but before the client starts. The deployed script itself stays intact.
    wait("document.querySelector('footer') && !document.querySelector('#busy')")
    checks = count("GET", "/api/auth/check-session")
    index = web.index
    marker = b'<script type="module" src="/main.mjs">'
    assert index.count(marker) == 1
    try:
        web.index = index.replace(marker, b"""<script type="module">
          window.earlyFocus = !document.querySelector('#app[data-start]')
          window.dispatchEvent(new Event('focus'))
          setTimeout(() => window.focusChecked = true, 180)
        </script>""" + marker)
        direct("/privacy-policy")
        wait("window.focusChecked")
        idle()
        assert ev("window.earlyFocus")
        assert count("GET", "/api/auth/check-session") == checks + 1
    finally:
        web.index = index
    print("pre-mount focus, exactly one initial check OK", flush=True)
    direct("/?tag=tag1&limit=1")
    see("全 2 件")
    see("Second")
    loads = ev("sessionStorage.loads")
    click("#next")
    route("?tag=tag1&offset=1&limit=1")
    see("First")
    ev("history.back()")
    route("?tag=tag1&limit=1")
    see("Second")
    ev("history.forward()")
    route("?tag=tag1&offset=1&limit=1")
    click("#previous")
    route("?tag=tag1&offset=0&limit=1")
    click(".topic")
    route("?tag=tag1")
    input_value("#tag", "日本語 + &")
    click("#search")
    see("全 1 件")
    assert ev("new URLSearchParams(location.search).get('tag')==='日本語 + &'")
    input_value("#limit", "1.00000000000000001")
    click("#search")
    see("半角整数")
    click("#all")
    route("")
    see("全 3 件")
    assert ev("sessionStorage.loads") == loads
    click("#feed")
    route("?type=feed")
    see("ログインが必要")
    click(".brand")
    route("")
    see("全 3 件")
    shot("catalog")
    print("direct tag, Unicode query, pagination, popstate, same-path clear, invalid limit, guest feed OK", flush=True)

    click("a[href='/ja/login']")
    click(".login .primary")
    click("#writer")
    wait("document.querySelector('.session-name')?.textContent==='local_writer'")
    idle()
    direct("/article/first")
    wait(node("#comment"))
    assert not ev("document.querySelector('.reader').innerText.includes('編集画面へ')")
    click(".follow-toggle")
    see("フォロー解除")
    idle()
    assert rows("Follow") == 1
    click(".favorite-toggle")
    see("お気に入り解除")
    idle()
    assert rows("Favorite") == 1
    click(".brand")
    click("#feed")
    route("?type=feed")
    see("全 2 件")
    click(".session-name")
    wait("location.pathname==='/ja/profile/local_writer'")
    click("#favorites")
    route("?tab=favorites")
    see("First")
    shot("profile")
    click(".catalog .favorite-toggle")
    see("全 0 件")
    idle()
    assert rows("Favorite") == 0
    ev("history.back()")
    route("")
    see("Third")
    direct("/profile/local_peer?tab=posts&limit=1")
    see("全 2 件")
    click(".follow-toggle")
    idle()
    wait("document.querySelector('.follow-toggle')?.textContent.includes('フォローする')")
    assert rows("Follow") == 0
    print("follow, feed total, favorite, profile tabs + back, 200 unfavorite, unfollow OK", flush=True)

    direct("/article/first")
    path = "/api/articles/first/comments"
    click("#post-comment")
    see("コメントは必須")
    input_value("#comment", "　 ")
    click("#post-comment")
    see("コメントを入力")
    input_value("#comment", "入力")
    ev(node("#comment") + ".focus()")
    call("Input.imeSetComposition", text="変換", selectionStart=2, selectionEnd=2)
    click("#post-comment")
    assert count("POST", path) == 0
    call("Input.insertText", text="確定")
    wait(node("#comment") + ".value.includes('確定')")
    click("#post-comment")
    see("1 件のコメント")
    idle()
    assert rows("Comment") == 1
    assert ev(node("#comment") + ".value===''")
    assert "確定" in db.sql('SELECT body FROM realworld."Comment"')
    assert not ev("document.body.innerText.includes('コメントは必須')")
    assert not ev("!!document.querySelector('.response')")
    shot("detail")
    click(".remove-comment")
    see("0 件のコメント")
    idle()
    assert rows("Comment") == 0
    print("required, whitespace, Chrome IME composing blocked + commit, integer comment + 204 delete OK", flush=True)

    click("a[href='/ja/settings']")
    wait(node("#settings-name") + "?.value==='local_writer'")
    input_value("#settings-name", "x")
    assert ev(node("#save-settings") + ".disabled")
    input_value("#settings-name", "local_peer")
    input_value("#settings-bio", "保持する入力")
    click("#save-settings")
    see("そのユーザー名は使用されています")
    assert ev(node("#settings-bio") + ".value==='保持する入力'")
    input_value("#settings-name", "local_renamed")
    input_value("#bio-mode", "null", "change")
    input_value("#image-mode", "empty", "change")
    click("#save-settings")
    wait("document.querySelector('.session-name')?.textContent==='local_renamed'")
    idle()
    assert db.sql("""SELECT username='local_renamed' AND bio IS NULL AND image='' AND email='writer@example.invalid'
                  FROM realworld."User" WHERE id=1""") == "t"
    assert rows("IdempotencyRecord") == 7
    assert not ev("!!document.querySelector('.response')")
    shot("preferences")
    print("name validation, conflict retained input, rename, omitted email, null bio, empty image, 7 records OK", flush=True)
    def interrupted(method, target, selector, review, leave=False):
        before = count(method, target)
        reads = count("GET", review)
        records = rows("IdempotencyRecord")
        with held(web, target, method) as sent:
            click(selector)
            assert sent.wait(6)
            assert rows("IdempotencyRecord") == records + 1
            if leave:
                click("footer a[href='/ja/privacy-policy']")
                wait("location.pathname==='/ja/privacy-policy'")
            else:
                click(".stop-change")
            see("送信結果は未確認")
            idle()
        assert count("GET", review) > reads
        if leave:
            ev("history.back()")
            wait(node(".retry-change"))
            idle()
        assert count(method, target) == before + 1
        assert ev("Object.keys(sessionStorage).filter(k=>k.startsWith('rw.change.')).length===1")
        if target.endswith("/comments") and not leave:
            assert ev(node("#comment") + ".value==='入力保持'")
            input_value("#comment", "次の入力")
        click(".retry-change")
        idle()
        wait("!document.querySelector('.retry-change,.stop-change')")
        assert count(method, target) == before + 2
        assert rows("IdempotencyRecord") == records + 1
        assert ev("!Object.keys(sessionStorage).some(k=>k.startsWith('rw.change.'))")
        print(method, target, "committed, interrupted, GET, explicit replay, one record OK", flush=True)

    direct("/article/first")
    favorite = "/api/articles/first/favorite"
    follow = "/api/profiles/local_peer/follow"
    interrupted("POST", favorite, ".favorite-toggle", "/api/articles/first", True)
    interrupted("DELETE", favorite, ".favorite-toggle", "/api/articles/first")
    interrupted("POST", follow, ".follow-toggle", "/api/profiles/local_peer")
    interrupted("DELETE", follow, ".follow-toggle", "/api/profiles/local_peer", True)
    input_value("#comment", "入力保持")
    interrupted("POST", path, "#post-comment", path)
    assert rows("Comment") == 1 and ev(node("#comment") + ".value==='次の入力'")
    comment_id = int(db.sql('SELECT id FROM realworld."Comment"'))
    interrupted("DELETE", path + "/" + str(comment_id), ".remove-comment", path, True)
    assert rows("Comment") == rows("Favorite") == rows("Follow") == 0
    click("a[href='/ja/settings']")
    input_value("#settings-bio", "再送後")
    interrupted("PUT", "/api/user", "#save-settings", "/api/user")
    assert db.sql('SELECT bio FROM realworld."User" WHERE id=1') == "再送後"
    assert rows("IdempotencyRecord") == 14
    print("all 7 lost responses, including back + restoration, no automatic writes OK", flush=True)

    direct("/article/first")
    before = count("POST", path)
    input_value("#comment", "確認前に取消")
    with held(web, "/api/auth/me") as preparing:
        click("#post-comment")
        assert preparing.wait(5)
        click(".stop-change")
        see("送信していません")
        idle()
    assert count("POST", path) == before
    assert ev(node("#comment") + ".value==='確認前に取消'")
    # A retained request cannot use another user's authorization, even if
    # the other account now owns the same display name.
    with held(web, path, "POST") as sent:
        click("#post-comment")
        assert sent.wait(6)
        click(".stop-change")
        wait(node(".retry-change"))
        idle()
    db.sql("""UPDATE realworld."User" SET username='new_owner_name' WHERE id=1;
              UPDATE realworld."User" SET username='local_renamed' WHERE id=2;""")
    other = call("Target.createTarget", url=web.origin + "/api/auth/login/google")["result"]["targetId"]
    try:
        channel = call("Target.attachToTarget", targetId=other, flatten=False)["result"]["sessionId"]
        logins = count("GET", "/api/auth/callback")
        def peer():
            message = json.dumps(dict(id=1, method="Runtime.evaluate",
                                      params={"expression":"document.getElementById('peer')?.click()"}))
            call("Target.sendMessageToTarget", sessionId=channel, message=message)
            return count("GET", "/api/auth/callback") > logins
        until(peer, 6)
        until(lambda: db.sql('SELECT count(*) FROM realworld."RefreshToken" WHERE "userId"=2') == "1")
    finally:
        call("Target.closeTarget", targetId=other)
    call("Page.bringToFront")
    ev("window.dispatchEvent(new Event('focus'))")
    wait("!document.querySelector('.retry-change') && document.querySelector('#comment')?.value===''")
    idle()
    assert not ev("!!document.querySelector('.remove-comment')")
    assert count("POST", path) == before + 1
    assert rows("Comment") == 1
    print("cancelled preflight, same-name second Chrome tab, old draft + replay unavailable OK", flush=True)

    direct("/?limit=2")
    # The focus event after closing a different target is debounced by
    # index.html. Finish that real check before injecting one-shot fixtures.
    reads = count("GET", "/api/auth/me")
    ev("window.dispatchEvent(new Event('focus'))")
    until(lambda: count("GET", "/api/auth/me") > reads, 6)
    idle()
    wait("document.querySelectorAll('.catalog article').length===2")
    web.faults["/api/articles"] = (200, b'{"articlesCount":1.00000000000000001,"articles":[]}')
    click(".reload")
    see("応答形式が正しくありません")
    assert ev("document.querySelectorAll('.catalog article').length") == 2
    article = {"author":{"bio":None, "image":None, "username":"author","following":False},
               "favorited":False,"favoritesCount":0,"updatedAt":"", "createdAt":"", "tagList":[],
               "slug":"bad","title":"must not render","description":None,"body":"body"}
    web.faults["/api/articles"] = (200, json.dumps(dict(articlesCount=2, articles=[article, article])).encode())
    click(".reload")
    idle()
    see("応答形式が正しくありません")
    assert not ev("document.body.innerText.includes('must not render')")
    click(".reload")
    see("全 3 件")
    idle()
    with held(web, "/api/articles") as late:
        click("#next")
        assert late.wait(6)
        ev("history.back()")
        route("?limit=2")
    idle()
    see("Third")
    assert not ev("document.body.innerText.includes('must not render')")
    print("strict decimal, duplicate slug rejected, late page ignored on back OK", flush=True)

    click("a[href='/ja/editor']")
    wait(node("#title"))
    assert ev(node(".submit") + ".disabled")
    for css, value in [("#title","日本語の投稿"),("#description","紹介"),("#body","本文"),("#newTag","  tag3 ")]:
        input_value(css, value)
    click(".editor form button")
    input_value("#newTag", "tag3")
    click(".editor form button")
    assert ev("document.querySelectorAll('.draft-tags li').length") == 1
    click(".draft-tags button")
    input_value("#newTag", " 調査 ")
    click(".submit")
    see("HTTP 201")
    assert db.sql("""SELECT tags[1] FROM realworld."Article" WHERE title='日本語の投稿'""") == "調査"
    click(".open-detail")
    wait("location.pathname.startsWith('/ja/article/')")
    see("編集画面へ")
    click(".reader .edit-link")
    wait(node("#editTitle"))
    input_value("#editTitle", "別の版")
    click(".edit .submit")
    see("HTTP 200 更新応答")
    click(".remove")
    see("HTTP 204")
    idle()
    assert db.sql("""SELECT count(*) FROM realworld."Article" WHERE title IN ('別の版','日本語の投稿')""") == "0"
    print("required article form, tags trim/dedup/remove, detail, owner update and delete OK", flush=True)
    direct("/article/first")
    wait(node("#comment"))
    input_value("#comment", "未確定のまま")
    # A transport 503 without a committed record is indistinguishable
    # from a committed result until the user elects to retry.
    web.faults[path] = (503, b'{"errorCode":"RESULT_UNKNOWN","message":"unknown"}')
    n = count("POST", path)
    records = rows("IdempotencyRecord")
    click("#post-comment")
    wait(node(".retry-change"))
    idle()
    assert count("POST", path) == n + 1 and rows("IdempotencyRecord") == records
    assert ev(node("#comment") + ".value==='未確定のまま'")
    ev("(()=>{const k=Object.keys(sessionStorage).find(k=>k==='rw.change.1.fixture-peer-id');"
       "const v=JSON.parse(sessionStorage.getItem(k));v.until=1;sessionStorage.setItem(k,JSON.stringify(v))})()")
    click(".retry-change")
    see("再送できません")
    assert count("POST", path) == n + 1
    click(".discard-change")
    assert ev(node("#comment") + ".value==='未確定のまま'")
    with held(web, "/api/auth/me") as verified:
        click("#post-comment")
        assert verified.wait(6)
        db.sql("""UPDATE realworld."RefreshToken" SET "expiresAt"=now() - interval '1 day'""")
    see("未ログイン")
    idle()
    assert count("POST", path) == n + 2
    assert rows("IdempotencyRecord") == records and rows("Comment") == 1
    assert not ev("!!document.querySelector('#comment,.retry-change')")
    print("503 draft, expired tab record, access revoked between preflight and write, no effect OK", flush=True)
    call("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=1, mobile=True)
    click(".brand")
    wait(node(".catalog article"))
    idle()
    wait("document.documentElement.scrollWidth<=innerWidth")
    shot("mobile-list")
    print("390px article list, errors + late notifications both zero", ev("audit"), flush=True)
    assert not web.timeouts


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    parser.add_argument("--screenshots", type=Path)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    boundaries.check(ROOT)
    for profile in PROFILES:
        run(profile, args, screens, "screens")
        if args.quick:
            break
