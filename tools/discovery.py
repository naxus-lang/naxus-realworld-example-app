"""Public discovery resources for the loopback gateway."""
from datetime import datetime
from functools import lru_cache
from pathlib import Path
import json
import os
import re
import subprocess
import threading
from urllib.parse import parse_qs, quote
from xml.etree.ElementTree import Element, SubElement, tostring

from locales import LANGUAGES

CARDS = threading.BoundedSemaphore(2)
COMPILE = threading.Lock()


def robots(origin):
    return f"User-agent: *\nAllow: /\nDisallow: /private/\nSitemap: {origin}/sitemap.xml\n".encode()


def sitemap(origin, api):
    status, mime, raw = api
    if status != 200 or (mime or "").split(";")[0] != "application/json" or len(raw) > 4194304:
        raise ValueError("public index unavailable")
    def unique(pairs):
        if len(pairs) != len(dict(pairs)):
            raise ValueError("duplicate field")
        return dict(pairs)
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict) or set(data) != {"articles"} or not isinstance(data["articles"], list):
        raise ValueError("invalid index")
    root = Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")

    def add(path, updated=None):
        for lang in LANGUAGES:
            url = SubElement(root, "url")
            SubElement(url, "loc").text = origin + "/" + lang + path
            if updated:
                SubElement(url, "lastmod").text = updated
    add("")
    add("/privacy-policy")
    seen = set()
    for item in data["articles"]:
        if not isinstance(item, dict) or set(item) != {"slug", "updatedAt"}:
            raise ValueError("invalid article")
        slug, stamp = item["slug"], item["updatedAt"]
        if (not isinstance(slug, str) or not slug or slug in (".", "..") or slug in seen
                or re.search(r"[/\\\x00-\x1f\x7f]", slug) or not isinstance(stamp, str)
                or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z", stamp)):
            raise ValueError("invalid slug or date")
        datetime.fromisoformat(stamp)
        add("/article/" + quote(slug, safe="").replace(".", "%2E"), stamp)
        seen.add(slug)
    if len(root) > 50000:
        raise ValueError("split the index before publication")
    return tostring(root, encoding="utf-8", xml_declaration=True)


def image(query, out):
    if len(query) > 4096:
        raise ValueError("card too large")
    fields = parse_qs(query, keep_blank_values=True, errors="strict", max_num_fields=2)
    if set(fields) - {"title", "tags"} or any(len(v) != 1 for v in fields.values()):
        raise ValueError("unexpected card fields")
    title = " ".join(fields.get("title", ["conduit"])[0].split())[:120] or "conduit"
    tags = " ".join(fields.get("tags", [""])[0].split())[:96].split(",")[:3]
    if not CARDS.acquire(timeout=3):
        raise TimeoutError
    try:
        return png(out, title, "   ".join("#" + t for t in tags if t))
    finally:
        CARDS.release()


@lru_cache(maxsize=8)
def png(out, title, tags):
    binary = out / "card"
    with COMPILE:
        if not binary.exists():
            subprocess.run(["swiftc", "-module-cache-path", out / "swift-cache",
                            Path(__file__).with_name("card.swift"), "-o", binary],
                           capture_output=True, check=True, timeout=60)
    return subprocess.run([binary], input=json.dumps(dict(title=title, tags=tags)).encode(),
                          env={"PATH": os.environ["PATH"]}, capture_output=True, check=True, timeout=5).stdout
