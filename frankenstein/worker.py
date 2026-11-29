"""Frankenstein worker: runs on each laptop, pulls compatible jobs, runs Ollama, reports structured results.

  py -m frankenstein.worker --dispatcher http://<dispatcher-ip>:8700
  python3 -m frankenstein.worker --dispatcher http://<dispatcher-ip>:8700 --pull-models

Standard library only. Ollama must be running locally (default http://127.0.0.1:11434).
Model IDs come from the dispatcher's config, so they are set in one place.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import platform
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib

NULLISH = {"", "null", "none", "n/a", "na", "not specified", "not stated", "not provided", "unknown", "blank",
           "empty", "not mentioned", "not given", "-", "--", "nil", "not available", "(blank)"}


# ------------------------------------------------------------------ machine facts
def machine_facts() -> dict:
    sysname = platform.system()
    cpu, ram_gb, model, mid = platform.processor() or platform.machine(), None, None, None
    try:
        if sysname == "Windows":
            import ctypes
            import winreg

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MS(); ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            ram_gb = round(ms.ullTotalPhys / 2**30, 1)
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            cpu = winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
            try:
                k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS")
                model = winreg.QueryValueEx(k, "SystemProductName")[0]
            except OSError:
                pass
            k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                               winreg.KEY_READ | winreg.KEY_WOW64_64KEY)
            mid = winreg.QueryValueEx(k, "MachineGuid")[0]
        elif sysname == "Linux":
            for line in open("/proc/cpuinfo"):
                if line.lower().startswith(("model name", "hardware")):
                    cpu = line.split(":", 1)[1].strip(); break
            for line in open("/proc/meminfo"):
                if line.startswith("MemTotal"):
                    ram_gb = round(int(line.split()[1]) / 2**20, 1)
            for p in ("/sys/devices/virtual/dmi/id/product_name", "/proc/device-tree/model"):
                if os.path.exists(p):
                    model = open(p, errors="ignore").read().strip("\x00\n "); break
            if os.path.exists("/etc/machine-id"):
                mid = open("/etc/machine-id").read().strip()
        elif sysname == "Darwin":
            sc = lambda k: subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()  # noqa
            cpu = sc("machdep.cpu.brand_string") or cpu
            ram_gb = round(int(sc("hw.memsize") or 0) / 2**30, 1)
            model = sc("hw.model")
            out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True).stdout
            for line in out.splitlines():
                if "IOPlatformUUID" in line:
                    mid = line.split('"')[-2]
    except Exception:
        pass
    mid = mid or f"{uuid.getnode():x}"
    return {"os": f"{sysname} {platform.release()}", "arch": platform.machine(), "cpu": cpu, "ram_gb": ram_gb,
            "model": model, "machine_id": hashlib.sha256(mid.encode()).hexdigest()[:12]}


def system_ram() -> tuple[float, float] | None:
    """(used_gb, total_gb) for the whole machine, or None if unknown."""
    try:
        if platform.system() == "Windows":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            ms = MS(); ms.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
            return (ms.ullTotalPhys - ms.ullAvailPhys) / 2**30, ms.ullTotalPhys / 2**30
        if os.path.exists("/proc/meminfo"):
            mi = {ln.split(":")[0]: int(ln.split()[1]) for ln in open("/proc/meminfo") if ":" in ln}
            return (mi["MemTotal"] - mi.get("MemAvailable", mi.get("MemFree", 0))) / 2**20, mi["MemTotal"] / 2**20
        if platform.system() == "Darwin":
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout) / 2**30
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
            page = 16384 if "16384" in vm.splitlines()[0] else 4096
            free = sum(int(ln.split()[-1].strip(".")) for ln in vm.splitlines()
                       if ln.startswith(("Pages free", "Pages inactive", "Pages speculative")))
            return total - free * page / 2**30, total
    except Exception:
        return None
    return None


class RamSampler:
    """Samples whole-system RAM every 0.5 s; keeps the peak since the last reset (benchmark: peak per leg)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.peak, self.since, self.last = 0.0, time.time(), None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            r = system_ram()
            if r:
                with self.lock:
                    self.last = r
                    self.peak = max(self.peak, r[0])
            time.sleep(0.5)

    def reset(self):
        with self.lock:
            self.peak, self.since = (self.last[0] if self.last else 0.0), time.time()

    def snapshot(self) -> dict | None:
        with self.lock:
            if not self.last:
                return None
            return {"used_gb": round(self.last[0], 2), "total_gb": round(self.last[1], 2),
                    "peak_gb": round(self.peak, 2), "peak_since": self.since}


