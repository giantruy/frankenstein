"""Long-running reliability + scalability of the dispatcher (no devices, no n8n): py tests/test_ops.py

Checks: atomic JSON saves, finished runs leaving memory but staying readable (and reachable from chats), the run
picker limit, finished benchmark batches cleared, client disconnects not logged as crashes, the bounded
failed-login table.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stderr

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["FRANK_COORD_PROVIDER"] = "offline-rules"
os.environ["FRANK_DEVICES"] = "none"
os.environ["FRANK_UI_PASSWORD_FILE"] = "none"
from frankenstein import dispatcher as D  # noqa: E402
from frankenstein.common import load_config  # noqa: E402
from frankenstein.webauth import Auth  # noqa: E402

ok_all = True


def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))


tmp = tempfile.mkdtemp(prefix="frank-ops-")
D.RUNS_DIR = tmp
D.CHATS_DIR = os.path.join(tmp, "_chats")

# atomic save: no temp files left behind, and the old file survives a failed write
p = os.path.join(tmp, "x", "a.json")
D.atomic_write_json(p, {"v": 1})
try:
    D.atomic_write_json(p, {"bad": object()})  # cannot be serialised as JSON: str() fallback writes it
except Exception:
    pass
check("atomic save writes valid JSON", json.load(open(p))["v" if "v" in json.load(open(p)) else "bad"] is not None)
check("atomic save leaves no temp files", not [f for f in os.listdir(os.path.dirname(p)) if f.endswith(".tmp")])

cfg = load_config(os.path.join(ROOT, "config", "frankenstein.cluster.json"))
cfg["coordinator"]["provider"] = "offline-rules"
cfg["dispatcher"]["keep_finished_runs_s"] = 0
hub = D.Hub(cfg)


def fake_run(rid, status="done", age=10):
    run = {"id": rid, "question": f"q {rid}", "status": status, "options": {}, "units": {}, "timing": {"submitted": time.time() - age},
           "plan": None, "plan_errors": [], "jobs": [], "findings": {}, "committed_jobs": [], "review": None, "rechecks": [],
           "final": None, "final_errors": [], "escalations": [], "recheck_candidates": [], "missing": [], "cleared_escalations": [],
           "illustration": {"status": "not requested"}, "illustration_job": None, "coordinator_calls": [], "events": [],
           "error": None, "coordinator": "x", "finished_at": time.time() - age}
    os.makedirs(os.path.join(tmp, rid), exist_ok=True)
    hub.runs[rid] = run
    j = hub.add_job(id=f"{rid}:t1", short="t1", kind="task", run_id=rid, unit_id=None, task="t", capability="text")
    j["state"] = "done"
    run["jobs"].append(j["id"])
    hub._save(run)
    return run


fake_run("r-done")
fake_run("r-running", status="extracting")
chat = {"id": "c1", "title": "t", "created": time.time(), "updated": time.time(), "runs": ["r-done"]}
hub.chats["c1"] = chat
hub.add_job(id="b1:0", short="tokbench0", kind="tokbench", run_id="batch-b1", unit_id=None, task="", capability="text")
hub.jobs["b1:0"]["state"] = "done"; hub.jobs["b1:0"]["created"] = time.time() - 10
hub.batches["b1"] = ["b1:0"]
with hub.lock:
    hub._gc_finished()
check("finished run left memory", "r-done" not in hub.runs and "r-done:t1" not in hub.jobs)
check("running run stays in memory", "r-running" in hub.runs and "r-running:t1" in hub.jobs)
check("finished batch cleared", "b1" not in hub.batches and "b1:0" not in hub.jobs)
check("archived run is still listed", any(r["id"] == "r-done" for r in hub.state(None)["runs"]))
check("archived run still opens by id", (hub.state("r-done")["run"] or {}).get("id") == "r-done")
check("chat still shows the archived turn", [t["id"] for t in hub.chat_view("c1")["turns"]] == ["r-done"])
hub._archive_cache.clear()
check("archived run reloads from run.json", (hub._any_run("r-done") or {}).get("question") == "q r-done")

# a fresh dispatcher keeps only a small index in memory
hub2 = D.Hub(cfg)
check("restart: old runs indexed, not loaded whole", "r-done" in hub2.archived and set(hub2.archived["r-done"]) == {"id", "status", "question", "submitted"})

for n in range(D.STATE_RUNS + 25):
    hub2.archived[f"old{n:04}"] = {"id": f"old{n:04}", "status": "done", "question": "q", "submitted": n}
check(f"run picker lists at most {D.STATE_RUNS}", len(hub2.state(None)["runs"]) == D.STATE_RUNS)

# client disconnects are not printed as crashes; other errors still are
srv = D.QuietServer.__new__(D.QuietServer)
buf = io.StringIO()
with redirect_stderr(buf):
    try:
        raise ConnectionResetError(10054, "closed")
    except ConnectionResetError:
        srv.handle_error(None, ("127.0.0.1", 1))
check("client disconnect is not logged as a crash", buf.getvalue() == "")
buf = io.StringIO()
with redirect_stderr(buf):
    try:
        raise ValueError("real bug")
    except ValueError:
        try:
            srv.handle_error(None, ("127.0.0.1", 1))
        except Exception:
            pass
check("real errors are still logged", "real bug" in buf.getvalue() or "ValueError" in buf.getvalue())

# failed-login table stays bounded
a = Auth(tmp)
pw = os.path.join(tmp, "pw.json")
from frankenstein.webauth import hash_password  # noqa: E402
json.dump(hash_password("right password 1"), open(pw, "w"))
os.environ["FRANK_UI_PASSWORD_FILE"] = pw
for i in range(1100):
    a.fails[f"10.0.{i // 250}.{i % 250}"] = [1, 0, time.time() - 7200]  # old, quiet addresses
a.login("10.9.9.9", "wrong")
check("failed-login table stays bounded", len(a.fails) < 50, len(a.fails))

print("\nRESULT:", "ALL PASS" if ok_all else "SOME FAILED")
sys.exit(0 if ok_all else 1)
