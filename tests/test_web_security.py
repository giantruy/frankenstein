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
os.environ["FRANK_UI_PASSWORD_FILE"] = "none"  # part 1 runs with login off; part 2 sets a temporary password
os.environ["FRANK_N8N_WEBHOOK_KEY"] = "test-machine-key-0123456789abcdef"
from frankenstein.common import load_config  # noqa: E402
from frankenstein import dispatcher as D, storage  # noqa: E402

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


import tempfile  # noqa: E402
storage.RUNS_DIR = D.RUNS_DIR = tempfile.mkdtemp(prefix="frank-runs-")  # never the real runs/ or chats
storage.CHATS_DIR = D.CHATS_DIR = os.path.join(D.RUNS_DIR, "_chats")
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

# ---------------------------------------------------------------- login
import tempfile  # noqa: E402
from frankenstein import webauth  # noqa: E402
tmpdir = tempfile.mkdtemp(prefix="frank-pw-")
pwfile = os.path.join(tmpdir, "ui-password.json")
hub.auth.sessions_path = os.path.join(tmpdir, "_sessions.json")  # never the real runs/_sessions.json
json.dump(webauth.hash_password("correct horse battery"), open(pwfile, "w"))
os.environ["FRANK_UI_PASSWORD_FILE"] = pwfile
check("password stored only as a salted hash", "correct horse" not in open(pwfile).read()
      and json.load(open(pwfile))["algo"] == "pbkdf2_sha256")

st, h, _ = req("GET", "/")
check("signed out: pages redirect to the welcome page", st == 303 and h.get("location", "").startswith("/welcome?next=/"))
st, h, b = req("GET", "/welcome")
check("welcome page is public and has a sign-in button", st == 200 and b'id="enter"' in b and "text/html" in h.get("content-type", ""))
check("signed out: API answers 401", req("GET", "/api/state")[0] == 401)
check("signed out: chats are not readable", req("GET", "/api/chats")[0] == 401)
check("signed out: uploaded files are not readable", req("GET", f"/runs/{rid}/src/notes.txt")[0] == 303)
check("signed out: app scripts are not served", req("GET", "/ui/ask.js")[0] == 303)
check("sign-in page and its assets are public", req("GET", "/login")[0] == 200 and req("GET", "/ui/login.js")[0] == 200
      and req("GET", "/ui/ask.css")[0] == 200 and req("GET", "/ui/welcome.js")[0] == 200)
check("whoami says login is on", json.loads(req("GET", "/api/whoami")[2]) == {"login": True, "signed_in": False})
st, _, b = req("GET", "/healthz")
check("/healthz is public and reveals nothing", st == 200 and json.loads(b) == {"status": "ok"})
check("wrong password refused", req("POST", "/api/login", {"password": "nope"}, headers={"X-Forwarded-For": "x"})[0] == 401)
check("login is JSON-only (CSRF)", req("POST", "/api/login", raw=b"password=correct+horse+battery",
                                       headers={"Content-Type": "application/x-www-form-urlencoded"})[0] == 415)
st, h, _ = req("POST", "/api/login", {"password": "correct horse battery"})
cookie = h.get("set-cookie", "")
check("right password gives a session cookie", st == 200 and cookie.startswith(webauth.COOKIE + "="))
check("cookie is HttpOnly + SameSite=Strict", "HttpOnly" in cookie and "SameSite=Strict" in cookie)
tok = cookie.split(";")[0].split("=", 1)[1]
ck = {"Cookie": f"{webauth.COOKIE}={tok}"}
check("signed in: pages and API work", req("GET", "/", headers=ck)[0] == 200 and req("GET", "/api/state", headers=ck)[0] == 200)
check("session token is not stored in plain text", tok not in open(hub.auth.sessions_path).read())
check("forged cookie refused", req("GET", "/api/state", headers={"Cookie": f"{webauth.COOKIE}=forged"})[0] == 401)
mk = {"X-Frankenstein-Key": "test-machine-key-0123456789abcdef"}
check("machine key opens the API (n8n, workers, bench)", req("GET", "/api/state", headers=mk)[0] == 200)
check("machine key never opens the pages", req("GET", "/", headers=mk)[0] == 303)
check("wrong machine key refused", req("GET", "/api/state", headers={"X-Frankenstein-Key": "wrong"})[0] == 401)
check("sign out ends the session", req("POST", "/api/logout", {}, headers=ck)[0] == 200
      and req("GET", "/api/state", headers=ck)[0] == 401)
# brute force: 5 wrong tries lock the address, even for the right password
for _ in range(5):
    req("POST", "/api/login", {"password": "guess"})
st, _, b = req("POST", "/api/login", {"password": "correct horse battery"})
check("5 wrong passwords lock the address", st == 429, b[:80])
hub.auth.fails.clear()
st, h, _ = req("POST", "/api/login", {"password": "correct horse battery"})
tok2 = h.get("set-cookie", "").split(";")[0].split("=", 1)[1]
import time as _t  # noqa: E402
_t.sleep(1.1)  # new mtime
json.dump(webauth.hash_password("a different password"), open(pwfile, "w"))
check("changing the password ends every session", req("GET", "/api/state", headers={"Cookie": f"{webauth.COOKIE}={tok2}"})[0] == 401)

# ---------------------------------------------------------------- behind ngrok (trust_proxy: the tunnel is on this laptop)
check("trust_proxy is on in the cluster config", bool(cfg["dispatcher"].get("trust_proxy")))
ng = "demo-name.ngrok-free.app"
check("ngrok address accepted as a host name", req("GET", "/api/whoami", headers={"Host": ng})[0] == 200)
check("look-alike domains still refused", req("GET", "/api/whoami", headers={"Host": "ngrok-free.app.evil.example"})[0] == 421)
hub.auth.fails.clear()
via = lambda ip, extra=None: {"Host": ng, "Origin": f"https://{ng}", "X-Forwarded-For": ip, "X-Forwarded-Proto": "https", **(extra or {})}  # noqa: E731
for _ in range(5):
    req("POST", "/api/login", {"password": "guess"}, headers=via("203.0.113.7"))
check("tunnel visitor A locked after 5 wrong passwords", req("POST", "/api/login", {"password": "a different password"},
                                                             headers=via("203.0.113.7"))[0] == 429)
st, h, _ = req("POST", "/api/login", {"password": "a different password"}, headers=via("198.51.100.9"))
check("tunnel visitor B is NOT locked out by A", st == 200)
check("cookie is Secure over the HTTPS tunnel", "Secure" in h.get("set-cookie", ""))
check("visitor A can't dodge the lock with a forged earlier address",
      req("POST", "/api/login", {"password": "a different password"}, headers=via("1.2.3.4, 203.0.113.7"))[0] == 429)
hub.auth.fails.clear()
st, h, _ = req("POST", "/api/login", {"password": "a different password"})
check("no Secure flag on plain local HTTP", st == 200 and "Secure" not in h.get("set-cookie", ""))

srv.shutdown()
print("\nRESULT:", "ALL PASS" if ok_all else "SOME FAILED")
sys.exit(0 if ok_all else 1)
