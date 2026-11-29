"""General mode end to end on one machine: question + file -> plan -> tasks on devices -> combine.

Devices are tools/stub_device.py processes (SIMULATED; 'ollama' stubs forward to this machine's Ollama, so the
text tasks get real model output). Coordinator: offline-rules TEST MODE (not Gemma). Relay: DIRECT test mode.
  py tests/test_general.py
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["FRANK_COORD_PROVIDER"] = "offline-rules"
os.environ["FRANK_DEVICES"] = "none"  # never the real cluster
os.environ["FRANK_UI_PASSWORD_FILE"] = "none"  # tests never use the real web UI password
os.environ["FRANK_RELAY"] = "direct"
OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name, "" if cond else detail)


def main():
    use_ollama = subprocess.run(["curl", "-s", "-m", "3", "http://127.0.0.1:11434/api/version"], capture_output=True).returncode == 0
    mode = "ollama" if use_ollama else "sim"
    devs = {"g-info": ("text", 8731, mode), "g-write": ("summarize", 8732, mode), "g-code": ("code", 8733, "sim"),
            "g-think": ("check", 8734, mode), "g-img": ("illustrate", 8735, "sim"), "g-emb": ("embed", 8736, "sim")}
    tmp = tempfile.mkdtemp(prefix="frank-gen-")
    procs = []
    for d, (cap, port, m) in devs.items():
        k = secrets.token_urlsafe(24)
        open(os.path.join(tmp, d), "w").write(k)
        os.environ[f"FRANK_KEY_{d.upper().replace('-', '_')}"] = k
        procs.append(subprocess.Popen([sys.executable, os.path.join(ROOT, "tools", "stub_device.py"), "--port", str(port),
                                       "--key-file", os.path.join(tmp, d), "--label", d, "--mode", m, "--delay", "0.5"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(2)
    try:
        from frankenstein.common import load_config
        from frankenstein.dispatcher import Hub
        from frankenstein.devices import start_executors
        kind = {"embed": "embed", "illustrate": "sd"}
        hub = Hub(load_config())
        start_executors(hub, {"relay": {"mode": "direct"}, "health_interval_s": 1, "devices": [
            {"id": d, "host": "127.0.0.1", "simulated": True,
             "services": [{"name": cap, "kind": kind.get(cap, "llama_chat"), "capability": cap, "port": port, "model": f"stub-{d}"}]}
            for d, (cap, port, _) in devs.items()]})
        time.sleep(3)
        venue = (b"Alder Street Community Hall - rental rules\n\nRenter access begins at 4:30 p.m.\n\n"
                 b"All guests must exit by 9:30 p.m. Amplified sound must end by 9:00 p.m.")
        q = ("Using the venue file, write a short announcement for club members, write a Python function that "
             "adds two numbers, and make a poster image of a robot showcase.")
        run = hub.create_run(q, [("venue_rules.txt", venue)], {"mode": "general", "illustration": False})
        t0 = time.time()
        while run["status"] not in ("done", "error") and time.time() - t0 < 300:
            time.sleep(0.5)
        v = hub.state(run["id"])["run"]
        g = v.get("general") or {}
        check("general run finished", v["status"] == "done", v.get("error"))
        caps = [t["capability"] for t in g.get("plan", {}).get("tasks", [])]
        check("plan has image, code, information and writing tasks",
              set(caps) >= {"image", "code", "information", "writing"}, caps)
        res = g.get("results", {})
        by_cap = {t["capability"]: res.get(t["id"], {}) for t in g["plan"]["tasks"]}
        check("each task ran on the device for its capability",
              by_cap["information"].get("device") == "g-info" and by_cap["writing"].get("device") == "g-write"
              and by_cap["code"].get("device") == "g-code" and by_cap["image"].get("device") == "g-img", {c: r.get("device") for c, r in by_cap.items()})
        check("image task saved a PNG and serves it", by_cap["image"].get("image_url", "").endswith(".png")
              and open(os.path.join(ROOT, "runs", run["id"], "img", os.path.basename(by_cap["image"]["image_url"])), "rb").read()[1:4] == b"PNG")
        info_t = next(t for t in g["plan"]["tasks"] if t["capability"] == "information")
        write_t = next(t for t in g["plan"]["tasks"] if t["capability"] == "writing")
        check("writing task depends on the information task", info_t["id"] in write_t["depends_on"], write_t)
        wj = next(j for j in v["jobs"] if j["short"] == write_t["id"])
        ij = next(j for j in v["jobs"] if j["short"] == info_t["id"])
        check("writing started only after information finished",
              wj["history"][-1]["start"] >= ij["history"][-1]["end"] - 0.01, (wj["history"][-1]["start"], ij["history"][-1]["end"]))
        check("information task read the attached file", "venue_rules.txt#s1" in (by_cap["information"].get("sources") or [])
              or any("venue_rules" in s for s in by_cap["information"].get("sources") or []), by_cap["information"].get("sources"))
        check("tasks ran in parallel on different devices (overlap > 0)", v["overlap"]["process_overlap_s"] > 0, v["overlap"])
        check("combined answer contains every task's output", g.get("answer") and all(
            t["id"] in g["answer"]["answer"] for t in g["plan"]["tasks"]), (g.get("answer") or {}).get("answer", "")[:200])
        print(f"   ({'real Qwen via Ollama' if use_ollama else 'simulated'} text outputs) information said: "
              f"{(by_cap['information'].get('text') or '')[:160]!r}")
    finally:
        for p in procs:
            p.kill()
    print("\nRESULT:", "ALL PASS" if OK else "FAILURES")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
