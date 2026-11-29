"""Check-up of the main laptop: is everything Frankenstein needs running and set up? Read-only; changes nothing.

  py tools/doctor.py

Checks the dispatcher, Gemma, n8n and its webhooks, web search, every device (as the dispatcher sees them), the web UI
password, the keys, disk use of runs/, and an ngrok tunnel if one is running. Prints OK / WARN / FAIL per line, and how
to fix each problem. Exit code 1 if anything FAILs. Never prints a key or password.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from frankenstein.common import dispatcher_headers  # noqa: E402

results = []


def report(level, what, detail="", fix=""):
    results.append(level)
    mark = {"OK": "OK  ", "WARN": "WARN", "FAIL": "FAIL"}[level]
    print(f"{mark}  {what}" + (f"  ({detail})" if detail else "") + (f"\n      fix: {fix}" if fix and level != "OK" else ""))


def get(url, headers=None, data=None, timeout=5):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:  # not running, refused, timeout
        return None, str(e).encode()


def main():
    print("Frankenstein check-up (main laptop)\n")
    st, _ = get("http://127.0.0.1:8700/healthz")
    report("OK" if st == 200 else "FAIL", "dispatcher answers on :8700", f"HTTP {st}" if st else "not running",
           r"start it: scripts\start_main.cmd")
    st, body = get("http://127.0.0.1:8090/health")
    report("OK" if st == 200 else "FAIL", "Gemma (coordinator) on 127.0.0.1:8090", f"HTTP {st}" if st else "not running",
           r"start Gemma (see docs/MAIN_LAPTOP.md, step 3) or the script the setup guide wrote")
    st, _ = get("http://127.0.0.1:5678/healthz")
    report("OK" if st == 200 else "FAIL", "n8n on :5678", f"HTTP {st}" if st else "not running", "start it: n8n.cmd start")
    if st == 200:
        h = dispatcher_headers()
        st2, _ = get("http://127.0.0.1:5678/webhook/frankenstein/device-call", h,
                     json.dumps({"device": "x", "service": "y", "path": "/"}).encode())
        report("OK" if st2 == 400 else "FAIL", "n8n Frankenstein workflow is active and accepts the dispatcher key",
               f"HTTP {st2}", r"re-import the workflow: py tools\build_n8n.py, then scripts\setup_main.ps1 -WorkflowsOnly "
               "(with n8n stopped)")
    st, _ = get("http://127.0.0.1:8095/health")
    report("OK" if st == 200 else "WARN", "web search on 127.0.0.1:8095", f"HTTP {st}" if st else "not running",
           r"optional; start it: scripts\start_web.cmd")

    st, body = get("http://127.0.0.1:8700/api/state", dispatcher_headers())
    if st == 200:
        s = json.loads(body)
        ws = s.get("workers", [])
        off = [w["worker_id"] for w in ws if w.get("status") == "offline"]
        report("OK" if ws and not off else ("WARN" if ws else "FAIL"),
               f"machines: {len(ws) - len(off)} of {len(ws)} online", ("offline: " + ", ".join(off)) if off else "",
               "check that machine's model server is running and reachable (docs/DEVICES.md)")
    elif st is not None:
        report("WARN", "could not read the machines", f"HTTP {st}", "the dispatcher key in secrets/ may not match")

    pw = os.path.exists(os.path.join(ROOT, "secrets", "ui-password.json"))
    report("OK" if pw else "WARN", "web UI password is set", "" if pw else "anyone on the network can use the chat",
           r"py tools\set_password.py")
    for name in ("main.key", "dispatcher-webhook.key"):
        ok = os.path.exists(os.path.join(ROOT, "secrets", name))
        report("OK" if ok else "FAIL", f"secrets/{name} present", "", r"py tools\make_keys.py (or copy it from the backup)")
    ok = os.path.exists(os.path.join(ROOT, "config", "devices.json"))
    report("OK" if ok else "FAIL", "config/devices.json present", "", "run the setup guide (setup.cmd)")

    runs = os.path.join(ROOT, "runs")
    if os.path.isdir(runs):
        size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(runs) for f in fs) / 2 ** 20
        free = shutil.disk_usage(runs).free / 2 ** 30
        report("OK" if free > 5 else "WARN", f"runs/ uses {size:.0f} MB, {free:.0f} GB free on the disk", "",
               r"py tools\prune_runs.py --older-than-days 30 --delete")

    st, body = get("http://127.0.0.1:4040/api/tunnels")
    if st == 200:
        tun = json.loads(body).get("tunnels", [])
        urls = [t["public_url"] for t in tun if str(t.get("config", {}).get("addr", "")).endswith(":8700")]
        others = [t["public_url"] + " -> " + str(t.get("config", {}).get("addr")) for t in tun
                  if not str(t.get("config", {}).get("addr", "")).endswith(":8700")]
        report("OK" if urls and not others else "WARN", "ngrok tunnel", ", ".join(urls + others),
               "only port 8700 should be public: close the other tunnels")
        if urls and not pw:
            report("FAIL", "a public tunnel is open but no password is set", "", r"py tools\set_password.py, now")
    else:
        report("OK", "no ngrok tunnel running", "the web UI is only on your network")

    print("\n" + ("All good." if all(r == "OK" for r in results) else
                  f"{results.count('FAIL')} problem(s), {results.count('WARN')} warning(s)."))
    sys.exit(1 if "FAIL" in results else 0)


if __name__ == "__main__":
    main()
