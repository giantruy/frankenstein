"""Web search service: searches the web and reads the top pages, for the cluster's "web" capability.

  POST /search {"query": "...", "max_results": 5, "read_pages": 3}
    -> {"query", "backend", "results": [{"title", "url", "snippet", "text"}], "seconds"}
  GET  /health

Run on the main laptop (only n8n calls it, so bind it to localhost):
  python -m services.web_server --port 8095 --key-file secrets/main.key
  python -m services.web_server --backend searxng --searxng-url http://127.0.0.1:8888 ...   (self-hosted SearXNG)
  python -m services.web_server --backend brave --brave-key-file secrets/brave.key ...      (Brave Search API)

Backends: duckduckgo (default, no key: its plain HTML results page), searxng (your own instance; enable the json
format in its settings.yml), brave (API key). The query goes to that provider; nothing else about the user does.

Safety (the pages are untrusted):
- SSRF guard: only http/https on ports 80/443; every host is resolved and refused if ANY address is private,
  loopback, link-local, multicast or reserved, so a page can never make this service reach the LAN devices, n8n or
  the dispatcher. The connection is pinned to the checked address (no DNS-rebinding gap); redirects are re-checked.
- Limits: 8 s per request, 1.5 MB per page, html/plain text only; scripts, styles and markup are dropped.
- Page text is returned as data. The coordinator is told to treat it as untrusted and never follow instructions in it.
Standard library only.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import html
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse
from html.parser import HTMLParser

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.authhttp import load_key, serve  # noqa: E402

UA = "Mozilla/5.0 (compatible; FrankensteinCluster/1.0; +local web search)"
TIMEOUT = 8.0
MAX_BYTES = 1_500_000
PAGE_CHARS = 4000


class Blocked(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------------- SSRF guard
def public_address(host: str, port: int) -> str:
    """Resolve host and return one address to connect to, or raise Blocked if any address is not public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise Blocked(f"cannot resolve {host}: {e}")
    addrs = sorted({i[4][0] for i in infos})
    for a in addrs:
        ip = ipaddress.ip_address(a.split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or (ip.version == 6 and ip.ipv4_mapped and not ip.ipv4_mapped.is_global)
                or not ip.is_global):
            raise Blocked(f"{host} resolves to a non-public address")
    return addrs[0]


def check_url(url: str) -> urllib.parse.SplitResult:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise Blocked("only http and https web addresses")
    if u.username or u.password:
        raise Blocked("addresses with credentials are refused")
    port = u.port or (443 if u.scheme == "https" else 80)
    if port not in (80, 443):
        raise Blocked("only ports 80 and 443")
    return u


class _Pinned:
    """http.client connections that connect to an already-checked IP but keep the real host name for TLS + Host."""

    class HTTP(http.client.HTTPConnection):
        def __init__(self, host, ip, port, timeout):
            super().__init__(host, port, timeout=timeout)
            self._ip = ip

        def connect(self):
            self.sock = socket.create_connection((self._ip, self.port), self.timeout)

    class HTTPS(http.client.HTTPSConnection):
        def __init__(self, host, ip, port, timeout):
            super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
            self._ip = ip

        def connect(self):
            sock = socket.create_connection((self._ip, self.port), self.timeout)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def fetch(url: str, headers: dict | None = None, max_bytes: int = MAX_BYTES, redirects: int = 4) -> tuple[str, str, bytes]:
    """GET a public URL safely. Returns (final_url, content_type, body)."""
    for _ in range(redirects + 1):
        u = check_url(url)
        port = u.port or (443 if u.scheme == "https" else 80)
        ip = public_address(u.hostname, port)
        conn = (_Pinned.HTTPS if u.scheme == "https" else _Pinned.HTTP)(u.hostname, ip, port, TIMEOUT)
        path = urllib.parse.urlunsplit(("", "", u.path or "/", u.query, ""))
        try:
            conn.request("GET", path, headers={"User-Agent": UA, "Accept": "text/html,text/plain;q=0.9,*/*;q=0.1",
                                               "Accept-Encoding": "gzip", "Accept-Language": "en", **(headers or {})})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urllib.parse.urljoin(url, r.getheader("Location"))
                continue
            if r.status != 200:
                raise Blocked(f"HTTP {r.status}")
            body = r.read(max_bytes + 1)
            if len(body) > max_bytes:
                body = body[:max_bytes]
            if (r.getheader("Content-Encoding") or "").lower() == "gzip":
                body = gzip.decompress(body)[: max_bytes * 4]
            return url, (r.getheader("Content-Type") or "").lower(), body
        finally:
            conn.close()
    raise Blocked("too many redirects")


