"""Device-layer tests: SIMULATED stub devices (tools/stub_device.py, sim mode), relay in DIRECT test mode, no n8n, no models.

  py tests/test_devices.py
Checks: config rejects secrets; endpoints refuse requests without a key; two devices run jobs concurrently (one at a
time each); a job past its deadline is re-queued; a device that dies mid-job is marked offline and its job finishes on
the other device; findings are committed once.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["FRANK_COORD_PROVIDER"] = "offline-rules"
os.environ["FRANK_DEVICES"] = "none"  # never the real cluster
os.environ["FRANK_UI_PASSWORD_FILE"] = "none"  # tests never use the real web UI password
OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, "" if cond else detail)


def main():
    from frankenstein.devices import validate_devices
    check("config with a key in it is rejected", validate_devices(
        {"devices": [{"id": "pi5", "host": "h", "services": [{"name": "q", "kind": "llama_chat", "capability": "text",
                                                               "port": 1, "api_key": "x"}]}]}))
    check("unknown capability is rejected", validate_devices(
        {"devices": [{"id": "pi5", "host": "h", "services": [{"name": "q", "kind": "llama_chat", "capability": "magic", "port": 1}]}]}))

    tmp = tempfile.mkdtemp(prefix="frank-dev-")
    keys = {d: secrets.token_urlsafe(24) for d in ("dev-a", "dev-b", "dev-slow")}
    procs = []
    ports = {"dev-a": 8721, "dev-b": 8722, "dev-slow": 8723}
    for d, k in keys.items():
        kf = os.path.join(tmp, f"{d}.key")
        open(kf, "w").write(k)
        os.environ[f"FRANK_KEY_{d.upper().replace('-', '_')}"] = k
        procs.append(subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "stub_device.py"), "--port", str(ports[d]),
                                       "--key-file", kf, "--label", d, "--mode", "sim",
                                       "--delay", "8" if d == "dev-slow" else "1.0"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    os.environ["FRANK_RELAY"] = "direct"
    time.sleep(2)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{ports['dev-a']}/v1/chat/completions", data=b"{}",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=5)
            check("request without a key refused", False, "accepted")
        except urllib.error.HTTPError as e:
            check("request without a key refused (401)", e.code == 401, e.code)

        from frankenstein.common import load_config
        from frankenstein.dispatcher import Hub
        from frankenstein.devices import start_executors
        cfg = load_config()
        cfg["dispatcher"]["heartbeat_timeout_s"] = 6
        cfg["dispatcher"]["deadlines_s"] = {"extract": 4}
        hub = Hub(cfg)
        dcfg = {"relay": {"mode": "direct"}, "health_interval_s": 1, "devices": [
            {"id": d, "host": "127.0.0.1", "simulated": True,
             "services": [{"name": "q", "kind": "llama_chat", "capability": "text", "port": ports[d], "model": f"stub-{d}"}]}
            for d in ("dev-a", "dev-b")]}
        start_executors(hub, dcfg)
        time.sleep(3)
        check("both devices registered with capability text",
              all("text" in (hub.workers.get(d) or {}).get("capabilities", []) for d in ("dev-a", "dev-b")),
              {d: (hub.workers.get(d) or {}).get("capabilities") for d in ("dev-a", "dev-b")})
        unit = {"unit_id": "u#m1", "doc": "u.txt", "kind": "text", "text": "Setup at 4 p.m."}
        hub.runs["r"] = {"id": "r", "units": {"u#m1": unit}, "findings": {}, "committed_jobs": [], "events": [],
                         "timing": {"submitted": time.time()}, "rechecks": [], "jobs": []}
        schema = {"name": "x", "fields": [{"name": "setup_start_time", "type": "time", "description": "setup"}]}
        ids = []
        for n in range(6):
            j = hub.add_job(id=f"r:j{n}", short=f"j{n}", kind="extract", run_id="r", unit_id="u#m1", task="t",
                            capability="text", schema=schema, unit_kind="text", unit_text=unit["text"])
            ids.append(j["id"])
            hub.runs["r"]["jobs"].append(j["id"])
        hub._wait_jobs(ids, timeout_s=60)
        js = [hub.jobs[i] for i in ids]
        check("all 6 jobs done", all(j["state"] == "done" for j in js), [j["state"] for j in js])
        by = {}
        for j in js:
            by[j["history"][-1]["worker"]] = by.get(j["history"][-1]["worker"], 0) + 1
        check("both devices took jobs", len(by) == 2, by)
        from frankenstein.dispatcher import overlap_stats
        ov = overlap_stats(js)
        check("device jobs overlapped in time (process overlap > 0; simulated, so physical = 0)",
              ov["process_overlap_s"] > 0 and ov["physical_overlap_s"] == 0, ov)
        per_dev_overlap = any(a is not b and a["history"][-1]["worker"] == b["history"][-1]["worker"]
                              and a["history"][-1]["start"] < b["history"][-1]["end"] and b["history"][-1]["start"] < a["history"][-1]["end"]
                              for a in js for b in js)
        check("never two jobs at once on one device", not per_dev_overlap)
        check("findings committed once per job", len(hub.runs["r"]["committed_jobs"]) == 6
              and len(set(hub.runs["r"]["committed_jobs"])) == 6)
        check("history records the model the device serves", all(j["history"][-1]["model"].startswith("stub-") for j in js),
              [j["history"][-1]["model"] for j in js])

        # deadline: a 'slow' device (8 s per call) with a 4 s extract deadline -> lease expires, job re-queued
        hub2 = Hub(cfg)
        start_executors(hub2, {"relay": {"mode": "direct"}, "health_interval_s": 1, "devices": [
            {"id": "dev-slow", "host": "127.0.0.1", "simulated": True,
             "services": [{"name": "q", "kind": "llama_chat", "capability": "text", "port": ports["dev-slow"], "model": "slow"}]}]})
        time.sleep(3)
        hub2.runs["r"] = {"id": "r", "units": {"u#m1": unit}, "findings": {}, "committed_jobs": [], "events": [],
                          "timing": {"submitted": time.time()}, "rechecks": [], "jobs": []}
        j = hub2.add_job(id="r:slow", short="slow", kind="extract", run_id="r", unit_id="u#m1", task="t", capability="text",
                         schema=schema, unit_kind="text", unit_text=unit["text"])
        hub2._wait_jobs([j["id"]], timeout_s=60)
        outcomes = [h["outcome"] for h in j["history"]]
        check("deadline exceeded -> lease lost and job retried / failed after max attempts",
              any("timed out" in o or "lost" in o or "error" in o for o in outcomes), outcomes)

        # device dies mid-job: its job finishes on the other device
        for n in range(4):
            jj = hub.add_job(id=f"r:k{n}", short=f"k{n}", kind="extract", run_id="r", unit_id="u#m1", task="t",
                             capability="text", schema=schema, unit_kind="text", unit_text=unit["text"])
            hub.runs["r"]["jobs"].append(jj["id"])
        time.sleep(0.5)
        procs[0].kill()  # dev-a goes away
        hub._wait_jobs([f"r:k{n}" for n in range(4)], timeout_s=90)
        ks = [hub.jobs[f"r:k{n}"] for n in range(4)]
        check("all jobs finished after a device died mid-batch", all(k["state"] == "done" for k in ks), [k["state"] for k in ks])
        check("the dead device was marked offline", hub.workers["dev-a"]["status"] == "offline", hub.workers["dev-a"]["status"])
        check("jobs of the dead device were retried on dev-b",
              all(k["history"][-1]["worker"] == "dev-b" for k in ks if len(k["history"]) > 1) and
              any(len(k["history"]) > 1 for k in ks) or all(k["history"][-1]["worker"] == "dev-b" for k in ks),
              [[h["worker"] + ":" + h["outcome"] for h in k["history"]] for k in ks])
        check("findings still committed once per job", len(hub.runs["r"]["committed_jobs"]) == len(set(hub.runs["r"]["committed_jobs"])))
    finally:
        for p in procs:
            p.kill()
    print("\nRESULT:", "ALL PASS" if OK else "FAILURES")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
