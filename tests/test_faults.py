"""Fault-tolerance test (SIMULATED workers, offline-rules coordinator; no models, no cloud).

Starts a private dispatcher on port 8711 and three mock workers:
  A  dies in the middle of its 2nd job (simulated unplugged laptop)
  B  loses its network for 16 s during its 1st job, then posts a late result
  C  healthy
Asserts: every extraction job ends done, each job's findings are committed exactly once,
the disconnect produced a retry, and late/duplicate results were handled without duplicates.

  py tests/test_faults.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8711
BASE = f"http://127.0.0.1:{PORT}"


def get(path):
    return json.load(urllib.request.urlopen(BASE + path, timeout=10))


def post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


def main():
    env = {**os.environ, "FRANK_COORD_PROVIDER": "offline-rules", "PYTHONUNBUFFERED": "1", "FRANK_DEVICES": "none", "FRANK_UI_PASSWORD_FILE": "none"}
    cfg_path = os.path.join(ROOT, "tests", "faults.config.json")
    with open(cfg_path, "w") as f:
        json.dump({"dispatcher": {"heartbeat_timeout_s": 6}}, f)
    env["FRANK_CONFIG"] = cfg_path
    py = sys.executable
    procs = [subprocess.Popen([py, "-m", "frankenstein.dispatcher", "--host", "127.0.0.1", "--port", str(PORT)],
                              cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    time.sleep(1.5)
    common = ["--dispatcher", BASE, "--backend", "mock", "--mock-seconds", "3", "--caps", "text,ocr"]
    procs.append(subprocess.Popen([py, "-m", "frankenstein.worker", *common, "--name", "mockA", "--exit-during-job", "2"],
                                  cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    procs.append(subprocess.Popen([py, "-m", "frankenstein.worker", *common, "--name", "mockB", "--partition-during-job", "1"],
                                  cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    procs.append(subprocess.Popen([py, "-m", "frankenstein.worker", *common, "--name", "mockC"],
                                  cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    try:
        time.sleep(2)
        rid = post("/api/runs", {"question": "fault test", "packet": "demo"})["run_id"]
        deadline = time.time() + 180
        while time.time() < deadline:
            run = get(f"/api/state?run={rid}")["run"]
            if run["status"] in ("done", "error"):
                break
            time.sleep(1)
        types = [e["type"] for e in run["events"]]
        extract = [j for j in run["jobs"] if j["kind"] == "extract"]
        ok = True

        def check(name, cond, detail=""):
            nonlocal ok
            ok &= bool(cond)
            print(("PASS " if cond else "FAIL ") + name, detail)

        check("run finished", run["status"] == "done", run.get("error") or "")
        check("all extraction jobs done", all(j["state"] == "done" for j in extract),
              [(j["short"], j["state"]) for j in extract if j["state"] != "done"])
        check("a worker disconnect was detected", "disconnect" in types)
        check("a job was re-queued for retry", "retry" in types)
        check("a lost attempt was recorded in job history",
              any(h["outcome"].startswith(("lost", "cancelled", "duplicate")) for j in extract for h in j["history"]))
        expected = sum(len(j["fields"]) for j in run["jobs"] if j["state"] == "done")
        check("findings committed exactly once per job field", len(run["findings"]) == expected,
              f"{len(run['findings'])} findings for {expected} job fields")
        check("committed_jobs has no duplicates", len(run["committed_jobs"]) == len(set(run["committed_jobs"])))
        late = [e["msg"] for e in run["events"] if e["type"] in ("stale", "late")]
        check("late result handled (accepted once or discarded)", late, late[:2])
        print("\nevents:")
        for e in run["events"]:
            if e["type"] in ("disconnect", "retry", "stale", "late", "worker"):
                print("  ", e["type"], e["msg"])
        print("\nRESULT:", "ALL PASS" if ok else "FAILURES")
        return 0 if ok else 1
    finally:
        for p in procs:
            p.kill()
        os.remove(cfg_path)


def test_duplicate_discard() -> bool:
    """In-process: A's lease is lost, B re-runs and commits, then A's late result arrives -> discarded, no duplicates."""
    sys.path.insert(0, ROOT)
    os.environ["FRANK_COORD_PROVIDER"] = "offline-rules"
    os.environ["FRANK_DEVICES"] = "none"  # never the real cluster
    os.environ["FRANK_UI_PASSWORD_FILE"] = "none"  # tests never use the real web UI password
    from frankenstein.common import load_config
    from frankenstein.dispatcher import Hub
    hub = Hub(load_config())
    unit = {"unit_id": "u#m1", "doc": "u.txt", "kind": "text", "text": "Setup at 4 p.m."}
    hub.runs["r"] = {"id": "r", "units": {"u#m1": unit}, "findings": {}, "committed_jobs": [], "events": [],
                     "timing": {"submitted": 0}, "rechecks": [], "jobs": []}
    for wid in ("A", "B"):
        hub.register({"worker_id": wid, "hostname": wid, "machine_id": wid,
                      "models": [{"name": m} for m in hub.cfg["models"].values()]})
    hub.add_job(id="r:j1", short="j1", kind="extract", run_id="r", unit_id="u#m1", task="t", capability="text",
                schema={"name": "x", "fields": [{"name": "setup_start_time", "type": "time", "description": ""}]})
    a = hub.pull("A", 1)
    with hub.lock:
        hub._requeue_worker_jobs("A", "test: simulated disconnect")
    b = hub.pull("B", 1)
    out = {"output": {"setup_start_time": {"value": "4 p.m.", "quote": "Setup at 4 p.m."}}, "model_reported": "m", "wall_s": 1}
    code_b, _ = hub.complete("B", "r:j1", {"lease_id": b["lease_id"], **out})
    code_a, _ = hub.complete("A", "r:j1", {"lease_id": a["lease_id"], **out})
    n = len(hub.runs["r"]["findings"])
    ok = code_b == 200 and code_a == 409 and n == 1 and hub.jobs["r:j1"]["state"] == "done"
    print(("PASS " if ok else "FAIL ") + f"late duplicate discarded after another worker committed (B={code_b}, A={code_a}, findings={n})")
    return ok


if __name__ == "__main__":
    rc = main()
    rc |= 0 if test_duplicate_discard() else 1
    sys.exit(rc)
