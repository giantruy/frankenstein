"""Web security of the dispatcher's pages and API (no devices, no n8n): py tests/test_web_security.py

Checks: security headers + CSP on pages, DNS-rebinding host check, CSRF (JSON only, same origin), upload type
allowlist, uploaded files never served as active content, request size limit.
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import sys
import threading
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from frankenstein.common import load_config  # noqa: E402
from frankenstein import dispatcher as D  # noqa: E402

ok_all = True


def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))


def req(method, path, body=None, headers=None, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Host": f"127.0.0.1:{PORT}", **({"Content-Type": "application/json"} if body is not None else {}), **(headers or {})}
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    out = r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    c.close()
    return out


cfg = load_config(os.path.join(ROOT, "config", "frankenstein.cluster.json"))
cfg["coordinator"]["provider"] = "offline-rules"
hub = D.Hub(cfg)
srv = ThreadingHTTPServer(("127.0.0.1", 0), D.make_handler(hub))
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

# pages: hardening headers
st, h, _ = req("GET", "/")
check("simple view loads", st == 200)
check("page has a Content-Security-Policy without inline script", "script-src 'self'" in h.get("content-security-policy", "")
      and "unsafe-inline" not in h.get("content-security-policy", "").split("style-src")[0])
check("page refuses framing", h.get("x-frame-options") == "DENY" and "frame-ancestors 'none'" in h.get("content-security-policy", ""))
check("nosniff + no referrer", h.get("x-content-type-options") == "nosniff" and h.get("referrer-policy") == "no-referrer")
st, h, _ = req("GET", "/ui/ask.js")
check("scripts served as JavaScript", h.get("content-type", "").startswith("text/javascript"))

# DNS rebinding
check("unknown host name refused", req("GET", "/api/state", headers={"Host": "evil.example:8700"})[0] == 421)
check("IP address host allowed", req("GET", "/api/state", headers={"Host": f"10.0.0.5:{PORT}"})[0] == 200)
check("localhost allowed", req("GET", "/api/state", headers={"Host": f"localhost:{PORT}"})[0] == 200)
check("IPv6 loopback allowed", req("GET", "/api/state", headers={"Host": f"[::1]:{PORT}"})[0] == 200)

# CSRF
q = {"question": "hello", "options": {"mode": "general"}}
check("form-encoded POST refused", req("POST", "/api/runs", raw=b"question=x",
                                       headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 415)
check("text/plain POST refused", req("POST", "/api/runs", raw=json.dumps(q).encode(), headers={"Content-Type": "text/plain"})[0] == 415)
check("cross-origin POST refused", req("POST", "/api/workers/x/enable", {"enabled": False},
                                       headers={"Origin": "http://evil.example"})[0] == 403)
check("null origin refused", req("POST", "/api/chats/x/delete", {}, headers={"Origin": "null"})[0] == 403)
check("Sec-Fetch-Site cross-site refused", req("POST", "/api/runs", q, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403)
st, _, b = req("POST", "/api/runs", q, headers={"Origin": f"http://127.0.0.1:{PORT}", "Sec-Fetch-Site": "same-origin"})
check("same-origin JSON POST accepted", st == 200, b[:120])
check("LAN tool POST without Origin accepted (workers, n8n, bench)", req("POST", "/api/workers/heartbeat",
                                                                         {"worker_id": "nobody"})[0] in (200, 404))

# uploads
html = {"name": "page.html", "data_b64": base64.b64encode(b"<script>alert(1)</script>").decode()}
svg = {"name": "x.svg", "data_b64": base64.b64encode(b"<svg onload=alert(1)/>").decode()}
for f in (html, svg):
    st, _, b = req("POST", "/api/runs", {"question": "q", "files": [f], "options": {"mode": "general"}})
    check(f"upload {f['name']} refused", st == 400, b[:120])
txt = {"name": "notes.txt", "data_b64": base64.b64encode(b"<script>alert(1)</script> hello").decode()}
st, _, b = req("POST", "/api/runs", {"question": "q", "files": [txt], "options": {"mode": "general"}})
rid = json.loads(b)["run_id"]
st, h, body = req("GET", f"/runs/{rid}/src/notes.txt")
check("uploaded text served as plain text", h.get("content-type", "").startswith("text/plain"))
check("uploaded text sandboxed (cannot run)", "sandbox" in h.get("content-security-policy", ""))
# a file that slipped onto disk some other way is still never active content
p = os.path.join(D.RUNS_DIR, rid, "sources", "evil.html")
open(p, "wb").write(b"<script>alert(1)</script>")
st, h, _ = req("GET", f"/runs/{rid}/src/evil.html")
check("other file types download, never render", h.get("content-type") == "application/octet-stream"
      and h.get("content-disposition") == "attachment" and "sandbox" in h.get("content-security-policy", ""))
st, _, _ = req("GET", f"/runs/{rid}/src/..%2F..%2Fconfig%2Fdevices.json")
check("path traversal refused", st == 404)

# size limit
c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=20)
c.putrequest("POST", "/api/runs")
c.putheader("Host", f"127.0.0.1:{PORT}"); c.putheader("Content-Type", "application/json")
c.putheader("Content-Length", str(D.MAX_BODY + 1)); c.endheaders()
check("oversized request refused", c.getresponse().status == 413)

srv.shutdown()
print("\nRESULT:", "ALL PASS" if ok_all else "SOME FAILED")
sys.exit(0 if ok_all else 1)
