"""Guest-only timer control. Same server bundle and settings. Do not pool with the main run."""
from hashlib import sha256
from itertools import permutations
import re

from chrome import visit, chrome
from prepare import checksum


def control(fixed, emit):
    assert "const MIN_DISPLAY_TIME = 300;" in (
        fixed/"apps/client/src/modules/spinner/spinner.facade.ts").read_text()
    entries = {}
    for lang in ("ja", "en"):
        source, = (fixed/"apps/client/dist/local/browser"/lang).glob("main-*.js")
        body = source.read_bytes()
        pattern = rb"var ([A-Za-z0-9_$]+)=300;(?=.{0,430}withSpinner\(.{0,160}minTimer:[A-Za-z0-9_$]+\(\1\))"
        matches = list(re.finditer(pattern, body))
        assert len(matches) == 1
        start = matches[0].end()-4
        altered = body[:start]+b"  0"+body[start+3:]
        assert body[start:start+3] == b"300"
        entries["/"+lang+"/"+source.name] = (body, altered)
        emit("control", lang, source=checksum(source), adjusted=sha256(altered).hexdigest(), offset=start)
    return entries


def sensitivity(versions, fixed, emit):
    entries = control(fixed, emit)
    with chrome() as browser:
        orders = list(permutations(("angular", "zero", "naxus")))
        for i in range(-1, len(orders)):
            for lang in ("ja", "en"):
                for pos, name in enumerate(orders[i]):
                    s = versions["naxus" if name == "naxus" else "angular"]
                    s.control = entries if name == "zero" else {}
                    s.substitutions = 0
                    data = visit(browser, s, lang, False, True)
                    assert s.substitutions == int(name == "zero")
                    emit("sensitivity", lang, variant=name, pos=pos, i=i, **data)
            print("timer", i, flush=True)
