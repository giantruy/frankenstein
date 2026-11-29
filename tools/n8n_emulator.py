"""n8n EMULATOR (tests only, NOT n8n): serves the three Frankenstein webhooks with the same contract as the generated
workflows in n8n/, so the dispatcher's n8n relay can be tested where n8n is not installed.

  py tools/n8n_emulator.py --devices config/devices.test.json --port 5678

Same behaviour as the workflows: X-Frankenstein-Key check on every webhook, routing by device/service with base URLs
fixed from the device config, path allow-list, Bearer key added per device, {status, body} responses, and the plan
structure check from n8n/plan_check.js (run with node, exactly the code the n8n Code node runs).
Keys come from secrets/<device>.key (made by tools/make_keys.py). Nothing here logs keys or headers.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools.build_n8n import ALLOWED  # noqa: E402
from frankenstein.devices import base_url  # noqa: E402


def key(name):
    with open(os.path.join(ROOT, "secrets", f"{name}.key"), encoding="utf-8") as f:
        return f.read().strip()


def post(url, body, headers, timeout):
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw.decode(errors="replace")[:300]}
    except Exception as e:  # unreachable device: same shape n8n's "never error" gives back
        return 0, {"error": f"{type(e).__name__}: {e}"}


def check_plan(content: str, ctx: dict, stage: str = "plan") -> dict:
    js = ("const {checkPlan,checkGeneralPlan}=require(process.argv[1]);let d='';process.stdin.on('data',c=>d+=c);process.stdin.on('end',()=>{"
          "const x=JSON.parse(d);let p;try{p=JSON.parse(x.content)}catch(e){console.log(JSON.stringify({ok:false,errors:"
          "['Gemma did not return valid JSON: '+e.message]}));return}const errors=(x.stage==='plan_general'?checkGeneralPlan:checkPlan)(p,x.ctx);"
          "console.log(JSON.stringify({ok:errors.length===0,errors,checked_by:'n8n Code node (run by the EMULATOR with node)'}))})")
    r = subprocess.run(["node", "-e", js, os.path.join(ROOT, "n8n", "plan_check.js")],
                       input=json.dumps({"content": content, "ctx": ctx, "stage": stage}).encode(), capture_output=True, timeout=30)
    return json.loads(r.stdout.decode() or "{}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--devices", required=True)
    ap.add_argument("--port", type=int, default=5678)
    ap.add_argument("--dispatcher", default="http://127.0.0.1:8700")
    a = ap.parse_args()
    cfg = json.load(open(a.devices, encoding="utf-8"))
    routes = {}
    main_dev = None
    for d in cfg["devices"]:
        for s in d.get("services", []):
            if s["capability"] == "coordinate":
                main_dev = (d, s)
            else:
                routes[f"{d['id']}/{s['name']}"] = (d, s)
    wkey = key("dispatcher-webhook")

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *x):
            pass

        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not hmac.compare_digest((self.headers.get("X-Frankenstein-Key") or "").encode(), wkey.encode()):
                return self._send(403, {"message": "Authorization data is wrong!"})  # n8n's header-auth failure
            t0 = time.time()
            if self.path == "/webhook/frankenstein/device-call":
                r = routes.get(f"{body.get('device')}/{body.get('service')}")
                if not r or body.get("path") not in ALLOWED[r[1]["kind"]]:
                    return self._send(400, {"status": 400, "body": {"error": "unknown device/service or path not allowed"}})
                d, s = r
                code, resp = post(base_url(d, s) + body['path'], body.get("body") or {},
                                  {"Authorization": f"Bearer {key(d['id'])}"}, min(body.get("timeout_ms", 300000), 900000) / 1000)
                print(f"{time.strftime('%H:%M:%S')} device-call {d['id']}/{s['name']}{body['path']} -> {code} "
                      f"({time.time() - t0:.1f}s)", flush=True)
                return self._send(200, {"status": code, "body": resp})
            if self.path == "/webhook/frankenstein/gemma":
                d, s = main_dev
                code, resp = post(base_url(d, s) + "/v1/chat/completions", body.get("request") or {},
                                  {"Authorization": f"Bearer {key(d['id'])}"}, min(body.get("timeout_ms", 300000), 900000) / 1000)
                validation = None
                if body.get("stage") in ("plan", "plan_general") and code == 200:
                    validation = check_plan(resp["choices"][0]["message"]["content"], body.get("context") or {}, body["stage"])
                print(f"{time.strftime('%H:%M:%S')} gemma {body.get('stage')} -> {code} ({time.time() - t0:.1f}s)"
                      + (f" n8n plan check: {validation}" if validation else ""), flush=True)
                return self._send(200, {"status": code, "body": resp, "validation": validation})
            if self.path == "/webhook/frankenstein/run":
                code, resp = post(a.dispatcher + "/api/runs", {k: body.get(k) for k in ("question", "packet", "files", "options")
                                                                if body.get(k) is not None}, {}, 60)
                rid = resp.get("run_id")
                self._send(200, {"run_id": rid, "board": f"{a.dispatcher}/?run={rid}"})

                def track():  # the Wait -> status -> Finished? loop of the run workflow
                    while True:
                        time.sleep(5)
                        st = json.load(urllib.request.urlopen(f"{a.dispatcher}/api/state?run={rid}", timeout=30))["run"]
                        if st["status"] in ("done", "error"):
                            print(f"{time.strftime('%H:%M:%S')} run {rid} {st['status']}", flush=True)
                            return
                threading.Thread(target=track, daemon=True).start()
                return
            self._send(404, {"message": "webhook not registered"})

    srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)
    srv.daemon_threads = True
    print(f"n8n EMULATOR (tests only) on http://127.0.0.1:{a.port}/webhook/frankenstein/{{device-call,gemma,run}}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
