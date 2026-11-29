"""Workflow tests: code checks, escalation routing, and the optional illustration job.

No models and no cloud: the coordinator is the offline-rules TEST MODE and workers are SIMULATED.
  1. checks      date check rejects February 30 (and wrong weekdays), calculator checks totals, quote check
  2. pipeline    club packet through the real dispatcher pipeline with a scripted worker: the conflicting venue
                 access times, the impossible poster date and the wrong budget total are escalated with reasons,
                 reach the event brief as open decisions with both sources cited; routine facts are not escalated
  3. illustration  image worker missing / fails its memory preflight / goes offline mid-job: the document run
                 still finishes and the brief shows the illustration as unavailable; a healthy image worker that
                 connects later picks up the queued job
  py tests/test_workflow.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
os.environ["FRANK_COORD_PROVIDER"] = "offline-rules"
os.environ["FRANK_DEVICES"] = "none"  # never the real cluster
os.environ["FRANK_UI_PASSWORD_FILE"] = "none"  # tests never use the real web UI password

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, detail if not cond or detail else "")


# ------------------------------------------------------------------ 1. code checks
def test_checks():
    from frankenstein.checks import finding_checks, parse_date, unit_checks
    from frankenstein.common import verify_quote
    d = parse_date("Saturday, February 30, 2027")
    check("date check rejects February 30, 2027", d and d["valid"] is False, d)
    d = parse_date("Saturday, March 6, 2027")
    check("date check accepts Saturday, March 6, 2027", d["valid"] and d["weekday_ok"], d)
    d = parse_date("Friday, March 6, 2027")
    check("weekday check catches Friday, March 6, 2027 (a Saturday)", d["valid"] and d["weekday_ok"] is False, d)
    check("leap day: Feb 29, 2028 valid, Feb 29, 2027 invalid",
          parse_date("Feb 29, 2028")["valid"] and not parse_date("Feb 29, 2027")["valid"])
    page2 = open(os.path.join(ROOT, "packets", "club", "budget.txt"), encoding="utf-8").read().split("-----")[1]
    uc = unit_checks({"line_item_amounts": {"value": "$45.00; $28.40; $19.99; $12.60"},
                      "stated_total": {"value_norm": "115.99"}}, page2)
    c = uc["stated_total"][0]
    check("calculator flags budget page 2 (items 105.99 vs stated 115.99)", c["ok"] is False and c["items_sum"] == 105.99,
          c["detail"])
    uc = unit_checks({"line_item_amounts": {"value": "$84.00; $36.50; $12.25"}, "stated_total": {"value_norm": "132.75"}}, None)
    check("calculator accepts budget page 1 (132.75)", uc["stated_total"][0]["ok"] is True)
    check("quote check: invented quote is not_found",
          verify_quote("Renter access begins at 4:00 p.m.", "Renter access begins at 5:00 p.m.")["status"] != "verified")
    fc = finding_checks({"value": "10 days", "value_norm": "10 days", "type": "time", "evidence": {"status": "verified"},
                         "value_in_quote": False})
    check("clock-time check rejects '10 days' in a time field", any(x["check"] == "clock_time" and x["ok"] is False for x in fc))


# ------------------------------------------------------------------ 2. pipeline with a scripted worker
def _scripted_outputs(units):
    """What a careful worker would return for the units that matter; null elsewhere (quotes copied from the sources)."""
    def q(unit, phrase):
        assert phrase in units[unit]["text"], (unit, phrase)
        return phrase
    o = {
        "venue_packet.pdf#p1": {"venue_access_start": ("5:00 p.m.", q("venue_packet.pdf#p1", "Renter access begins at 5:00 p.m.")),
                                "teardown_deadline": ("11:00 p.m.", q("venue_packet.pdf#p1", "Teardown must be complete by 11:00 p.m."))},
        "venue_packet.pdf#p2": {"venue_access_start": ("5:30 p.m.", q("venue_packet.pdf#p2", "Saturday renter access begins at 5:30 p.m."))},
        "email_thread.txt#m1": {"sender": ("Nadia Ferreira", q("email_thread.txt#m1", "From: Nadia Ferreira")),
                                "setup_start_time": ("5:00 p.m.", q("email_thread.txt#m1", "setup at 5:00 p.m."))},
        "event_notices.txt#s1": {"event_date": ("Saturday, March 6, 2027", q("event_notices.txt#s1", "Saturday, March 6, 2027"))},
        "event_notices.txt#s2": {"event_date": ("Saturday, February 30, 2027", q("event_notices.txt#s2", "Saturday, February 30, 2027"))},
        "budget.txt#s1": {"line_item_amounts": ("$84.00; $36.50; $12.25", q("budget.txt#s1", "Hot chocolate (Comet Cafe): $84.00")),
                          "stated_total": ("$132.75", q("budget.txt#s1", "Total: $132.75"))},
        "budget.txt#s2": {"line_item_amounts": ("$45.00; $28.40; $19.99; $12.60", q("budget.txt#s2", "Red-light flashlights: $45.00")),
                          "stated_total": ("$115.99", q("budget.txt#s2", "Total: $115.99"))},
        "volunteer_signups.txt#s3": {"volunteer_name": ("Noor Abbasi", q("volunteer_signups.txt#s3", "Name: Noor Abbasi"))},
        "volunteer_signups.txt#s1": {"volunteer_name": ("Tomas Reyes", q("volunteer_signups.txt#s1", "Name: Tomas Reyes")),
                                     "availability_start": ("7:00 p.m.", q("volunteer_signups.txt#s1", "Available from: 7:00 p.m."))},
    }
    return o


def test_pipeline():
    from frankenstein.common import load_config
    from frankenstein.dispatcher import Hub
    import score_run
    hub = Hub(load_config())
    files = [(n, open(os.path.join(ROOT, "packets", "club", n), "rb").read()) for n in sorted(os.listdir(os.path.join(ROOT, "packets", "club")))]
    for wid, mid in (("scriptA", "sim-a"), ("scriptB", "sim-b")):
        hub.register({"worker_id": wid, "hostname": wid, "machine_id": mid, "simulated": True,
                      "models": [{"name": m} for m in hub.cfg["models"].values()]})
    stop = threading.Event()
    run_holder = {}

    def worker(wid):
        while not stop.is_set():
            job = hub.pull(wid, 0.5)
            if not job or job == "unknown":
                continue
            outs = _scripted_outputs(hub.runs[job["run_id"]]["units"]).get(job["unit_id"], {})
            out = {f["name"]: {"value": outs.get(f["name"], (None, None))[0], "quote": outs.get(f["name"], (None, None))[1]}
                   for f in (job.get("schema") or {}).get("fields", [])}
            time.sleep(0.05)
            hub.complete(wid, job["id"], {"worker_id": wid, "lease_id": job["lease_id"], "output": out,
                                          "model_reported": "SIMULATED(scripted)", "wall_s": 0.05})
    ts = [threading.Thread(target=worker, args=(w,), daemon=True) for w in ("scriptA", "scriptB")]
    for t in ts:
        t.start()
    run = hub.create_run("Create an event brief for the Spring Star Party.", files, {})
    deadline = time.time() + 60
    while run["status"] not in ("done", "error") and time.time() < deadline:
        time.sleep(0.2)
    stop.set()
    view = hub.state(run["id"])["run"]
    run_holder["view"] = view
    check("pipeline run finished", view["status"] == "done", view.get("error"))
    esc = view["escalations"]
    print("   escalations:", [(e["id"], e["type"], e["topic"]) for e in esc])
    acc = [e for e in esc if e["topic"] == "sources disagree on the venue access time"]
    check("conflicting venue access times escalated, both pages cited",
          acc and set(acc[0]["units"]) == {"venue_packet.pdf#p1", "venue_packet.pdf#p2"}, acc)
    check("escalation carries its reason", acc and "17:00" in acc[0]["reason"] and "17:30" in acc[0]["reason"],
          acc and acc[0]["reason"])
    check("impossible poster date escalated as a failed date check",
          any(e["type"] == "check_failed" and "event_notices.txt#s2" in e["units"] and "February 30" in e["reason"] for e in esc))
    check("wrong budget total escalated by the calculator",
          any(e["type"] == "check_failed" and "budget.txt#s2" in e["units"] and "105.99" in e["reason"] for e in esc))
    check("setup before (later) venue access escalated",
          any(e["type"] == "venue_rule" and "email_thread.txt#m1" in e["units"] for e in esc))
    check("routine verified facts NOT escalated (budget page 1, valid newsletter date)",
          not any(u in ("budget.txt#s1", "event_notices.txt#s1") for e in esc for u in e["units"] if e["type"] == "check_failed"))
    check("blank availability found by code as missing",
          any(m["unit_id"] == "volunteer_signups.txt#s3" for m in view["missing"]))
    fin = view["final"] or {}
    check("event brief validated (every open decision and missing item cited)", not view["final_errors"], view["final_errors"])
    key = json.load(open(os.path.join(ROOT, "answer_keys", "club.json"), encoding="utf-8"))
    sf = score_run.score_final(view, key)
    for c in sf["checks"]:
        if c["check"].startswith(("conflict", "flag", "schedule:respect", "question")):
            check(f"brief check {c['check']}", c["pass"])
    il = view["illustration"]
    check("no image worker: run finished and illustration shown as unavailable",
          il["status"] == "unavailable" and view["status"] == "done", il)
    return hub


def test_ocr_dependency():
    """A scanned page whose OCR fails for good: its extraction job fails visibly (the run never hangs)."""
    from frankenstein.common import load_config
    from frankenstein.dispatcher import Hub
    hub = Hub(load_config())
    hub.register({"worker_id": "o", "hostname": "o", "machine_id": "sim-o", "simulated": True, "capabilities_wanted": ["text", "ocr"],
                  "ocr": {"ok": True}, "models": [{"name": m} for m in hub.cfg["models"].values()]})
    check("worker that passed the OCR preflight offers 'ocr'", "ocr" in hub.workers["o"]["capabilities"],
          hub.workers["o"]["capabilities"])
    hub.add_job(id="r:o1", short="o1", kind="ocr", run_id="r", unit_id="f.png", task="OCR", capability="ocr")
    hub.add_job(id="r:j1", short="j1", kind="extract", run_id="r", unit_id="f.png", task="t", capability="text",
                depends_on=["r:o1"], schema={"name": "x", "fields": []})
    for _ in range(hub.cfg["dispatcher"]["max_attempts"]):
        job = hub.pull("o", 1)
        hub.complete("o", job["id"], {"lease_id": job["lease_id"], "error": "simulated OCR crash"})
    check("OCR failed after max attempts -> dependent extraction failed, not stuck",
          hub.jobs["r:o1"]["state"] == "failed" and hub.jobs["r:j1"]["state"] == "failed", hub.jobs["r:j1"].get("error"))


# ------------------------------------------------------------------ 3. illustration worker unavailable / offline
PORT = 8712
BASE = f"http://127.0.0.1:{PORT}"


def _get(path):
    return json.load(urllib.request.urlopen(BASE + path, timeout=10))


def _post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=10))


def _wait(pred, timeout):
    t = time.time() + timeout
    while time.time() < t:
        v = pred()
        if v:
            return v
        time.sleep(0.5)
    return None


def test_illustration():
    env = {**os.environ, "FRANK_COORD_PROVIDER": "offline-rules", "PYTHONUNBUFFERED": "1", "FRANK_DEVICES": "none", "FRANK_UI_PASSWORD_FILE": "none"}
    cfg_path = os.path.join(ROOT, "tests", "illus.config.json")
    with open(cfg_path, "w") as f:
        json.dump({"dispatcher": {"heartbeat_timeout_s": 6}}, f)
    env["FRANK_CONFIG"] = cfg_path
    py = sys.executable
    logs = os.path.join(ROOT, "tests", "logs")
    os.makedirs(logs, exist_ok=True)

    def start(args, name):
        return subprocess.Popen([py, *args], cwd=ROOT, env=env, stdout=open(os.path.join(logs, name + ".log"), "w"),
                                stderr=subprocess.STDOUT)
    procs = [start(["-m", "frankenstein.dispatcher", "--host", "127.0.0.1", "--port", str(PORT)], "dispatcher")]
    time.sleep(1.5)
    mock = ["-m", "frankenstein.worker", "--dispatcher", BASE, "--backend", "mock"]
    procs.append(start([*mock, "--name", "text1", "--mock-seconds", "0.3", "--caps", "text"], "text1"))
    # fails its memory preflight (needs more free RAM than any laptop has)
    procs.append(start([*mock, "--name", "imgbig", "--caps", "illustrate", "--illustrate-backend", "mock",
                        "--illustrate-min-free-gb", "999"], "imgbig"))
    try:
        _wait(lambda: len(_get("/api/state")["workers"]) >= 2 and all(
            w.get("illustrate") or w["worker_id"].endswith("text1") for w in _get("/api/state")["workers"]), 20)
        ws = {w["worker_id"].split("-")[-1]: w for w in _get("/api/state")["workers"]}
        check("image worker that fails the memory preflight does not offer image generation",
              "illustrate" not in ws["imgbig"]["capabilities"] and ws["imgbig"]["illustrate"]["ok"] is False,
              ws["imgbig"].get("illustrate"))
        rid = _post("/api/runs", {"question": "brief", "packet": "club"})["run_id"]
        run = _wait(lambda: (lambda r: r if r["status"] in ("done", "error") else None)(_get(f"/api/state?run={rid}")["run"]), 90)
        check("run 1 finished without an image worker", run and run["status"] == "done", run and run.get("error"))
        il = run["illustration"]
        check("run 1 illustration unavailable, with the preflight reason",
              il["status"] == "unavailable" and "memory/time check" in il["reason"], il)
        # an image worker that passes its preflight, picks up the queued illustration and goes offline mid-job
        procs.append(start([*mock, "--name", "imgdies", "--caps", "illustrate", "--illustrate-backend", "mock",
                            "--illustrate-min-free-gb", "0.1", "--mock-illustrate-seconds", "25", "--exit-during-job", "1"],
                           "imgdies"))
        il = _wait(lambda: (lambda x: x if x["status"] == "generating" else None)(
            _get(f"/api/state?run={rid}")["run"]["illustration"]), 30)
        check("queued illustration started on the new image worker", il, il)
        il = _wait(lambda: (lambda x: x if x["status"] == "unavailable" and x["attempts"] >= 1 else None)(
            _get(f"/api/state?run={rid}")["run"]["illustration"]), 40)
        check("image worker offline mid-job -> illustration unavailable ('went offline')", il and "offline" in il["reason"], il)
        j = next(j for j in _get(f"/api/state?run={rid}")["run"]["jobs"] if j["kind"] == "illustrate")
        check("the lost image attempt is in the job history", any(h["outcome"].startswith("lost") for h in j["history"]),
              [h["outcome"] for h in j["history"]])
        check("run 1 document results untouched by the image failure",
              _get(f"/api/state?run={rid}")["run"]["status"] == "done")
        # a healthy image worker connects: the queued job runs, and a new run includes its illustration
        procs.append(start([*mock, "--name", "imgok", "--caps", "illustrate", "--illustrate-backend", "mock",
                            "--illustrate-min-free-gb", "0.1", "--mock-illustrate-seconds", "6"], "imgok"))
        il3 = _wait(lambda: (lambda x: x if x["status"] == "done" else None)(
            _get(f"/api/state?run={rid}")["run"]["illustration"]), 40)
        check("queued illustration completes when a healthy image worker connects (SIMULATED image)",
              il3 and il3.get("image_url") and il3.get("simulated"), il3)
        if il3:
            img = urllib.request.urlopen(BASE + il3["image_url"], timeout=10).read()
            check("illustration image is served", img[1:4] == b"PNG", len(img))
        rid2 = _post("/api/runs", {"question": "brief", "packet": "club"})["run_id"]
        run2 = _wait(lambda: (lambda r: r if r["status"] in ("done", "error") else None)(_get(f"/api/state?run={rid2}")["run"]), 90)
        check("run 2 brief finished without waiting for its illustration",
              run2["status"] == "done" and run2["illustration"]["status"] in ("pending", "generating", "done"),
              run2["illustration"]["status"])
        il4 = _wait(lambda: (lambda x: x if x["status"] == "done" else None)(
            _get(f"/api/state?run={rid2}")["run"]["illustration"]), 40)
        check("run 2 illustration done afterwards", il4, il4)
    finally:
        for p in procs:
            p.kill()
        os.remove(cfg_path)


if __name__ == "__main__":
    print("== 1. code checks"); test_checks()
    print("== 2. escalation pipeline (scripted SIMULATED worker, offline-rules coordinator)"); test_pipeline()
    print("== 2b. OCR prerequisite failure"); test_ocr_dependency()
    print("== 3. optional illustration job"); test_illustration()
    print("\nRESULT:", "ALL PASS" if OK else "FAILURES")
    sys.exit(0 if OK else 1)
