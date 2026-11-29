"""Login for the web UI (people) + key access for machines (n8n, workers, tools).

People: a password set with `py tools/set_password.py`, stored only as a salted PBKDF2-SHA256 hash in
secrets/ui-password.json (git-ignored). Logging in gives a random session token in an HttpOnly, SameSite=Strict
cookie; the server keeps only its SHA-256 (runs/_sessions.json), so a leaked sessions file cannot be replayed.
Sessions last 7 days, survive restarts, and all end when the password changes.
Brute force: after 5 wrong passwords from one address, that address waits 30 s, doubling up to 15 min.

Machines: the header X-Frankenstein-Key with the dispatcher key (FRANK_N8N_WEBHOOK_KEY or
secrets/dispatcher-webhook.key) opens the API, never the pages.

No password file = login off (the board shows a warning), so existing setups keep working until a password is set.
FRANK_UI_PASSWORD_FILE overrides the path; "none" turns login off (tests).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from .common import ROOT

COOKIE = "frank_session"
SESSION_S = 7 * 24 * 3600
ITERATIONS = 310_000
MIN_LEN = 8


def password_file() -> str | None:
    p = os.environ.get("FRANK_UI_PASSWORD_FILE")
    if p and p.lower() == "none":
        return None
    return p or os.path.join(ROOT, "secrets", "ui-password.json")


def hash_password(pw: str) -> dict:
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ITERATIONS)
    return {"algo": "pbkdf2_sha256", "iterations": ITERATIONS, "salt": salt.hex(), "hash": h.hex(), "set": time.time()}


def check_password(pw: str, rec: dict) -> bool:
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(rec["salt"]), int(rec["iterations"]))
    return hmac.compare_digest(h.hex(), rec["hash"])


class Auth:
    def __init__(self, runs_dir: str):
        self.sessions_path = os.path.join(runs_dir, "_sessions.json")
        self.lock = threading.Lock()
        self.fails: dict[str, list] = {}  # ip -> [count, locked_until]
        self.sessions: dict[str, float] = {}  # sha256(token) -> expiry
        self._pw_stamp = None
        try:
            with open(self.sessions_path, encoding="utf-8") as f:
                self.sessions = {k: v for k, v in json.load(f).items() if v > time.time()}
        except (OSError, ValueError):
            pass
        self.machine_key = os.environ.get("FRANK_N8N_WEBHOOK_KEY") or ""
        if not self.machine_key:
            p = os.path.join(ROOT, "secrets", "dispatcher-webhook.key")
            if os.path.exists(p):
                self.machine_key = open(p, encoding="utf-8").read().strip()

    # -- password
    def _record(self) -> dict | None:
        p = password_file()
        if not p or not os.path.exists(p):
            return None
        try:
            stamp = os.stat(p).st_mtime
            with open(p, encoding="utf-8") as f:
                rec = json.load(f)
        except (OSError, ValueError):
            return None
        with self.lock:
            if self._pw_stamp is not None and stamp != self._pw_stamp:
                self.sessions = {}  # password changed: everyone logs in again
                self._save()
            self._pw_stamp = stamp
        return rec

    @property
    def enabled(self) -> bool:
        return self._record() is not None

    def login(self, ip: str, pw: str) -> tuple[str | None, str]:
        """Returns (session token, "") or (None, reason)."""
        rec = self._record()
        if not rec:
            return None, "login is not set up"
        with self.lock:
            cnt, until = self.fails.get(ip, [0, 0, 0])[:2]
            if until > time.time():
                return None, f"too many wrong passwords: wait {int(until - time.time()) + 1} s"
        if not isinstance(pw, str) or not pw or len(pw) > 1024 or not check_password(pw, rec):
            with self.lock:
                cnt += 1
                wait = min(900, 30 * 2 ** (cnt - 5)) if cnt >= 5 else 0
                self.fails[ip] = [cnt, time.time() + wait, time.time()]
                if len(self.fails) > 1000:  # bounded: forget addresses quiet for an hour (lockouts last <= 15 min)
                    cutoff = time.time() - 3600
                    self.fails = {k: v for k, v in self.fails.items() if v[-1] > cutoff}
            return None, "wrong password"
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.fails.pop(ip, None)
            self.sessions[self._h(token)] = time.time() + SESSION_S
            self._save()
        return token, ""

    def logout(self, token: str | None):
        if token:
            with self.lock:
                self.sessions.pop(self._h(token), None)
                self._save()

    # -- checks
    def session_ok(self, token: str | None) -> bool:
        if not token:
            return False
        self._record()  # notices a password change
        with self.lock:
            exp = self.sessions.get(self._h(token))
            if exp and exp > time.time():
                return True
            if exp:
                self.sessions.pop(self._h(token), None)
            return False

    def machine_ok(self, key: str | None) -> bool:
        return bool(self.machine_key and key and hmac.compare_digest(key.encode(), self.machine_key.encode()))

    @staticmethod
    def _h(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.sessions_path), exist_ok=True)
            tmp = self.sessions_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({k: v for k, v in self.sessions.items() if v > time.time()}, f)
            os.replace(tmp, self.sessions_path)
        except OSError:
            pass
