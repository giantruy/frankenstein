"""Start the one-machine TEST cluster from config/devices.test.json (stand-ins and SIMULATED devices, labelled).

  py tools/local_cluster.py            # Ctrl+C stops everything
Starts: one stub per simulated service (tools/stub_device.py), the REAL PP-OCRv6 service for ppocr services
(OCR environment from scripts/setup_ocr.ps1), the SD service with its SIMULATED mock backend, the n8n EMULATOR, and
the dispatcher in n8n-relay mode with the n8n-gemma coordinator (Gemma STAND-IN = qwen2.5 via Ollama).
Logs: runs/_local/<name>.log. Keys: secrets/*.key (made here if missing; never printed).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(ROOT, "config", "devices.test.json")
OCR_PY = os.path.join(os.environ.get("LOCALAPPDATA", ""), "frankenstein-ocr", "venv", "Scripts", "python.exe")


def main():
    py = sys.executable
    subprocess.run([py, os.path.join(ROOT, "tools", "make_keys.py"), "--devices", CFG], check=True, cwd=ROOT)
    cfg = json.load(open(CFG, encoding="utf-8"))
    logs = os.path.join(ROOT, "runs", "_local")
    os.makedirs(logs, exist_ok=True)
    procs = []

    def start(name, args, env=None, exe=None):
        f = open(os.path.join(logs, name + ".log"), "w")
        p = subprocess.Popen([exe or py, *args], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                             env={**os.environ, "PYTHONUNBUFFERED": "1", **(env or {})})
        procs.append((name, p))
        return p

    for d in cfg["devices"]:
        kf = os.path.join("secrets", f"{d['id']}.key")
        for s in d["services"]:
            name = f"{d['id']}-{s['name']}"
            if s["kind"] == "ppocr":
                start(name, ["-m", "services.ocr_server", "--host", "127.0.0.1", "--port", str(s["port"]), "--key-file", kf],
                      exe=OCR_PY if os.path.exists(OCR_PY) else py)
            elif s["kind"] == "sd":
                start(name, ["-m", "services.sd_turbo_server", "--host", "127.0.0.1", "--port", str(s["port"]),
                             "--key-file", kf, "--backend", "mock"])
            else:
                mode = (s.get("stub") or d.get("stub") or {}).get("mode", "sim")
                start(name, [os.path.join("tools", "stub_device.py"), "--port", str(s["port"]), "--key-file", kf,
                             "--label", f"{d['id']}/{s['name']}", "--mode", mode])
    start("n8n-emulator", [os.path.join("tools", "n8n_emulator.py"), "--devices", CFG])
    wkey = open(os.path.join(ROOT, "secrets", "dispatcher-webhook.key"), encoding="utf-8").read().strip()
    time.sleep(2)
    start("dispatcher", ["-m", "frankenstein.dispatcher", "--host", "127.0.0.1", "--port", "8700"],
          env={"FRANK_DEVICES": CFG, "FRANK_N8N_WEBHOOK_KEY": wkey, "FRANK_COORD_PROVIDER": "n8n-gemma",
               "FRANK_COORD_MODEL": "STAND-IN(qwen2.5:1.5b via Ollama) for gemma-4-E2B"})
    print(f"started {len(procs)} processes; board http://127.0.0.1:8700/ ; logs in runs/_local/. Ctrl+C to stop.", flush=True)
    try:
        while True:
            time.sleep(2)
            for name, p in procs:
                if p.poll() is not None:
                    print(f"{name} exited with {p.returncode}; see runs/_local/{name}.log", flush=True)
                    procs.remove((name, p))
    except KeyboardInterrupt:
        pass
    finally:
        for _, p in procs:
            p.terminate()


if __name__ == "__main__":
    main()
