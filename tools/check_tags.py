"""Run the JS application against the Native endpoint, including interrupted requests."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import runpy
import socket
import sys
from tempfile import TemporaryDirectory
import threading

import boundaries
from check_workspace import PROFILES, ROOT, build, copy_workspace
from tags_server import Gateway, gateway, get, native

NORMAL = ["tag1", "tag2", "tag3"]
MIME = "application/json; charset=utf-8"
UNICODE = ["日本語", "𠮷", "z", "A", "é", "日本語", "e\u0301", "\uE000", "a", ""]
ORDERED = ["", "A", "a", "e\u0301", "z", "é", "日本語", "𠮷", "\uE000"]


def payload(tags):
    return json.dumps({"tags": tags}, ensure_ascii=False).encode()


class Faults(Gateway):
    """The application and its compiled JS are never rewritten to simulate faults."""
    def do_GET(self):
        if self.path != "/api/tags":
            return super().do_GET()
        fault = self.server.fault
        if fault is None:
            return super().do_GET()
        if fault == "disconnect":
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if isinstance(fault, Delay):
            return fault.reply(self)
        self.reply(*fault)


class Delay:
    def __init__(self, partial, raw, status=200):
        self.status = status
        self.raw = raw
        self.partial = partial
        self.started = threading.Event()
        self.finish = threading.Event()
        self.done = threading.Event()

    def reply(self, handler):
        raw = self.raw
        try:
            if self.partial:
                handler.send_response(self.status)
                handler.send_header("Content-Type", MIME)
                handler.send_header("Content-Length", str(len(raw)))
                handler.end_headers()
                handler.wfile.write(raw[:5])
                handler.wfile.flush()
            self.started.set()
            if not self.finish.wait(30):
                raise TimeoutError("delayed response")
            if self.partial:
                handler.wfile.write(raw[5:])
            else:
                handler.reply(self.status, MIME, raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            self.done.set()


@contextmanager
def hold(server, partial=False, raw=None, status=200):
    delay = Delay(partial, payload(["stale"]) if raw is None else raw, status)
    server.fault = delay
    try:
        yield delay
    finally:
        delay.finish.set()
        assert delay.done.wait(5)
        server.fault = None


def observe_abort(ev):
    # Record real abort events without replacing the fetch response or handler.
    ev("""window.aborts=0;window.reading=false;window.originalFetch=window.fetch;
          window.fetch=(url,options)=>{
            options.signal.addEventListener("abort",()=>window.aborts++,{once:true});
            window.reading=false;
            const result=originalFetch(url,options);
            result.then(response=>{
              const text=response.text.bind(response);
              response.text=()=>{window.reading=true;return text()};
            },()=>{});
            return result;
          };true""")


def assert_native(port, expected):
    status, mime, data = get(port)
    assert status == 200 and mime.split(";")[0] == "application/json", (status, mime, data)
    assert json.loads(data) == {"tags": expected}, data
    assert get(port, "/api/tags/other")[0] == 404


def browser(root, profile, port, tab, until, chrome):
    with gateway(root, profile, port, Faults) as web:
        web.fault = None
        with tab(chrome, root / "chrome", web.origin + "/ja") as ev:
            def wait(condition, seconds=10):
                try:
                    until(lambda: ev(condition), seconds)
                except AssertionError:
                    print(profile, condition, ev("document.body.innerText"), flush=True)
                    raise

            def click(label):
                ev(f"[...document.querySelectorAll('button')].find(b=>b.textContent==={json.dumps(label)}).click()")

            def check(message, items):
                wait(f'document.querySelector(".feed aside [role=status]")?.textContent === {json.dumps(message)}')
                assert ev("[...document.querySelectorAll('li')].map(e=>e.textContent)") == items
                assert ev("[...document.querySelectorAll('button')].every(b=>b.textContent!=='取消')")

            def success(items):
                check(f"{len(items)} 件" if items else "タグはありません", items)

            def settle():
                # Observe a full render after the delayed server write.
                ev("window.settled=false;requestAnimationFrame(()=>requestAnimationFrame(()=>window.settled=true))")
                wait("window.settled")

            success(NORMAL)
            # Recompile only disposable Native inputs, retaining the same JS,
            # document and request path across all three actual HTTP replies.
            for values, expected in [([], []), (UNICODE, ORDERED)]:
                with source_case(profile, values) as alternative:
                    assert_native(alternative, expected)
                    web.api = alternative
                    click("再取得")
                    success(expected)
            web.api = port
            kept = ["同じ", 'a:"b\\c', "", "e\u0301", "𠮷", "同じ", "改行\nあり", "<strong>"]
            web.fault = (200, MIME, json.dumps({"tags": kept}).encode())
            click("再取得")
            success(kept)
            assert ev("document.querySelectorAll('li strong').length") == 0
            ev("window.previousRows=[...document.querySelectorAll('li')]")
            cases = [
                ('{}', "missing tags"), ('{"tags":null}', "expected array: tags"),
                ('{"tags":{}}', "expected array: tags"), ('{"tags":"a"}', "expected array: tags"),
                ('[{"tags":[]}]', "expected object"), ('[]', "expected object"),
                ('null', "expected object"), ('42', "expected object"),
                ('{"tags":[],"extra":0}', "unknown field"),
                ('{"tags":[],"__proto__":{}}', "unknown field"),
                (r'{"tags":null,"ta\u0067s":[]}', "duplicate field"),
                (r'{"tags":["\ud842"]}', "expected string: tags[0]"),
                ('{"tags":', "invalid JSON"), ('{"tags":[]}x', "invalid JSON"),
                ('{"tags":["a\nb"]}', "invalid JSON"), ('', "invalid JSON"),
            ]
            for bad in (7, None, False, [], {}):
                for index in range(3):
                    values = ["a", "b", "c"]
                    values[index] = bad
                    cases.append((payload(values).decode(), f"expected string: tags[{index}]"))
            for raw, reason in cases:
                web.fault = (200, MIME, raw.encode())
                click("再取得")
                check(f"応答形式が正しくありません（{reason}）", kept)
                assert ev("previousRows.every((el,i)=>document.querySelectorAll('li')[i]===el)")
            for fault, message in [
                ((200, "text/plain", payload([])), "応答形式が正しくありません"),
                ((500, MIME, b'{"errorCode":"INTERNAL_SERVER_ERROR","message":"An unexpected error occurred"}'),
                 "取得に失敗しました（HTTP 500）"),
                ((422, MIME, b'{"errorCode":"VALIDATION_ERROR","message":"Validation Failed",'
                             b'"errors":[{"field":"offset","code":"offset must not be less than 0"}]}'), "取得に失敗しました（HTTP 422）"),
                ("disconnect", "通信に失敗しました"),
            ]:
                web.fault = fault
                click("再取得")
                check(message, kept)
            print(profile, len(cases), "invalid bodies, wrong MIME, 500, 422 and disconnect retained all rows", flush=True)

            observe_abort(ev)
            for count, partial in enumerate((False, True), 1):
                with hold(web, partial) as delay:
                    click("再取得")
                    assert delay.started.wait(5)
                    if partial:
                        wait("window.reading")
                    click("取消")
                    check("取得を取り消しました", kept)
                    assert ev("aborts") == count
                settle()
                check("取得を取り消しました", kept)
            with hold(web) as delay:
                click("再取得")
                assert delay.started.wait(5)
                web.fault = None
                click("再取得")
                success(NORMAL)
                assert ev("aborts") == 3
            settle()
            success(NORMAL)
            with hold(web, True) as delay:
                click("再取得")
                assert delay.started.wait(5)
                wait("window.reading")
                click("タグを閉じる")
                wait("!document.querySelector('app-tags')")
                assert ev("aborts") == 4
                web.fault = None
                click("タグを開く")
                success(NORMAL)
            settle()
            success(NORMAL)
            with hold(web, True) as delay:
                click("再取得")
                assert delay.started.wait(5)
                wait("window.reading")
                wait("window.aborts === 5", seconds=20)
                check("通信に失敗しました", NORMAL)
            settle()
            check("通信に失敗しました", NORMAL)
            web.fault = (200, MIME, payload([]))
            click("再取得")
            success([])
            print(profile, "cancel before headers and during body, replacement, disposal, timeout and recovery OK", flush=True)


@contextmanager
def source_case(profile, values):
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        copy_workspace(root, fixture=False)
        source = root / "apps/server/tags/tag-source.nx"
        original = source.read_text()
        start = original.index("    values.add(")
        end = original.index("    return this.sorted", start)
        inputs = "".join(f'    values.add("{value}");\n' for value in values)
        source.write_text(original[:start] + inputs + original[end:])
        with native(root, profile) as port:
            yield port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=Path, default=ROOT.parent / "naxus/compiler")
    parser.add_argument("--chrome", default=os.environ.get("CHROME", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"))
    args = parser.parse_args()
    bootstrap = args.compiler.resolve() / "scripts/bootstrap"
    sys.path.insert(0, str(bootstrap))
    dev = runpy.run_path(str(bootstrap / "test-dev.py"))
    boundaries.check(ROOT)
    for profile in PROFILES:
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            copy_workspace(root, fixture=False)
            build(root, "client", profile)
            with native(root, profile) as port:
                assert_native(port, NORMAL)
                browser(root, profile, port, dev["tab"], dev["until"], args.chrome)
            print(profile, "Native GET /api/tags normal, empty, Unicode, unique UTF-16 order OK", flush=True)


if __name__ == "__main__":
    main()
