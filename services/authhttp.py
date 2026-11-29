"""Tiny authenticated JSON-over-HTTP server shared by the model services (OCR, SD-Turbo, MiniLM embeddings).

- Every route except GET /health needs `Authorization: Bearer <key>`; the key is compared in constant time.
- The key comes from the env var FRANK_SERVICE_KEY or from a file given with --key-file (one line). It is never
  printed, and request logs show only method, path, status and duration (never headers or bodies).
- Standard library only, so it runs inside whatever environment holds the model runtime.
"""
from __future__ import annotations

import hmac
import json
import os
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def load_key(key_file: str | None) -> str:
    key = os.environ.get("FRANK_SERVICE_KEY")
    if not key and key_file:
        with open(key_file, encoding="utf-8") as f:
            key = f.read().strip()
    if not key or len(key) < 16:
        sys.exit("no service key: set FRANK_SERVICE_KEY or pass --key-file (at least 16 characters)")
    return key


def serve(host: str, port: int, key: str, routes: dict, health: callable, name: str, one_at_a_time: bool = True):
    """routes: {"/path": fn(body: dict) -> dict}. one_at_a_time: model calls are serialised (one inference per device)."""
    lock = threading.Lock()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):  # silence the default log (it would include the request line only, but be strict)
            pass

        def _send(self, code: int, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _log(self, code, t0):
            print(f"{time.strftime('%H:%M:%S')} {self.command} {self.path} -> {code} ({time.time() - t0:.2f}s)", flush=True)

        def do_GET(self):
            t0 = time.time()
            if self.path == "/health":  # polled every few seconds by the dispatcher: not logged
                return self._send(200, {"status": "ok", "service": name, **health()})
            self._send(404, {"error": "not found"})
            self._log(404, t0)

        def do_POST(self):
            t0 = time.time()
            auth = self.headers.get("Authorization") or ""
            given = auth[7:] if auth.startswith("Bearer ") else ""
            if not hmac.compare_digest(given.encode(), key.encode()):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                self._send(401, {"error": "missing or wrong bearer key"})
                return self._log(401, t0)
            fn = routes.get(self.path)
            if not fn:
                self._send(404, {"error": "not found"})
                return self._log(404, t0)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if one_at_a_time:
                    with lock:
                        out = fn(body)
                else:
                    out = fn(body)
                self._send(200, out)
                self._log(200, t0)
            except ValueError as e:
                self._send(400, {"error": str(e)[:300]})
                self._log(400, t0)
            except Exception as e:
                traceback.print_exc()
                self._send(500, {"error": f"{type(e).__name__}: {str(e)[:300]}"})
                self._log(500, t0)

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    print(f"{name} on http://{host}:{port}  (POST {', '.join(routes)} need a bearer key; GET /health is public)", flush=True)
    srv.serve_forever()
