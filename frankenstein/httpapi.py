"""The dispatcher's web server: pages, API routes, the login gate, and the web security checks (host names,
CSRF, upload types, safe file serving, security headers, request size).
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import storage
from .runstore import _job_view

# ------------------------------------------------------------------ HTTP
SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")

# ---------------------------------------------------------------- web security
# Uploads: only the types the ingester reads. Anything else (html, svg, js, ...) is refused, because uploaded files are
# served back from this origin and could otherwise run script inside the app (stored XSS).
UPLOAD_TYPES = {".txt": "text/plain; charset=utf-8", ".eml": "text/plain; charset=utf-8",
                ".md": "text/plain; charset=utf-8", ".pdf": "application/pdf", ".png": "image/png",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}

UI_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon"}

MAX_BODY = 64 * 1024 * 1024  # one request (base64 files included)

PAGE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")

USER_FILE_CSP = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"  # uploaded text: never runs


def host_allowed(host_header: str | None, extra: list[str]) -> bool:
    """Protect against DNS rebinding: answer only to IP addresses, localhost, this machine's own names and
    dispatcher.allowed_hosts. A rebinding attack needs a domain name the attacker controls, so it is refused."""
    if not host_header:
        return True  # HTTP/1.0 clients on the LAN
    h = host_header.strip().lower()
    h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
    try:
        import ipaddress
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    import socket
    names = {"localhost", socket.gethostname().lower(), socket.getfqdn().lower()}
    names |= {n + ".local" for n in list(names)} | {x.lower() for x in extra if not x.startswith(".")}
    suffixes = tuple(x.lower() for x in extra if x.startswith("."))  # ".example.org" allows every sub-domain
    return h in names or h.endswith(".localhost") or bool(suffixes and h.endswith(suffixes))


PUBLIC_PATHS = {"/welcome", "/ui/welcome.js", "/login", "/ui/login.js", "/ui/theme.css", "/ui/theme.js", "/ui/ask.css",
                "/ui/auth.js", "/api/login", "/api/whoami", "/healthz"}


def make_handler(hub: "Hub"):  # Hub: frankenstein/dispatcher.py (not imported here: no import cycle)
    from .webauth import COOKIE, SESSION_S, Auth
    dcfg = hub.cfg.get("dispatcher", {})
    extra_hosts = list(dcfg.get("allowed_hosts") or [])
    # behind a tunnel or reverse proxy on THIS laptop (ngrok, Caddy): it connects from 127.0.0.1 and says who the
    # visitor really is. Only then are its X-Forwarded-For / X-Forwarded-Proto headers believed.
    trust_proxy = bool(dcfg.get("trust_proxy"))
    auth = Auth(storage.RUNS_DIR)
    hub.auth = auth

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy", PAGE_CSP)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _json(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _blocked(self, post: bool) -> bool:
            """Refuse requests a hostile web page could make on a LAN user's behalf (sends the error itself)."""
            if not host_allowed(self.headers.get("Host"), extra_hosts):
                self._send(421, {"error": "unknown host name; add it to dispatcher.allowed_hosts"})
                return True
            if not post:
                return False
            # CSRF: browsers can only send application/json cross-site after a CORS preflight, which is never
            # granted here; same-site pages and the LAN tools (workers, n8n, bench) all send JSON
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                self._send(415, {"error": "send JSON (Content-Type: application/json)"})
                return True
            origin, host = self.headers.get("Origin"), self.headers.get("Host")
            if origin and origin != "null" and urllib.parse.urlparse(origin).netloc.lower() != (host or "").lower():
                self._send(403, {"error": "cross-origin request refused"})
                return True
            if origin == "null" or (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
                self._send(403, {"error": "cross-site request refused"})
                return True
            if int(self.headers.get("Content-Length") or 0) > MAX_BODY:
                self._send(413, {"error": f"request too large (max {MAX_BODY // 2 ** 20} MB)"})
                self.close_connection = True
                return True
            return False

        # ---- login
        def _token(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE:
                    return v
            return None

        def _signed_in(self) -> bool:
            return auth.session_ok(self._token())

        def _gate(self, path: str) -> bool:
            """True when the request may go on; otherwise the login redirect / 401 has been sent."""
            if path in PUBLIC_PATHS or not auth.enabled or self._signed_in():
                return True
            if path.startswith("/api/") and auth.machine_ok(self.headers.get("X-Frankenstein-Key")):
                return True  # n8n, workers, bench: the dispatcher key opens the API, never the pages
            if path.startswith("/api/"):
                self._send(401, {"error": "login required", "login": "/login"})
            else:
                nxt = urllib.parse.quote(self.path, safe="/?=&")
                self._send(303, b"", "text/plain", {"Location": f"/welcome?next={nxt}"})  # welcome page, then sign in
            return False

        def _via_proxy(self) -> bool:
            return trust_proxy and self.client_address[0] in ("127.0.0.1", "::1")

        def _client_ip(self) -> str:
            """The visitor's address: through a trusted local proxy, the last X-Forwarded-For entry (the one the proxy
            added itself; anything before it came from the visitor and is not trusted). Else the socket address."""
            if self._via_proxy():
                xff = [x.strip() for x in (self.headers.get("X-Forwarded-For") or "").split(",") if x.strip()]
                if xff:
                    return xff[-1][:64]
            return self.client_address[0]

        def _cookie(self, token: str | None) -> dict:
            secure = "; Secure" if self._via_proxy() and (self.headers.get("X-Forwarded-Proto") or "").lower() == "https" else ""
            if token:
                return {"Set-Cookie": f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_S}{secure}"}
            return {"Set-Cookie": f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0{secure}"}

        def do_GET(self):
            if self._blocked(post=False):
                return
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
            if not self._gate(u.path):
                return
            try:
                if u.path == "/healthz":  # liveness only: says nothing about machines, runs or chats
                    return self._send(200, {"status": "ok"})
                if u.path == "/welcome":
                    return self._file(os.path.join(storage.UI_DIR, "welcome.html"))
                if u.path == "/login":
                    if not auth.enabled or self._signed_in():
                        return self._send(303, b"", "text/plain", {"Location": "/"})
                    return self._file(os.path.join(storage.UI_DIR, "login.html"))
                if u.path == "/api/whoami":
                    return self._send(200, {"login": auth.enabled, "signed_in": self._signed_in()})
                if u.path in ("/", "/ask"):  # the simple page for people asking the cluster
                    return self._file(os.path.join(storage.UI_DIR, "ask.html"))
                if u.path in ("/board", "/index.html"):  # the full machine / job board
                    return self._file(os.path.join(storage.UI_DIR, "index.html"))
                if parts[:1] == ["ui"] and len(parts) == 2:
                    return self._file(os.path.join(storage.UI_DIR, os.path.basename(parts[1])))
                if u.path == "/api/state":
                    return self._send(200, hub.state((q.get("run") or [None])[0]))
                if u.path == "/api/chats":
                    return self._send(200, {"chats": hub.chat_list()})
                if parts[:2] == ["api", "chats"] and len(parts) == 3:
                    view = hub.chat_view(parts[2])
                    return self._send(200, view) if view else self._send(404, {"error": "unknown chat"})
                if parts[:2] == ["api", "batch"] and len(parts) == 3:
                    with hub.lock:
                        ids = hub.batches.get(parts[2], [])
                        return self._send(200, {"jobs": [_job_view(hub.jobs[i]) | {"result": hub.jobs[i]["result"]}
                                                         for i in ids]})
                if parts[:1] == ["runs"] and len(parts) == 4 and parts[2] == "img":
                    return self._file(os.path.join(storage.RUNS_DIR, os.path.basename(parts[1]), "img", os.path.basename(parts[3])))
                if parts[:1] == ["runs"] and len(parts) == 3 and parts[2] == "illustration.png":
                    return self._file(os.path.join(storage.RUNS_DIR, os.path.basename(parts[1]), "illustration.png"))
                if parts[:1] == ["runs"] and len(parts) == 4 and parts[2] == "src":
                    rid, name = os.path.basename(parts[1]), os.path.basename(parts[3])
                    return self._file(os.path.join(storage.RUNS_DIR, rid, "sources", name), user_content=True)
                if parts[:1] == ["packets"] and len(parts) == 3:  # warm-up inputs for benchmarks
                    return self._file(os.path.join(storage.PACKETS_DIR, os.path.basename(parts[1]), os.path.basename(parts[2])),
                                      user_content=True)
                return self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

        def _file(self, path, user_content=False):
            """user_content=True: an uploaded file or packet file. Served only as one of the upload types, text
            sandboxed (never runs), anything else as a download; never as HTML/SVG/JS from this origin."""
            if not os.path.isfile(path):
                return self._send(404, {"error": "not found"})
            ext = os.path.splitext(path)[1].lower()
            with open(path, "rb") as f:
                data = f.read()
            if not user_content:
                return self._send(200, data, UI_TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream")
            ctype = UPLOAD_TYPES.get(ext)
            if not ctype:
                return self._send(200, data, "application/octet-stream",
                                  {"Content-Disposition": "attachment", "Content-Security-Policy": USER_FILE_CSP})
            return self._send(200, data, ctype, {"Content-Security-Policy": USER_FILE_CSP} if ctype.startswith("text/") else None)

        def do_POST(self):
            if self._blocked(post=True):
                return
            u = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
            if not self._gate(u.path):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                return
            try:
                body = self._json()
                if u.path == "/api/login":
                    token, why = auth.login(self._client_ip(), body.get("password"))
                    if not token:
                        return self._send(429 if why.startswith("too many") else 401, {"error": why})
                    return self._send(200, {"ok": True}, extra=self._cookie(token))
                if u.path == "/api/logout":
                    auth.logout(self._token())
                    return self._send(200, {"ok": True}, extra=self._cookie(None))
                if u.path == "/api/workers/register":
                    return self._send(200, hub.register(body))
                if u.path == "/api/workers/heartbeat":
                    ok = hub.heartbeat(body.get("worker_id"), body)
                    return self._send(200 if ok else 404, {"ok": ok})
                if u.path == "/api/workers/pull":
                    job = hub.pull(body.get("worker_id"), float(body.get("wait_s", 15)))
                    if job == "unknown":
                        return self._send(404, {"error": "register first"})
                    return self._send(200, {"job": job})
                if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "result":
                    code, resp = hub.complete(body.get("worker_id"), parts[2], body)
                    return self._send(code, resp)
                if parts[:2] == ["api", "workers"] and len(parts) == 4 and parts[3] == "enable":
                    hub.set_enabled(parts[2], body.get("enabled", True))
                    return self._send(200, {"ok": True})
                if u.path == "/api/runs":
                    files = []
                    if body.get("packet"):
                        d = os.path.join(storage.PACKETS_DIR, os.path.basename(body["packet"]))
                        if not os.path.isdir(d):
                            return self._send(400, {"error": "unknown packet"})
                        for name in sorted(os.listdir(d)):
                            with open(os.path.join(d, name), "rb") as f:
                                files.append((name, f.read()))
                    for fobj in body.get("files") or []:
                        name = SAFE_NAME.sub("_", os.path.basename(str(fobj.get("name") or "")))[:120].lstrip(".") or "upload"
                        if os.path.splitext(name)[1].lower() not in UPLOAD_TYPES:
                            return self._send(400, {"error": f"{name}: only " + ", ".join(sorted(UPLOAD_TYPES)) +
                                                             " files can be attached"})
                        files.append((name, base64.b64decode(fobj["data_b64"], validate=True)))
                    opts = body.get("options") or {}
                    if not files and opts.get("mode") != "general":  # a plain question needs no attachments
                        return self._send(400, {"error": "no files"})
                    if not (body.get("question") or "").strip() and opts.get("mode") == "general":
                        return self._send(400, {"error": "empty request"})
                    if opts.get("plan_file") and not os.path.normpath(opts["plan_file"]).startswith("bench"):
                        return self._send(400, {"error": "plan_file must live under bench/"})
                    chat = None
                    if opts.get("mode") == "general":  # every question belongs to a chat; follow-ups see earlier turns
                        chat, hist, carried = hub.chat_context(opts.get("chat_id"), body.get("question") or "", files)
                        opts = {**opts, "chat_id": chat["id"], "history": hist,
                                "carried_files": [n for n, _ in carried]}
                        files = files + carried
                    run = hub.create_run(body.get("question") or "", files, opts)
                    if chat:
                        hub.add_chat_run(chat, run["id"])
                    return self._send(200, {"run_id": run["id"], "chat_id": chat["id"] if chat else None})
                if parts[:2] == ["api", "chats"] and len(parts) == 4 and parts[3] == "delete":
                    return self._send(200 if hub.delete_chat(parts[2]) else 404, {"ok": True})
                if u.path == "/api/batch":
                    bid = uuid.uuid4().hex[:8]
                    ids = []
                    for k, spec in enumerate(body.get("jobs", [])):
                        j = hub.add_job(id=f"{bid}:{k}", short=f"{spec.get('kind', 'tokbench')}{k}", run_id=f"batch-{bid}",
                                        kind=spec.get("kind", "tokbench"), capability=spec.get("capability", "text"),
                                        prompt=spec.get("prompt"), target_worker=spec.get("target_worker"),
                                        gen_overrides=spec.get("generation"), unit_id=None, task=spec.get("task", ""),
                                        source_path=spec.get("source_path"), unit_kind=spec.get("unit_kind"),
                                        payload=spec.get("payload"))
                        ids.append(j["id"])
                    with hub.lock:
                        hub.batches[bid] = ids
                    return self._send(200, {"batch_id": bid, "jobs": ids})
                return self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

    return H


class QuietServer(ThreadingHTTPServer):
    """A browser closing its connection (tab closed, page reloaded mid-poll) is normal, not a crash: no traceback."""

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)