def write_png(path: str, w: int = 256, h: int = 256, seed: int = 0):
    """Tiny pure-Python PNG (used only by the SIMULATED illustration backend)."""
    raw = bytearray()
    for y in range(h):
        raw.append(0)  # PNG filter type 0 for each row
        for x in range(w):
            raw += bytes(((x * 255 // w + seed) % 256, (y * 255 // h) % 256, 160))
    rows = bytes(raw)
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)  # noqa
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


# ------------------------------------------------------------------ http helpers
def http_json(url: str, body: dict | None = None, timeout: float = 30):
    from .common import dispatcher_headers  # the dispatcher key, when the web UI has a login
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers=dispatcher_headers(),
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return r.status, (json.loads(raw) if raw else None)


def http_bytes(url: str, timeout: float = 60) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


# ------------------------------------------------------------------ prompts
SYS_EXTRACT = (
    "You read ONE {what} and fill in fields. Reply with JSON only.\n"
    "Rules:\n"
    "- value: copy the answer exactly as it is written in the document. Use null if the document does not state it. "
    "Never reuse a time that belongs to a different activity, and never take a value from these instructions.\n"
    "- quote: the exact words copied from the document that contain the value (verbatim, at most 30 words). "
    "null if value is null.\n"
    "{bbox_rule}")
BBOX_RULE = ("- bbox: [x1, y1, x2, y2] on a 0-1000 scale around the handwriting that gives the value; null if the line "
             "is blank.\n")


def build_messages(job: dict, image_b64: str | None) -> tuple[list, dict]:
    fields = job["schema"]["fields"]
    is_img = job.get("unit_kind") == "image"
    is_ocr = job.get("unit_kind") == "ocr_text"
    what = ("scanned, handwritten form (attached image)" if is_img else
            "scanned form, as read by OCR (one printed row per line; handwriting may contain OCR mistakes)" if is_ocr
            else "document passage")
    sys_prompt = SYS_EXTRACT.format(what=what, bbox_rule=BBOX_RULE if is_img else "")
    flines = "\n".join(f"- {f['name']} ({f['type']}): {f['description']}" for f in fields)
    user = f"Task: {job['task']}\n\nFields:\n{flines}\n"
    rc = job.get("recheck")
    if rc:
        prev = "; ".join(f"{k} = {v.get('value')!r}" for k, v in (rc.get("previous") or {}).items())
        user += (f"\nThis is a focused RE-CHECK. A previous reading gave: {prev}. Reason for the re-check: {rc.get('reason')}. "
                 "Read the document again carefully and answer from the document only; if a line is blank, answer null.\n")
    if is_img:
        user += f"\nDocument: the attached scanned image ({job['unit_id']}).\nReturn JSON with every field."
    else:
        user += f"\nDocument ({job['unit_id']}):\n<<<\n{job['unit_text']}\n>>>\n\nReturn JSON with every field."
    item = {"type": "object", "properties": {"value": {"type": ["string", "null"]}, "quote": {"type": ["string", "null"]}},
            "required": ["value", "quote"]}
    if is_img:
        item["properties"]["bbox"] = {"type": ["array", "null"], "items": {"type": "integer"}}
        item["required"] = ["value", "quote", "bbox"]
    schema = {"type": "object", "properties": {f["name"]: item for f in fields}, "required": [f["name"] for f in fields]}
    msg = {"role": "user", "content": user}
    if image_b64:
        msg["images"] = [image_b64]
    return [{"role": "system", "content": sys_prompt}, msg], schema


def clean_output(out: dict) -> dict:
    for k, v in list(out.items()):
        if isinstance(v, dict):
            val = v.get("value")
            if isinstance(val, (int, float)):
                v["value"] = str(val)
            if isinstance(v.get("value"), str) and v["value"].strip().lower().strip(".") in NULLISH:
                v["value"] = None
            if v.get("value") is None:
                v["quote"] = None
    return out


# ------------------------------------------------------------------ worker
class Worker:
    def __init__(self, args):
        self.a = args
        self.base = args.dispatcher.rstrip("/")
        self.facts = machine_facts()
        self.hostname = socket.gethostname()
        self.worker_id = f"{self.hostname}-{args.name}"
        if args.backend == "mock":  # SIMULATED workers never pose as a physical machine
            self.facts["machine_id"] = "sim-" + hashlib.sha256(self.worker_id.encode()).hexdigest()[:8]
        self.caps = [c.strip() for c in args.caps.split(",") if c.strip()]
        self.ram = RamSampler()
        self.warm = {}
        self.illustrate = None
        self.ocr = None
        self.ocr_info = None
        self.current = None
        self.hb_paused_until = 0.0
        self.jobs_seen = 0
        self.gen = {}
        self.gen_by_cap = {}

    def log(self, *m):
        print(time.strftime("%H:%M:%S"), f"[{self.worker_id}]", *m, flush=True)

    # -- ollama
    def ollama_models(self) -> list[dict]:
        if self.a.backend == "mock":
            return [{"name": n, "digest": "mock", "quantization": "mock", "parameters": "mock"} for n in self.a.mock_models]
        _, tags = http_json(self.a.ollama + "/api/tags")
        out = []
        for m in tags.get("models", []):
            d = m.get("details") or {}
            out.append({"name": m["name"], "digest": m.get("digest", "")[:12], "quantization": d.get("quantization_level"),
                        "parameters": d.get("parameter_size"), "family": d.get("family"), "size_mb": m.get("size", 0) // 10**6})
        return out

    def ensure_models(self, required: dict, have: list[dict]) -> list[dict]:
        names = {m["name"] for m in have}
        for cap, model in required.items():
            if model in names or cap not in self.caps:
                continue
            if self.a.pull_models and self.a.backend == "ollama":
                self.log(f"pulling {model} for capability '{cap}' ...")
                req = urllib.request.Request(self.a.ollama + "/api/pull", data=json.dumps({"model": model, "stream": False}).encode(),
                                             headers={"Content-Type": "application/json"})
                urllib.request.urlopen(req, timeout=3600).read()
            else:
                self.log(f"WARNING: model {model} for capability '{cap}' is missing; this worker will not get '{cap}' jobs. "
                         f"Run: ollama pull {model}  (or start with --pull-models)")
        return self.ollama_models()

    def register(self):
        version = "mock"
        if self.a.backend == "ollama":
            _, v = http_json(self.a.ollama + "/api/version")
            version = v.get("version")
        models = self.ollama_models()
        info = {"worker_id": self.worker_id, "name": self.a.name, "hostname": self.hostname, "machine": self.facts,
                "machine_id": self.facts["machine_id"], "label": self.a.label, "backend": self.a.backend,
                "simulated": self.a.backend == "mock", "ollama_version": version, "models": models,
                "capabilities_wanted": self.caps, "warm": self.warm, "illustrate": self.illustrate, "ocr": self.ocr_info,
                "settings": {"one_job_at_a_time": True}}
        _, resp = http_json(self.base + "/api/workers/register", info)
        models2 = self.ensure_models(resp["required_models"], models)
        if models2 != models:
            info["models"] = models2
            _, resp = http_json(self.base + "/api/workers/register", info)
        self.gen = resp["generation"]
        self.gen_by_cap = resp.get("generation_by_capability") or {}
        self.log(f"registered with {self.base}: capabilities={resp['capabilities']} required={resp['required_models']}")
        return resp

    def heartbeat_loop(self):
        while True:
            time.sleep(2)
            if time.time() < self.hb_paused_until:
                continue
            try:
                code, _ = http_json(self.base + "/api/workers/heartbeat",
                                    {"worker_id": self.worker_id, "progress": self.current,
                                     "ram": self.ram.snapshot()}, timeout=10)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    self.log("dispatcher forgot us (restarted?) - re-registering")
                    try:
                        self.register()
                    except Exception as e2:
                        self.log("re-register failed:", e2)
            except Exception as e:
                self.log("heartbeat failed:", e)

    def run_ollama(self, model: str, messages: list, schema: dict | None, gen: dict) -> dict:
        opts = {k: gen[k] for k in ("temperature", "seed", "num_ctx", "num_predict") if k in gen}
        body = {"model": model, "messages": messages, "stream": False, "options": opts,
                "keep_alive": gen.get("keep_alive", "60m")}
        if schema:
            body["format"] = schema
        _, r = http_json(self.a.ollama + "/api/chat", body, timeout=1800)
        return r

    def execute(self, job: dict) -> dict:
        t0 = time.time()
        gen = job.get("generation") or self.gen
        if self.a.backend == "mock" and job["kind"] == "illustrate":
            return self.run_illustration(job, t0)
        if job["kind"] == "ocr":
            return self.run_ocr(job, t0)
        if self.a.backend == "mock":  # SIMULATED: no model runs. Used only to test dispatcher logic.
            time.sleep(self.a.mock_seconds)
            out = {f["name"]: {"value": None, "quote": None} for f in (job.get("schema") or {}).get("fields", [])}
            return {"output": out, "model_reported": f"SIMULATED({job['model']})", "wall_s": time.time() - t0,
                    "ollama": None, "simulated": True}
        if job["kind"] == "reset_warmup":
            return self.reset_warmup(job, gen, t0)
        if job["kind"] == "illustrate":
            return self.run_illustration(job, t0)
        if job["kind"] in ("tokbench", "warmup"):
            msgs = [{"role": "user", "content": job.get("prompt") or "Say hello."}]
            if job.get("source_path"):
                msgs[0]["images"] = [base64.b64encode(http_bytes(self.base + job["source_path"])).decode()]
            r = self.run_ollama(job["model"], msgs, None, gen)
            return {"output": None, "output_text": r["message"]["content"], "model_reported": r.get("model"),
                    "wall_s": time.time() - t0, "ollama": _ollama_stats(r)}
        img = None
        if job.get("unit_kind") == "image":
            img = base64.b64encode(http_bytes(self.base + job["source_path"])).decode()
        messages, schema = build_messages(job, img)
        last_err, prompt_tokens = None, 0
        ctx = int(gen.get("num_ctx", 2048))
        for attempt in range(2):
            g = dict(gen)
            if attempt:  # one retry on malformed/truncated JSON with a bigger token budget that still fits the window
                np_ = int(g.get("num_predict", 1024))
                g["num_predict"] = max(np_, min(np_ * 2, ctx - prompt_tokens - 16))
            r = self.run_ollama(job["model"], messages, schema, g)
            prompt_tokens = r.get("prompt_eval_count") or 0
            used = prompt_tokens + (r.get("eval_count") or 0)
            ctxinfo = {"num_ctx": ctx, "prompt_tokens": prompt_tokens, "output_tokens": r.get("eval_count"),
                       "full": used >= ctx}
            try:
                out = clean_output(json.loads(r["message"]["content"]))
                return {"output": out, "raw": r["message"]["content"][:4000], "model_reported": r.get("model"),
                        "wall_s": time.time() - t0, "ollama": _ollama_stats(r), "json_retries": attempt, "ctx": ctxinfo}
            except (json.JSONDecodeError, AttributeError) as e:
                last_err = f"model returned invalid JSON: {e}" + (" (context window full)" if ctxinfo["full"] else "")
        raise RuntimeError(last_err)

    def reset_warmup(self, job: dict, gen: dict, t0: float) -> dict:
        """Benchmark hygiene: unload every required model (drops Ollama's prompt/image caches), reload it on
        warm-up inputs that are not part of any batch, then time one calibration call per model."""
        p = job.get("payload") or {}
        imgs = [base64.b64encode(http_bytes(self.base + u)).decode() for u in p.get("warmup_images", [])]
        stats = {}
        models = {c: m for c, m in job["models"].items() if c in self.caps}
        for cap, model in models.items():
            http_json(self.a.ollama + "/api/generate", {"model": model, "keep_alive": 0}, timeout=120)
        time.sleep(1)
        self.ram.reset()
        for cap, model in models.items():
            def call(k):
                msg = {"role": "user", "content": f"Warm-up {k}: describe this in one sentence."}
                if cap == "image" and len(imgs) > k:
                    msg["images"] = [imgs[k]]
                elif cap != "image":
                    msg["content"] = f"Warm-up {k}: write two sentences about recycling old laptops."
                ts = time.time()
                r = self.run_ollama(model, [msg], None, {**gen, **self.gen_by_cap.get(cap, {}), "num_predict": 64})
                return time.time() - ts, r
            load_wall, r1 = call(0)
            calib_wall, r2 = call(1)
            st = _ollama_stats(r2)
            stats[cap] = {"model": model, "model_reported": r2.get("model"), "load_wall_s": round(load_wall, 2),
                          "ollama_load_s": round((r1.get("load_duration") or 0) / 1e9, 2),
                          "calibration_wall_s": round(calib_wall, 2),
                          "calibration_gen_tps": round(st["eval_count"] / (st["eval_duration"] / 1e9), 2) if st.get("eval_duration") else None}
        snap = self.ram.snapshot() or {}
        stats["_ram"] = {"peak_during_load_gb": snap.get("peak_gb"), "used_after_load_gb": snap.get("used_gb"),
                         "total_gb": snap.get("total_gb")}
        self.ram.reset()  # the next measured batch starts a fresh peak
        return {"output": stats, "model_reported": ", ".join(job["models"].values()), "wall_s": time.time() - t0,
                "ollama": None}

    # -- keep the extraction model warm
    def warm_models(self, required: dict):
        if self.a.backend != "ollama" or self.a.no_warm:
            return
        for cap, model in required.items():
            if cap not in self.caps:
                continue
            t = time.time()
            try:
                # same num_ctx as real jobs: Ollama reloads a model whenever num_ctx changes
                r = self.run_ollama(model, [{"role": "user", "content": "Reply with OK."}], None,
                                    {**self.gen, **self.gen_by_cap.get(cap, {}), "num_predict": 4})
                self.warm[model] = {"load_wall_s": round(time.time() - t, 2),
                                    "ollama_load_s": round((r.get("load_duration") or 0) / 1e9, 2),
                                    "keep_alive": self.gen.get("keep_alive"), "at": time.time()}
                self.log(f"{model} loaded and kept warm (load {self.warm[model]['ollama_load_s']} s, "
                         f"keep_alive {self.gen.get('keep_alive')})")
            except Exception as e:
                self.log(f"warm-up of {model} failed: {e}")

    # -- optional illustration (its own memory + timing check before it is offered)
    def _gen_image(self, prompt: str, out: str, timeout: float) -> dict:
        t0 = time.time()
        start_peak = self.ram.snapshot() or {}
        if self.a.illustrate_backend == "mock":
            time.sleep(self.a.mock_illustrate_seconds)
            write_png(out, seed=len(prompt))
        else:
            argv = [a.replace("{prompt}", prompt).replace("{out}", out)
                    for a in shlex.split(self.a.illustrate_cmd, posix=os.name != "nt")]
            argv = [a.strip('"') for a in argv]
            peak = [0.0]
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            while proc.poll() is None:
                r = system_ram()
                if r:
                    peak[0] = max(peak[0], r[0])
                if time.time() - t0 > timeout:
                    proc.kill()
                    raise TimeoutError(f"image generation exceeded {timeout:.0f}s")
                time.sleep(0.25)
            if proc.returncode != 0:
                raise RuntimeError(f"image command exited {proc.returncode}: {(proc.stderr.read() or b'')[-300:]!r}")
            start_peak["cmd_peak_gb"] = peak[0]
        if not os.path.exists(out) or os.path.getsize(out) < 50:
            raise RuntimeError("image command produced no image")
        snap = self.ram.snapshot() or {}
        return {"seconds": round(time.time() - t0, 1),
                "peak_ram_gb": round(max(start_peak.get("cmd_peak_gb", 0), snap.get("used_gb", 0)), 2)}

    def illustration_preflight(self):
        if self.a.illustrate_backend == "none":
            return
        backend = "SIMULATED (mock image backend)" if self.a.illustrate_backend == "mock" else self.a.illustrate_cmd.split()[0]
        r = system_ram() or (0.0, 0.0)
        free = r[1] - r[0]
        res = {"backend": backend, "simulated": self.a.illustrate_backend == "mock", "free_gb_before": round(free, 2),
               "total_gb": round(r[1], 2), "min_free_gb": self.a.illustrate_min_free_gb, "max_s": self.a.illustrate_max_s}
        if free < self.a.illustrate_min_free_gb:
            res.update(ok=False, reason=f"only {free:.1f} GB free with the extraction model loaded; the image model "
                                        f"needs {self.a.illustrate_min_free_gb} GB")
        else:
            out = os.path.join(tempfile.gettempdir(), f"frank_preflight_{os.getpid()}.png")
            try:
                m = self._gen_image("preflight test: a small lamp on a desk", out, self.a.illustrate_max_s)
                headroom = r[1] - m["peak_ram_gb"]
                res.update(m)
                if headroom < self.a.illustrate_headroom_gb:
                    res.update(ok=False, reason=f"peak RAM {m['peak_ram_gb']} GB leaves {headroom:.1f} GB headroom "
                                                f"(< {self.a.illustrate_headroom_gb} GB)")
                else:
                    res.update(ok=True, reason=f"test image in {m['seconds']} s, peak RAM {m['peak_ram_gb']} GB")
            except Exception as e:
                res.update(ok=False, reason=f"test generation failed: {e}")
            finally:
                if os.path.exists(out):
                    os.remove(out)
        self.illustrate = res
        self.log(f"illustration preflight: {'PASS' if res['ok'] else 'FAIL'} - {res['reason']}")

    def run_illustration(self, job: dict, t0: float) -> dict:
        out = os.path.join(tempfile.gettempdir(), f"frank_illus_{os.getpid()}_{int(t0)}.png")
        try:
            m = self._gen_image((job.get("payload") or {}).get("prompt") or job.get("task") or "", out,
                                self.a.illustrate_max_s * 2)
            with open(out, "rb") as f:
                data = base64.b64encode(f.read()).decode()
        finally:
            if os.path.exists(out):
                os.remove(out)
        return {"output": None, "image_b64": data, "model_reported": (self.illustrate or {}).get("backend"),
                "wall_s": time.time() - t0, "peak_ram_gb": m["peak_ram_gb"], "ollama": None,
                "simulated": self.a.illustrate_backend == "mock"}

    # -- OCR (PP-OCRv6 tiny on ONNX Runtime)
    def ocr_preflight(self, cfg: dict):
        if "ocr" not in self.caps:
            return
        if self.a.backend == "mock":
            self.ocr_info = {"ok": True, "simulated": True, "reason": "SIMULATED OCR backend (tests only)"}
            return
        t0 = time.time()
        try:
            from .ocr_ppocr import PPOCR  # needs onnxruntime, numpy, opencv-python-headless, shapely, pyyaml
            self.ocr = PPOCR(self.a.ocr_model_dir, cfg.get("det", "PP-OCRv6_tiny_det"), cfg.get("rec", "PP-OCRv6_tiny_rec"),
                             threads=self.a.ocr_threads)
            img = http_bytes(self.base + "/packets/_warmup/warmup_a.png")
            self.ocr.run(img)  # warm-up
            t1 = time.time()
            r = self.ocr.run(img)
            snap = self.ram.snapshot() or {}
            ok = len(r["lines"]) >= 3
            self.ocr_info = {"ok": ok, "models": r["models"], "load_s": self.ocr.load_s, "page_s": round(time.time() - t1, 3),
                             "lines_on_test_page": len(r["lines"]), "ram_used_gb": snap.get("used_gb"),
                             "reason": (f"{r['models']['det']} + {r['models']['rec']} read a test page in "
                                        f"{time.time() - t1:.2f}s ({len(r['lines'])} lines)") if ok
                             else f"test page gave only {len(r['lines'])} lines"}
        except Exception as e:
            self.ocr_info = {"ok": False, "reason": f"OCR not available: {type(e).__name__}: {e}"[:300],
                             "seconds": round(time.time() - t0, 2)}
        self.log(f"OCR preflight: {'PASS' if self.ocr_info['ok'] else 'FAIL'} - {self.ocr_info['reason']}")

    def run_ocr(self, job: dict, t0: float) -> dict:
        if self.a.backend == "mock":
            time.sleep(min(self.a.mock_seconds, 1.0))
            return {"output": {"lines": [], "text": "(SIMULATED OCR: no text)", "simulated": True},
                    "model_reported": "SIMULATED(OCR)", "wall_s": time.time() - t0, "ollama": None, "simulated": True}
        if not self.ocr:
            raise RuntimeError("this worker has no OCR model loaded")
        res = self.ocr.run(http_bytes(self.base + job["source_path"]))
        return {"output": res, "model_reported": f"{res['models']['det']} + {res['models']['rec']} (onnxruntime)",
                "wall_s": time.time() - t0, "ollama": None}

    def loop(self):
        resp = self.register()
        self.warm_models(resp["required_models"])
        self.illustration_preflight()
        self.ocr_preflight(resp.get("ocr") or {})
        if self.warm or self.illustrate or self.ocr_info:
            self.register()  # publish warm-up and preflight results to the board
        threading.Thread(target=self.heartbeat_loop, daemon=True).start()
        while True:
            try:
                code, resp = http_json(self.base + "/api/workers/pull", {"worker_id": self.worker_id, "wait_s": 15}, timeout=40)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    self.register(); continue
                self.log("pull failed:", e); time.sleep(3); continue
            except Exception as e:
                self.log("dispatcher unreachable:", e); time.sleep(3); continue
            job = (resp or {}).get("job")
            if not job:
                continue
            self.jobs_seen += 1
            self.current = {"job": job["id"], "short": job["short"], "unit": job.get("unit_id"), "started": time.time()}
            self.log(f"job {job['short']} ({job['kind']}, {job.get('unit_id')}) on {job['model']}")
            # ---- fault injection for the disconnect demo / tests
            if self.a.exit_during_job and self.jobs_seen == self.a.exit_during_job:
                self.log("FAULT INJECTION: exiting mid-job without reporting (simulated unplugged laptop)")
                time.sleep(2); os._exit(3)
            if self.a.partition_during_job and self.jobs_seen == self.a.partition_during_job:
                self.log("FAULT INJECTION: network partition - pausing heartbeats for 16s")
                self.hb_paused_until = time.time() + 16
            try:
                result = self.execute(job)
                if time.time() < self.hb_paused_until:
                    time.sleep(max(0, self.hb_paused_until - time.time()))
                body = {"worker_id": self.worker_id, "lease_id": job["lease_id"], **result}
            except Exception as e:
                body = {"worker_id": self.worker_id, "lease_id": job["lease_id"], "error": f"{type(e).__name__}: {e}"}
                self.log("job failed:", body["error"])
            try:
                http_json(f"{self.base}/api/jobs/{urllib.request.quote(job['id'], safe='')}/result", body, timeout=30)
                self.log(f"job {job['short']} reported ({body.get('wall_s', 0):.1f}s)")
            except urllib.error.HTTPError as e:
                self.log(f"result for {job['short']} rejected by dispatcher ({e.code}) - lease was lost; not recorded")
            except Exception as e:
                self.log("could not report result:", e)
            self.current = None


def _ollama_stats(r: dict) -> dict:
    return {k: r.get(k) for k in ("total_duration", "load_duration", "prompt_eval_count", "prompt_eval_duration",
                                  "eval_count", "eval_duration")}


def main():
    ap = argparse.ArgumentParser(description="Frankenstein worker")
    ap.add_argument("--dispatcher", default=os.environ.get("FRANK_DISPATCHER", "http://127.0.0.1:8700"))
    ap.add_argument("--ollama", default=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"))
    ap.add_argument("--name", default="w1", help="worker name, unique per machine")
    ap.add_argument("--label", default="", help="free-text label shown on the job board")
    ap.add_argument("--backend", choices=["ollama", "mock"], default="ollama",
                    help="mock = SIMULATED worker with no model (dispatcher tests only)")
    ap.add_argument("--mock-models", nargs="*", default=["qwen2.5:1.5b-instruct", "qwen3-vl:2b-instruct"])
    ap.add_argument("--mock-seconds", type=float, default=3.0)
    ap.add_argument("--pull-models", action="store_true", help="ollama pull missing required models")
    ap.add_argument("--caps", default="text,image",
                    help="capabilities this laptop offers: text, image (4 GB laptops: --caps text)")
    ap.add_argument("--no-warm", action="store_true", help="do not load the models at start-up")
    ap.add_argument("--ocr-model-dir", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "models", "ocr"),
                    help="folder with PP-OCRv6_tiny_det/ and PP-OCRv6_tiny_rec/ (inference.onnx + inference.yml); "
                         "used when --caps includes ocr")
    ap.add_argument("--ocr-threads", type=int, default=0, help="ONNX Runtime threads for OCR (0 = default)")
    ap.add_argument("--illustrate-backend", choices=["none", "cmd", "mock"], default="none",
                    help="optional illustration job: cmd = run --illustrate-cmd; mock = SIMULATED placeholder image")
    ap.add_argument("--illustrate-cmd", default="",
                    help='image command with {prompt} and {out}, e.g. "sd -m model.gguf -p {prompt} -o {out} -W 256 -H 256"')
    ap.add_argument("--illustrate-min-free-gb", type=float, default=2.5,
                    help="free RAM required (with the extraction model loaded) before image generation is offered")
    ap.add_argument("--illustrate-headroom-gb", type=float, default=0.5,
                    help="RAM that must stay free at the preflight's peak")
    ap.add_argument("--illustrate-max-s", type=float, default=180, help="time limit for the preflight test image")
    ap.add_argument("--mock-illustrate-seconds", type=float, default=4.0)
    ap.add_argument("--exit-during-job", type=int, default=0, help="fault injection: die during the Nth job")
    ap.add_argument("--partition-during-job", type=int, default=0, help="fault injection: stop heartbeats during the Nth job")
    args = ap.parse_args()
    try:
        Worker(args).loop()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