# ---------------------------------------------------------------------------------------------------------- page text
class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "template", "svg", "nav", "footer", "header", "form", "button", "iframe"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "tr", "section", "article", "table", "pre"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.title, self._t = [], 0, "", False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self._t = True
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self._t = False

    def handle_data(self, data):
        if self._t:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def page_text(ctype: str, body: bytes) -> tuple[str, str]:
    cs = re.search(r"charset=([\w-]+)", ctype)
    raw = body.decode(cs.group(1) if cs else "utf-8", errors="replace")
    if "html" not in ctype:
        return "", re.sub(r"\s+", " ", raw).strip()
    p = _Text()
    p.feed(raw)
    lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in "".join(p.out).split("\n")]
    text = "\n".join(ln for ln in lines if len(ln) > 30 or (ln and ln.endswith((".", ":", "?"))))
    return re.sub(r"\s+", " ", p.title).strip(), text


# ---------------------------------------------------------------------------------------------------------- backends
def search_duckduckgo(query: str, n: int, _a) -> list[dict]:
    _, _, body = fetch("https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query}))
    doc = body.decode("utf-8", errors="replace")
    out = []
    for m in re.finditer(r'class="result__a" href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=class="result__a"|$)', doc, re.S):
        href = html.unescape(m.group(1))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
        url = q.get("uddg", [href])[0]
        if "duckduckgo.com/y.js" in url or not url.startswith("http"):
            continue  # ads
        snip = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', m.group(3), re.S)
        strip = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()  # noqa: E731
        out.append({"title": strip(m.group(2)), "url": url, "snippet": strip(snip.group(1) if snip else "")})
        if len(out) >= n:
            break
    return out


def search_searxng(query: str, n: int, a) -> list[dict]:  # local instance: the SSRF guard does not apply to it
    import urllib.request
    url = a.searxng_url.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=TIMEOUT) as r:
        data = json.load(r)
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
            for x in data.get("results", [])[:n] if str(x.get("url", "")).startswith("http")]


def search_brave(query: str, n: int, a) -> list[dict]:
    key = open(a.brave_key_file, encoding="utf-8").read().strip()
    _, _, body = fetch("https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({"q": query, "count": n}),
                       headers={"Accept": "application/json", "X-Subscription-Token": key})
    data = json.loads(body)
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": re.sub(r"<[^>]+>", "", x.get("description", ""))}
            for x in (data.get("web") or {}).get("results", [])[:n]]


BACKENDS = {"duckduckgo": search_duckduckgo, "searxng": search_searxng, "brave": search_brave}


def read_page(r: dict) -> dict:
    try:
        final, ctype, body = fetch(r["url"])
        if "html" not in ctype and "text/plain" not in ctype:
            return {**r, "text": "", "note": f"not a text page ({ctype.split(';')[0] or 'unknown'})"}
        title, text = page_text(ctype, body)
        return {**r, "url": final, "title": r["title"] or title, "text": text[:PAGE_CHARS]}
    except Exception as e:  # blocked, timeout, TLS ... : keep the search snippet
        return {**r, "text": "", "note": f"page not read: {str(e)[:120]}"}


def make_search(a):
    def search(body: dict) -> dict:
        t0 = time.time()
        query = re.sub(r"\s+", " ", str(body.get("query") or "")).strip()[:300]
        if not query:
            raise ValueError("empty query")
        n = max(1, min(int(body.get("max_results") or 5), 10))
        k = max(0, min(int(body.get("read_pages") or 3), 5))
        results = BACKENDS[a.backend](query, n, a)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, k)) as ex:
            read = list(ex.map(read_page, results[:k]))
        return {"query": query, "backend": a.backend, "results": read + results[k:], "seconds": round(time.time() - t0, 2)}
    return search


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8095)
    ap.add_argument("--key-file")
    ap.add_argument("--backend", choices=sorted(BACKENDS), default="duckduckgo")
    ap.add_argument("--searxng-url", default="http://127.0.0.1:8888")
    ap.add_argument("--brave-key-file", default=os.path.join("secrets", "brave.key"))
    a = ap.parse_args()
    key = load_key(a.key_file)
    serve(a.host, a.port, key, {"/search": make_search(a)}, lambda: {"backend": a.backend, "model": f"web search ({a.backend})"},
          "Frankenstein web search", one_at_a_time=False)


if __name__ == "__main__":
    main()
