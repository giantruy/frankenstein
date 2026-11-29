"""Local dispatcher: job queue, worker registry, leases/heartbeats, run pipeline, HTTP API + job board.

Run:  py -m frankenstein.dispatcher            (binds 0.0.0.0:8700 by default)
Pure standard library. One process; the cloud coordinator is called from here.
"""
from __future__ import annotations

import argparse
import base64
import collections
import json
import mimetypes
import os
import re
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .common import (ROOT, load_config, norm_value, now, ocr_locate, resolve_schema, value_supported, verify_quote)
from .checks import WORKER_CHECKS, failed as failed_checks, finding_checks, find_escalations, missing_required,     recheck_candidates, unit_checks
from .coordinator import Coordinator, CoordinatorError, derive_rules
from .ingest import build_inventory
from .providers import make_provider

RUNS_DIR = os.path.join(ROOT, "runs")
UI_DIR = os.path.join(ROOT, "ui")
PACKETS_DIR = os.path.join(ROOT, "packets")
TERMINAL = ("done", "failed")
CHATS_DIR = os.path.join(RUNS_DIR, "_chats")
CHAT_TURNS = 6           # earlier turns Gemma sees (newest first are kept)
CHAT_ANSWER_CHARS = 1500  # per earlier answer, so the history fits Gemma's context
CHAT_MAX_FILES = 12       # files carried over from earlier turns of the chat
KEEP_FINISHED_S = 1800    # finished runs leave memory after this (dispatcher.keep_finished_runs_s); they stay on disk
STATE_RUNS = 200          # newest runs listed by /api/state (the run picker); older ones open by id


def atomic_write_json(path: str, obj, indent: int | None = 1):
    """Write JSON so a crash or power cut never leaves a half-written file: temp file in the same folder, then
    an atomic rename over the old one."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, indent=indent, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
# Parallel overflow: when no device of a job's own capability is free, an idle device whose chat model can do the same
# kind of work takes it (in this order), so independent jobs run side by side instead of queueing on one device.
# Override with dispatcher.overflow in the config ({} turns it off). OCR, images and embeddings never overflow.
DEFAULT_OVERFLOW = {"text": ["summarize", "code", "check"], "summarize": ["text", "code"]}
OVERFLOW_KINDS = ("extract", "recheck", "task", "summarize")


class Hub:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.workers: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        self.batches: dict[str, list[str]] = {}
        self.events = collections.deque(maxlen=800)
        self.seq = 0
        self.provider = make_provider(cfg)
        ov = cfg.get("dispatcher", {}).get("overflow")
        self.overflow: dict[str, list[str]] = DEFAULT_OVERFLOW if ov is None else ov
        # finished runs (earlier sessions + ones moved out of memory): only a small index lives in memory; the full
        # view is read from runs/<id>/run.json when someone opens it (a few recent ones cached)
        self.archived: dict[str, dict] = {}  # id -> {id, status, question, submitted}
        self._archive_cache: collections.OrderedDict = collections.OrderedDict()
        if os.path.isdir(RUNS_DIR):
            for rid in os.listdir(RUNS_DIR):
                p = os.path.join(RUNS_DIR, rid, "run.json")
                if os.path.exists(p):
                    try:
                        with open(p, encoding="utf-8") as f:
                            self._index_archived(json.load(f))
                    except (OSError, ValueError, KeyError):
                        pass
        self.chats: dict[str, dict] = {}  # conversations: {id, title, created, updated, runs: [run ids]}
        if os.path.isdir(CHATS_DIR):
            for fn in os.listdir(CHATS_DIR):
                try:
                    with open(os.path.join(CHATS_DIR, fn), encoding="utf-8") as f:
                        c = json.load(f)
                    self.chats[c["id"]] = c
                except (OSError, ValueError, KeyError):
                    pass
        threading.Thread(target=self._reaper, daemon=True).start()

    # ------------------------------------------------------------ events
    def event(self, kind: str, msg: str, **kw):
        with self.lock:
            self.seq += 1
            ev = {"seq": self.seq, "t": now(), "type": kind, "msg": msg, **kw}
            self.events.append(ev)
            run = self.runs.get(kw.get("run_id") or "")
            if run is not None:
                run["events"].append(ev)
        print(f"[{time.strftime('%H:%M:%S')}] {kind:<14} {msg}", flush=True)

    # ------------------------------------------------------------ workers
    def register(self, info: dict) -> dict:
        wid = info["worker_id"]
        with self.cond:
            old = self.workers.get(wid)
            if old:  # a restarted process cannot still hold leases: return them to the queue
                self._requeue_worker_jobs(wid, "worker re-registered (process restarted)")
            models = {m["name"]: m for m in info.get("models", [])}
            req = self.cfg["models"]
            wanted = info.get("capabilities_wanted") or list(req)
            caps = sorted(c for c, m in req.items() if m in models and c in wanted)
            if info.get("device_caps") is not None:  # a LAN device: capabilities = its healthy services
                caps = list(info["device_caps"])
            if (info.get("ocr") or {}).get("ok"):
                caps.append("ocr")  # PP-OCRv6 loaded and read a test page at start-up
            if (info.get("illustrate") or {}).get("ok"):
                caps.append("illustrate")  # only after the worker passed its own memory + timing preflight
            w = {**info, "models": list(models.values()), "capabilities": caps, "status": "idle",
                 "enabled": old["enabled"] if old else True, "last_seen": now(), "registered_at": now(),
                 "current_job": None, "jobs_done": old["jobs_done"] if old else 0}
            self.workers[wid] = w
            self.cond.notify_all()
        self.event("worker", f"{wid} registered on {info.get('hostname')} caps={caps} backend={info.get('backend')}",
                   worker=wid)
        return {"ok": True, "required_models": self.cfg["models"], "generation": self.cfg["generation"],
                "generation_by_capability": self.cfg.get("generation_by_capability") or {}, "ocr": self.cfg.get("ocr") or {},
                "capabilities": caps, "heartbeat_s": 2}

    def heartbeat(self, wid: str, body: dict) -> bool:
        with self.cond:
            w = self.workers.get(wid)
            if not w:
                return False
            if w["status"] == "offline":
                w["status"] = "busy" if w.get("current_job") else "idle"
                self.event("worker", f"{wid} is back online", worker=wid)
            w["last_seen"] = now()
            w["progress"] = body.get("progress")
            if body.get("health"):
                w["health"] = body["health"]  # per-service /health of a LAN device (ok, latency)
            if body.get("ram"):
                w["ram"] = body["ram"]
            return True

    def set_enabled(self, wid: str, enabled: bool):
        with self.cond:
            if wid in self.workers:
                self.workers[wid]["enabled"] = bool(enabled)
                self.cond.notify_all()
        self.event("worker", f"{wid} {'enabled' if enabled else 'paused'} for scheduling", worker=wid)

    def _reaper(self):
        self._last_gc = now()
        while True:
            time.sleep(1)
            timeout = self.cfg["dispatcher"]["heartbeat_timeout_s"]
            job_timeout = self.cfg["dispatcher"]["job_timeout_s"]
            with self.cond:
                for wid, w in self.workers.items():
                    if w["status"] != "offline" and now() - w["last_seen"] > timeout:
                        w["status"] = "offline"
                        runs = {j["run_id"] for j in self.jobs.values()
                                if j["state"] == "leased" and j["lease"]["worker"] == wid} or {None}
                        for rid in runs:
                            self.event("disconnect", f"{wid} missed heartbeats for {timeout}s -> offline",
                                       worker=wid, run_id=rid)
                        self._requeue_worker_jobs(wid, "worker disconnected")
                for j in self.jobs.values():
                    limit = j.get("timeout_s") or job_timeout
                    if j["state"] == "leased" and now() - j["lease"]["started"] > limit:
                        self._requeue(j, f"lease timed out after {limit}s")
                if now() - self._last_gc > 60:
                    self._last_gc = now()
                    self._gc_finished()

    def _gc_finished(self):
        """Memory stays flat on a long-running dispatcher: a run finished more than keep_finished_runs_s ago moves
        to the read-only archive (the same view as its saved run.json) and its jobs leave the queue. Batches the
        benchmark polls go the same way once all their jobs are finished. Call with self.lock held."""
        keep = float(self.cfg["dispatcher"].get("keep_finished_runs_s", KEEP_FINISHED_S))
        cutoff = now() - keep
        for rid, run in list(self.runs.items()):
            if run["status"] not in ("done", "error") or run.get("finished_at", now()) > cutoff:
                continue
            ids = run["jobs"] + [r["job_id"] for r in run["rechecks"]] + ([run["illustration_job"]] if run.get("illustration_job") else [])
            if any(i in self.jobs and self.jobs[i]["state"] not in TERMINAL for i in ids):
                continue  # e.g. an optional illustration still drawing
            self._index_archived(json.loads(json.dumps(self.run_view(run), default=str)))  # run.json is on disk already
            for i in ids:
                self.jobs.pop(i, None)
            del self.runs[rid]
        for bid, ids in list(self.batches.items()):
            js = [self.jobs[i] for i in ids if i in self.jobs]
            if all(j["state"] in TERMINAL for j in js) and all(j["created"] < cutoff for j in js):
                for i in ids:
                    self.jobs.pop(i, None)
                del self.batches[bid]

    def device_down(self, wid: str, why: str, refund: bool = False):
        """A LAN device stopped answering: mark it offline now and give its leased job back to the queue.
        refund=True: the failed call does not count as one of the job's attempts (it was the device, not the job)."""
        with self.cond:
            w = self.workers.get(wid)
            if not w:
                return
            was = w["status"]
            w["status"] = "offline"
            for j in self.jobs.values():
                if j["state"] == "leased" and j["lease"]["worker"] == wid:
                    if refund:
                        j["attempts"] = max(0, j["attempts"] - 1)
                    self.event("disconnect", f"{wid} unreachable -> offline; {j['short']} back in the queue ({why[:100]})",
                               worker=wid, run_id=j["run_id"], job_id=j["id"])
            self._requeue_worker_jobs(wid, f"device down: {why[:120]}")
            self.cond.notify_all()
        if was != "offline":
            self.event("disconnect", f"{wid} marked offline: {why[:140]}", worker=wid)

    def _requeue_worker_jobs(self, wid: str, why: str):
        for j in self.jobs.values():
            if j["state"] == "leased" and j["lease"]["worker"] == wid:
                self._requeue(j, why)
        w = self.workers.get(wid)
        if w:
            w["current_job"] = None

    def _requeue(self, j: dict, why: str):
        h = j["history"][-1]
        h.update(end=now(), outcome=f"lost: {why}")
        j["lease"] = None
        if j["attempts"] >= self.cfg["dispatcher"]["max_attempts"]:
            j["state"] = "failed"; j["error"] = why
            self.event("job", f"{j['short']} failed after {j['attempts']} attempts ({why})", run_id=j["run_id"], job_id=j["id"])
            self._fail_dependents(j)
        else:
            j["state"] = "ready"; j["ready_at"] = now()
            self.event("retry", f"{j['short']} re-queued for retry (attempt {j['attempts'] + 1}): {why}",
                       run_id=j["run_id"], job_id=j["id"])
        self.cond.notify_all()

    def _fail_dependents(self, j: dict):
        """A job whose prerequisite failed (e.g. the OCR of its scanned page) can never run: fail it visibly."""
        for o in self.jobs.values():
            if o["state"] == "blocked" and j["id"] in o["depends_on"]:
                o["state"] = "failed"; o["error"] = f"prerequisite {j['short']} failed: {j.get('error')}"
                self.event("job", f"{o['short']} failed: {o['error']}", run_id=o["run_id"], job_id=o["id"])
                self._fail_dependents(o)

    # ------------------------------------------------------------ jobs
    def add_job(self, **j) -> dict:
        jid = j.setdefault("id", uuid.uuid4().hex[:10])
        j.setdefault("short", jid)
        j.setdefault("priority", 5)
        j.setdefault("depends_on", [])
        j.update(created=now(), ready_at=now(), attempts=0, lease=None, history=[], result=None, error=None)
        j["model"] = j.get("model") or (self.cfg.get("models") or {}).get(j["capability"], "all required models")
        j.setdefault("timeout_s", self._deadline(j["kind"]))  # lease deadline: past it the job is re-queued
        with self.cond:
            # a prerequisite may already be finished (OCR now starts before planning): only wait for open ones
            states = [self.jobs[d]["state"] for d in j["depends_on"] if d in self.jobs]
            failed = [d for d in j["depends_on"] if d in self.jobs and self.jobs[d]["state"] == "failed"]
            if failed:
                d = self.jobs[failed[0]]
                j["state"] = "failed"; j["error"] = f"prerequisite {d['short']} failed: {d.get('error')}"
            else:
                j["state"] = "blocked" if any(s != "done" for s in states) else "ready"
            self.jobs[jid] = j
            if failed:
                self.event("job", f"{j['short']} failed: {j['error']}", run_id=j.get("run_id"), job_id=jid)
            self.cond.notify_all()
        return j

    def serving_cap(self, caps, j: dict):
        """The capability (service) of a device with these caps that runs job j: its own, else an overflow
        capability (see DEFAULT_OVERFLOW), else None."""
        cap = j["capability"]
        if cap == "any" or cap in caps:
            return cap
        if j["kind"] in OVERFLOW_KINDS and not (j["kind"] == "task" and cap == "illustrate"):
            return next((c for c in self.overflow.get(cap, []) if c in caps), None)
        return None

    def _eligible(self, w: dict, j: dict, overflow: bool = False) -> bool:
        if j.get("target_worker") and j["target_worker"] != w["worker_id"]:
            return False
        if j["capability"] == "any" or j["capability"] in w["capabilities"]:
            return True
        # overflow only on device executors (they pick the serving model per job); laptop workers run job["capability"]
        return (overflow and str(w.get("backend", "")).startswith("device")
                and self.serving_cap(w["capabilities"], j) is not None and not self._native_free(j))

    def _native_free(self, j: dict) -> bool:
        """Is a device with the job's own capability online, enabled and idle? Then it gets the job, not an overflow."""
        return any(j["capability"] in o["capabilities"] and o["enabled"] and o["status"] != "offline"
                   and not o.get("current_job") and not self._machine_busy(o) for o in self.workers.values())

    def _machine_busy(self, w: dict) -> bool:
        """One active inference job per physical laptop: a second worker process on the same machine waits."""
        cap = int(self.cfg["dispatcher"].get("max_active_jobs_per_machine", 1) or 0)
        if cap <= 0:
            return False
        active = sum(1 for o in self.workers.values() if o.get("machine_id") == w.get("machine_id")
                     and o.get("current_job") and o["status"] != "offline")
        return active >= cap

    def _pick(self, w: dict):
        if not w["enabled"] or w["status"] == "offline" or self._machine_busy(w):
            return None
        ready = sorted((j for j in self.jobs.values() if j["state"] == "ready"),
                       key=lambda j: (j["priority"], j["ready_at"]))
        for overflow in (False, True):  # the device's own work first; then help with another capability's queue
            for j in ready:
                if not self._eligible(w, j, overflow):
                    continue
                avoid = j.get("avoid_worker")
                if avoid == w["worker_id"] and now() - j["ready_at"] < self.cfg["dispatcher"]["recheck_prefers_other_worker_s"]:
                    others = [o for o in self.workers.values() if o["worker_id"] != avoid and o["enabled"]
                              and o["status"] != "offline" and self._eligible(o, j, True)]
                    if others:
                        continue  # give another laptop the chance to cross-check
                return j
        return None

    def pull(self, wid: str, wait_s: float = 15.0):
        deadline = now() + wait_s
        with self.cond:
            while True:
                w = self.workers.get(wid)
                if not w:
                    return "unknown"
                w["last_seen"] = now()
                if w["status"] == "offline":
                    w["status"] = "idle"
                j = self._pick(w) if not w.get("current_job") else None
                if j:
                    j["attempts"] += 1
                    lease = {"id": uuid.uuid4().hex[:12], "worker": wid, "started": now()}
                    j["state"] = "leased"; j["lease"] = lease
                    scap = self.serving_cap(w["capabilities"], j) or j["capability"]
                    model = ((w.get("services") or {}).get(scap) or {}).get("model") or j["model"]
                    j["history"].append({"lease": lease["id"], "attempt": j["attempts"], "worker": wid,
                                         "hostname": w.get("hostname"),
                                         "machine_id": w.get("machine_id"), "simulated": bool(w.get("simulated")),
                                         "start": now(), "end": None,
                                         "outcome": "running", "model": model,
                                         **({"overflow_from": j["capability"], "served_as": scap}
                                            if scap != j["capability"] else {})})
                    w["status"] = "busy"; w["current_job"] = j["id"]
                    run = self.runs.get(j["run_id"])
                    if run and j["kind"] in ("extract", "recheck", "ocr") and not run["timing"].get("first_lease"):
                        run["timing"]["first_lease"] = now()
                    how = (f"{model}, parallel overflow: {j['capability']} queue busy" if scap != j["capability"]
                           else j["model"])
                    self.event("lease", f"{j['short']} -> {wid} ({how}) attempt {j['attempts']}",
                               run_id=j["run_id"], job_id=j["id"], worker=wid)
                    return self._job_payload(j, lease)
                remaining = deadline - now()
                if remaining <= 0:
                    return None
                self.cond.wait(min(remaining, 2.0))

    def _job_payload(self, j: dict, lease: dict) -> dict:
        if j["kind"] == "task":
            from . import general as G
            run = self.runs.get(j["run_id"]) or {}
            t = (j.get("payload") or {}).get("task") or {}
            units = run.get("units", {})
            src = [(u, units[u].get("text") or "") for u in (t.get("unit_ids") or t.get("auto_units") or []) if u in units]
            deps = [(d, (run.get("general") or {}).get("results", {}).get(d) or {}) for d in t.get("depends_on") or []]
            j = {**j, "messages": G.task_prompt(t, src, deps), "sources": [u for u, _ in src]}
        if j["kind"] == "summarize" and j.get("unit_kind") == "image":
            u = (self.runs.get(j["run_id"]) or {}).get("units", {}).get(j["unit_id"]) or {}
            j = {**j, "unit_text": u.get("text") or ""}
        p = {k: j.get(k) for k in ("id", "short", "kind", "run_id", "unit_id", "task", "capability", "model",
                                   "schema", "prompt", "recheck", "unit_kind", "unit_text", "source_path", "messages",
                                   "sources")}
        p["lease_id"] = lease["id"]
        p["deadline_s"] = j.get("timeout_s")
        if j["kind"] in ("extract", "recheck") and j.get("unit_kind") == "image":  # read the OCR text of the scan
            u = (self.runs.get(j["run_id"]) or {}).get("units", {}).get(j["unit_id"]) or {}
            p["unit_text"], p["unit_kind"] = u.get("text") or "", "ocr_text"
        p["generation"] = {**self.cfg["generation"],
                           **(self.cfg.get("generation_by_capability") or {}).get(j.get("capability"), {}),
                           **(j.get("gen_overrides") or {})}
        p["models"] = self.cfg["models"]
        p["payload"] = j.get("payload")
        return p

    def complete(self, wid: str, jid: str, body: dict) -> tuple[int, dict]:
        with self.cond:
            j = self.jobs.get(jid)
            w = self.workers.get(wid)
            if w and w.get("current_job") == jid:
                w["current_job"] = None
                w["status"] = "idle" if w["status"] != "offline" else "offline"
            if not j:
                return 404, {"error": "unknown job"}
            lid = body.get("lease_id")
            h = next((x for x in j["history"] if x.get("lease") == lid), None)
            if h is None:
                return 409, {"error": "unknown lease"}
            if j["state"] in TERMINAL:
                # a second result for a job that is already committed: never record findings twice
                h["late_result_discarded_at"] = now()
                if h["outcome"] == "running":
                    h.update(end=now(), outcome="duplicate discarded")
                self.event("stale", f"discarded duplicate result for {j['short']} from {wid} (already {j['state']})",
                           run_id=j["run_id"], job_id=jid, worker=wid)
                return 409, {"error": "already committed", "job_state": j["state"]}
            current = j.get("lease")
            if body.get("error") and (not current or current["id"] != lid):
                h.update(end=h["end"] or now(), outcome=f"error after lease lost: {body['error'][:120]}")
                return 200, {"ok": True}
            if current and current["id"] != lid:
                # an earlier attempt (whose lease was lost) finished first: accept it, cancel the newer lease
                cur_h = j["history"][-1]
                cur_h.update(end=now(), outcome="cancelled: earlier attempt finished first")
                ow = self.workers.get(current["worker"])
                if ow and ow.get("current_job") == jid:
                    ow["current_job"] = None
                    ow["status"] = "idle" if ow["status"] != "offline" else "offline"
            if h["outcome"] != "running":
                self.event("late", f"accepted late result for {j['short']} from {wid} (lease had been lost; "
                           "nobody else had finished it)", run_id=j["run_id"], job_id=jid, worker=wid)
                h["late_accepted"] = True
            if body.get("error"):
                h.update(end=now(), outcome=f"error: {body['error'][:200]}")
                j["lease"] = None
                if j["attempts"] >= self.cfg["dispatcher"]["max_attempts"]:
                    j["state"] = "failed"; j["error"] = body["error"][:300]
                    self._fail_dependents(j)
                else:
                    j["state"] = "ready"; j["ready_at"] = now()
                self.event("job", f"{j['short']} error on {wid}: {body['error'][:120]}", run_id=j["run_id"], job_id=jid)
                self.cond.notify_all()
                return 200, {"ok": True}
            if j["kind"] == "illustrate":
                body = self._save_illustration(j, body)
            h.update(end=now(), outcome="done", model_reported=body.get("model_reported"),
                     ollama=body.get("ollama"), wall_s=body.get("wall_s"))
            j["state"] = "done"; j["lease"] = None; j["result"] = body
            if w:
                w["jobs_done"] += 1
            run = self.runs.get(j["run_id"])
            if run is not None and j["kind"] in ("extract", "recheck"):
                self._commit_findings(run, j, body, h)
            if run is not None and j["kind"] == "task":
                self._store_task_result(run, j, body, wid)
            if run is not None and j["kind"] == "summarize":
                out = body.get("output") or {}
                run["units"][j["unit_id"]]["summary"] = {"text": out.get("summary"), "quote": out.get("quote"),
                                                         "job": j["short"], "worker": wid,
                                                         "model": body.get("model_reported")}
            if run is not None and j["kind"] == "ocr":
                u = run["units"][j["unit_id"]]
                u["ocr"] = body.get("output") or {}
                u["text"] = u["ocr"].get("text") or ""
                self.event("ocr", f"{j['short']} OCR of {j['unit_id']}: {len(u['ocr'].get('lines') or [])} lines in "
                           f"{body.get('wall_s', 0):.2f}s", run_id=j["run_id"], job_id=jid, worker=wid)
            for other in self.jobs.values():
                if other["state"] == "blocked" and all(self.jobs[d]["state"] == "done" for d in other["depends_on"]
                                                       if d in self.jobs):
                    other["state"] = "ready"; other["ready_at"] = now()
            self.event("done", f"{j['short']} done by {wid} in {body.get('wall_s', 0):.1f}s "
                       f"(model {body.get('model_reported')})", run_id=j["run_id"], job_id=jid, worker=wid)
            self.cond.notify_all()
            return 200, {"ok": True}

    def _save_illustration(self, j: dict, body: dict) -> dict:
        body = dict(body)
        data = body.pop("image_b64", None)
        if data and j["run_id"] in self.runs:
            path = os.path.join(RUNS_DIR, j["run_id"], "illustration.png")
            with open(path, "wb") as f:
                f.write(base64.b64decode(data))
            body["image_url"] = f"/runs/{j['run_id']}/illustration.png"
            self.event("illustration", f"illustration for {j['run_id']} done on {body.get('worker_id')} in "
                       f"{body.get('wall_s', 0):.0f}s", run_id=j["run_id"], job_id=j["id"])
            run = self.runs[j["run_id"]]
            if run["status"] == "done":
                self._save(run)
        return body

    def _commit_findings(self, run: dict, j: dict, body: dict, h: dict):
        if j["id"] in run["committed_jobs"]:
            return  # idempotent: a job's findings are recorded exactly once
        run["committed_jobs"].append(j["id"])
        unit = run["units"][j["unit_id"]]
        out = body.get("output") or {}
        for f in j["schema"]["fields"]:
            entry = out.get(f["name"]) if isinstance(out.get(f["name"]), dict) else {}
            value, quote, bbox = entry.get("value"), entry.get("quote"), entry.get("bbox")
            vnorm = norm_value(value, f["type"])
            if unit["kind"] == "text" or unit.get("ocr"):
                ev = verify_quote(quote, unit["text"]) if vnorm is not None else {"status": "n/a (null value)"}
                vin = value_supported(vnorm, f["type"], quote)
                if unit.get("ocr"):  # scanned page: the quote is checked against the OCR text; box from the OCR line
                    ev["against"] = "ocr"
                    bbox = ocr_locate(unit["ocr"], value, quote) if vnorm is not None else None
            else:
                ev = {"status": "image" if quote else ("n/a (null value)" if vnorm is None else "missing")}
                vin = None
            fid = f"{j['short']}.{f['name']}"
            run["findings"][fid] = {
                "id": fid, "job_id": j["id"], "job_short": j["short"], "kind": j["kind"], "unit_id": j["unit_id"],
                "doc": unit["doc"], "field": f["name"], "type": f["type"], "value": None if vnorm is None else value,
                "value_norm": vnorm, "quote": quote, "bbox": bbox if (vnorm is not None and isinstance(bbox, list)
                                                                    and len(bbox) == 4) else None,
                "evidence": ev, "value_in_quote": vin, "worker": h["worker"], "hostname": h.get("hostname"),
                "model": body.get("model_reported") or j["model"], "attempt": j["attempts"],
                "status": "rechecked" if j["kind"] == "recheck" else "accepted",
                "recheck_of": (j.get("recheck") or {}).get("of", {}).get(f["name"])}
            run["findings"][fid]["checks"] = finding_checks(run["findings"][fid])
        mine = {f["name"]: run["findings"][f"{j['short']}.{f['name']}"] for f in j["schema"]["fields"]}
        for fname, cs in unit_checks(mine, unit.get("text")).items():
            mine[fname]["checks"] = mine[fname].get("checks", []) + cs
            if any(c["ok"] is False for c in cs):
                mine[fname]["status"] = "check_failed" if mine[fname]["status"] == "accepted" else mine[fname]["status"]

    # ------------------------------------------------------------ runs
    def create_run(self, question: str, files: list[tuple[str, bytes]], options: dict) -> dict:
        rid = time.strftime("%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        src = os.path.join(RUNS_DIR, rid, "sources")
        os.makedirs(src, exist_ok=True)
        for name, data in files:
            with open(os.path.join(src, name), "wb") as f:
                f.write(data)
        units = {u["unit_id"]: u for u in build_inventory(src)}
        run = {"id": rid, "question": question, "status": "submitted", "options": options, "units": units,
               "timing": {"submitted": now()}, "plan": None, "plan_errors": [], "jobs": [], "findings": {},
               "committed_jobs": [], "review": None, "rechecks": [], "final": None, "final_errors": [],
               "escalations": [], "recheck_candidates": [], "missing": [], "cleared_escalations": [],
               "illustration": {"status": "not requested"}, "illustration_job": None,
               "coordinator_calls": [], "events": [], "error": None,
               "coordinator": self.provider.label()}
        with self.lock:
            self.runs[rid] = run
        self.event("run", f"run {rid} submitted: {len(files)} files -> {len(units)} units", run_id=rid)
        threading.Thread(target=self._pipeline, args=(run,), daemon=True).start()
        return run

    def _coord_log(self, run):
        def log(purpose, rec):
            r = _Rec(purpose=purpose, started=now(), **rec)
            with self.lock:
                run["coordinator_calls"].append(r)
            self.event("coordinator", f"{purpose}: calling {self.provider.label()}", run_id=run["id"])
            return r
        return log

    def _wait_jobs(self, ids: list[str], timeout_s: float | None = None) -> bool:
        """Wait until every job is done or failed; optional jobs get a timeout so they never block the batch."""
        end = time.time() + timeout_s if timeout_s else None
        with self.cond:
            while not all(self.jobs[i]["state"] in TERMINAL for i in ids):
                if end and time.time() > end:
                    return False
                self.cond.wait(1.0)
        return True

    def _pipeline(self, run: dict):
        rid = run["id"]
        T = run["timing"]
        coord = Coordinator(self.provider, self.cfg, self._coord_log(run))
        try:
            inventory = list(run["units"].values())
            # OCR first: every scanned file goes straight to the OCR device now, while Gemma plans (never via a text model)
            for u in inventory:
                if u["kind"] == "image" and run["options"].get("mode") != "plan_only":
                    self._ocr_job(run, u)
            if run.get("ocr_jobs") and not self._has_cap("ocr"):
                self.event("ocr", "no OCR worker online: scanned pages wait until one connects", run_id=rid)
            if run["options"].get("mode") == "general":
                return self._pipeline_general(run, coord)
            # 1. plan ----------------------------------------------------------
            run["status"] = "planning"; T["plan_start"] = now()
            if run["options"].get("plan_file"):
                plan = json.load(open(os.path.join(ROOT, run["options"]["plan_file"]), encoding="utf-8"))
                self.event("coordinator", f"using frozen plan {run['options']['plan_file']} (benchmark mode)", run_id=rid)
            else:
                plan, errs = coord.plan(run["question"], inventory)
                run["plan_errors"] = errs
                if errs:  # still invalid after the repair round: keep only jobs that are safe to run
                    keep = []
                    for pj in plan.get("jobs", []):
                        u = run["units"].get(pj.get("unit_id"))
                        if not u:
                            continue
                        pj["capabilities"] = ["image" if u["kind"] == "image" else "text"]
                        pj["depends_on"] = []
                        if resolve_schema(pj.get("output_schema") or {})["fields"]:
                            keep.append(pj)
                    plan["jobs"] = keep
                    self.event("plan", f"plan had {len(errs)} validation errors after repair; kept {len(keep)} safe jobs",
                               run_id=rid)
            T["plan_end"] = now()
            run["plan"] = plan
            self.event("plan", f"plan ready: {len(plan['jobs'])} extraction jobs", run_id=rid)
            if run["options"].get("mode") == "plan_only":
                run["status"] = "done"; T["done"] = now()
                return
            # 2. extraction ----------------------------------------------------
            run["status"] = "extracting"
            id_map = {}
            for pj in plan["jobs"]:
                u = run["units"][pj["unit_id"]]
                jid = f"{rid}:{pj['id']}"
                id_map[pj["id"]] = jid
                deps = [f"{rid}:{d}" for d in pj.get("depends_on", [])]
                cap = pj["capabilities"][0]
                if u["kind"] == "image":  # scanned page: OCR job on the OCR laptop first, then the text model
                    deps.append(self._ocr_job(run, u))
                    cap = "text"
                self.add_job(id=jid, short=pj["id"], kind="extract", run_id=rid, unit_id=u["unit_id"], task=pj["task"],
                             capability=cap, schema=resolve_schema(pj["output_schema"]),
                             depends_on=deps, unit_kind=u["kind"],
                             unit_text=u.get("text"), source_path=f"/runs/{rid}/src/{urllib.parse.quote(u['doc'])}")
                run["jobs"].append(jid)
            # summaries are context for the coordinator, not part of a scored batch: never in benchmark (extract_only) runs
            sum_ids = (self._add_summaries(run) if self._has_cap("summarize")
                       and run["options"].get("mode") != "extract_only" else [])
            self._wait_jobs([id_map[p["id"]] for p in plan["jobs"]])
            T["extract_end"] = now()  # the extraction clock stops here; optional summaries are waited for separately
            if sum_ids and not self._wait_jobs(sum_ids, timeout_s=self._deadline("summarize")):
                self.event("summaries", "some summaries are still pending: the run continues without them", run_id=rid)
            self._maybe_illustrate(run, plan)  # optional: runs on a free laptop while the cloud works; never awaited
            # 3. code checks + escalation policy (deterministic, no cloud) --------
            planned = {self.jobs[j]["unit_id"]: [f["name"] for f in self.jobs[j]["schema"]["fields"]] for j in run["jobs"]
                       if self.jobs[j]["kind"] == "extract"}
            self._escalate(run, planned)
            if self._has_cap("embed") and run["options"].get("mode") != "extract_only":
                self._retrieve(run)
            if run["options"].get("mode") == "extract_only":
                run["status"] = "done"; T["done"] = now(); self._save(run)
                self.event("run", f"run {rid} extraction finished (extract_only)", run_id=rid)
                return
            # 4. cloud review of escalations only ----------------------------------
            run["status"] = "reviewing"; T["review_start"] = now()
            max_r = int(run["options"].get("max_rechecks", self.cfg["coordinator"]["max_rechecks"]))
            failures = [{"job": self.jobs[j]["short"], "unit": self.jobs[j]["unit_id"], "error": self.jobs[j]["error"]}
                        for j in run["jobs"] if self.jobs[j]["state"] == "failed"]
            findings = list(run["findings"].values())
            if run["escalations"] or run["recheck_candidates"] or failures:
                try:
                    review = coord.review(run["question"], run["escalations"], run["recheck_candidates"], findings,
                                          run["units"], failures, max_r, planned)
                except CoordinatorError as e:  # the run continues: every escalation stays open for the organizer
                    from .coordinator import rules_review
                    review = rules_review(run["escalations"], [], 0)
                    review["notes"] = f"COORDINATOR REVIEW FAILED ({str(e)[:160]}): rule-based fallback, no rechecks"
                    run["coordinator_fallback"] = run.get("coordinator_fallback", []) + ["review"]
                    self.event("coordinator", f"review failed ({str(e)[:120]}); continuing with a rule-based fallback: "
                               "all escalations stay open for the organizer", run_id=rid)
            else:
                review = {"decisions": [], "doubtful": [], "rechecks": [], "notes": "nothing escalated: no cloud review needed"}
                self.event("review", "no escalations or recheck candidates: cloud review skipped", run_id=rid)
            run["review"] = review
            dmap = {d["escalation_id"]: d for d in review.get("decisions", [])}
            for e in run["escalations"]:
                e["decision"] = dmap.get(e["id"])
                d = e["decision"] or {}
                self.event("decision", f"{e['id']} {e['topic']}: {d.get('outcome', 'no decision')} - "
                           f"{(d.get('explanation') or '')[:140]}", run_id=rid)
            for d in review.get("doubtful", []):
                if d["finding_id"] in run["findings"]:
                    run["findings"][d["finding_id"]]["status"] = "doubtful"
                    run["findings"][d["finding_id"]]["review_note"] = d["reason"]
            T["review_end"] = now()
            # 5. bounded rechecks ------------------------------------------------
            rounds = int(self.cfg["coordinator"]["max_recheck_rounds"])
            rc_ids = []
            if rounds > 0 and review.get("rechecks"):
                run["status"] = "rechecking"; T["recheck_start"] = now()
                for n, rc in enumerate(review["rechecks"][:max_r], start=1):
                    u = run["units"][rc["unit_id"]]
                    orig = [f for f in run["findings"].values() if f["unit_id"] == u["unit_id"] and f["kind"] == "extract"]
                    fields = [f for f in orig if f["field"] in rc["fields"]]
                    prev_job = next((self.jobs[x] for x in run["jobs"] if self.jobs[x]["unit_id"] == u["unit_id"]
                                     and self.jobs[x]["kind"] == "extract"), None)
                    schema = {"name": prev_job["schema"]["name"] if prev_job else "custom",
                              "fields": [sf for sf in (prev_job["schema"]["fields"] if prev_job else [])
                                         if sf["name"] in rc["fields"]]}
                    short = f"r{n}"
                    jid = f"{rid}:{short}"
                    self.add_job(id=jid, short=short, kind="recheck", run_id=rid, unit_id=u["unit_id"],
                                 task=rc["instruction"], capability="check" if self._has_cap("check") else "text",
                                 depends_on=[self._ocr_job(run, u, again=True)] if u["kind"] == "image" and not u.get("text") else [],
                                 schema=schema, priority=1, unit_kind=u["kind"], unit_text=u.get("text"),
                                 source_path=f"/runs/{rid}/src/{urllib.parse.quote(u['doc'])}",
                                 avoid_worker=fields[0]["worker"] if fields else (
                                     prev_job["history"][-1]["worker"] if prev_job and prev_job["history"] else None),
                                 recheck={"reason": rc["reason"], "of": {f["field"]: f["id"] for f in fields},
                                          "previous": {f["field"]: {"value": f["value"], "quote": f["quote"]} for f in fields}})
                    rc_ids.append(jid)
                    run["rechecks"].append({"job_id": jid, "short": short, **rc})
                    self.event("recheck", f"coordinator requested recheck {short} on {u['unit_id']} "
                               f"fields={rc['fields']}: {rc['reason']}", run_id=rid, job_id=jid)
                self._wait_jobs(rc_ids)
                T["recheck_end"] = now()
            recheck_notes = self._apply_rechecks(run)
            if rc_ids:  # re-run the code checks on the rechecked values; reviewed decisions carry over
                self._escalate(run, planned, after_recheck=True)
            # 6. event brief -----------------------------------------------------
            run["status"] = "finalizing"; T["final_start"] = now()
            usable = [f for f in run["findings"].values()]
            try:
                final, errs = coord.finalize(run["question"], usable, run["escalations"], run["missing"], recheck_notes,
                                             run["units"])
            except CoordinatorError as e:  # still give the organizer a cited, rule-checked brief, clearly labelled
                from .coordinator import derive_rules as _dr, rules_final, validate_final
                final = rules_final(usable, run["escalations"], run["missing"], _dr(usable))
                final["summary"] = (f"COORDINATOR FAILED ({str(e)[:120]}). Rule-based brief built by code from the "
                                    "verified findings; every open decision below needs the organizer.")
                errs, final = validate_final(final, usable, run["units"], _dr(usable), run["escalations"], run["missing"],
                                             strip=True)
                run["coordinator_fallback"] = run.get("coordinator_fallback", []) + ["final"]
                self.event("coordinator", f"brief failed ({str(e)[:120]}); rule-based brief instead", run_id=rid)
            run["final"] = self._attach_citations(run, final)
            run["final_errors"] = errs
            run["rules"] = derive_rules(usable)
            T["final_end"] = now()
            run["status"] = "done"; T["done"] = now()
            self.event("run", f"run {rid} done in {T['done'] - T['submitted']:.1f}s "
                       f"({len(errs)} validation warnings; illustration {self._illustration_view(run)['status']})",
                       run_id=rid)
        except Exception as e:  # keep the board alive and show the failure
            run["status"] = "error"; run["error"] = f"{type(e).__name__}: {e}"
            traceback.print_exc()
            self.event("error", f"run {rid} failed: {e}", run_id=rid)
        finally:
            run["finished_at"] = now()  # memory clean-up counts from here
            self._save(run)

    def _ocr_job(self, run: dict, u: dict, again: bool = False) -> str:
        """One OCR job per scanned page (again=True: a fresh OCR attempt, e.g. for a recheck after a failed OCR)."""
        ocr = run.setdefault("ocr_jobs", {})
        if u["unit_id"] in ocr and not again:
            return ocr[u["unit_id"]]
        n = 1 + sum(1 for k in self.jobs if k.startswith(f"{run['id']}:ocr"))
        jid = f"{run['id']}:ocr{n}"
        self.add_job(id=jid, short=f"o{n}", kind="ocr", run_id=run["id"], unit_id=u["unit_id"], task="OCR the scanned page",
                     capability="ocr", priority=3, unit_kind="image", model=self.cfg.get("ocr", {}).get("label", "OCR"),
                     source_path=f"/runs/{run['id']}/src/{urllib.parse.quote(u['doc'])}")
        ocr[u["unit_id"]] = jid
        run["jobs"].append(jid)
        return jid

    def _deadline(self, kind: str) -> float:
        d = self.cfg["dispatcher"].get("deadlines_s") or {}
        return float(d.get(kind) or self.cfg["dispatcher"]["job_timeout_s"])

    def _has_cap(self, cap: str) -> bool:
        # paused (benchmark leg) or offline devices do not count: their jobs would only wait
        return any(cap in w.get("capabilities", []) and w["status"] != "offline" and w.get("enabled", True)
                   for w in self.workers.values())

    def _cap_model(self, cap: str) -> str:
        for w in self.workers.values():
            m = ((w.get("services") or {}).get(cap) or {}).get("model")
            if m:
                return m
        return "worker-local image generator" if cap == "illustrate" else cap

    def _add_summaries(self, run: dict) -> list[str]:
        """Short summaries (LFM2.5-Instruct) of every text unit, in parallel with extraction; scanned pages after OCR."""
        ids = []
        for n, u in enumerate(run["units"].values(), start=1):
            deps = [run["ocr_jobs"][u["unit_id"]]] if u["kind"] == "image" and u["unit_id"] in run.get("ocr_jobs", {}) else []
            if u["kind"] == "image" and not deps:
                continue
            jid = f"{run['id']}:s{n}"
            self.add_job(id=jid, short=f"s{n}", kind="summarize", run_id=run["id"], unit_id=u["unit_id"],
                         task="One-sentence summary", capability="summarize", priority=6, depends_on=deps,
                         unit_kind=u["kind"], unit_text=u.get("text"), model=self._cap_model("summarize"),
                         source_path=f"/runs/{run['id']}/src/{urllib.parse.quote(u['doc'])}")
            run["jobs"].append(jid)
            ids.append(jid)
        return ids

    def _retrieve(self, run: dict, top_k: int = 3):
        """MiniLM retrieval: embed every unit plus one query per escalation (and the request), then attach the most
        relevant passages, so the small local coordinator only reads what matters."""
        units = [u for u in run["units"].values() if u.get("text")]
        queries = [("request", run["question"])] + [(e["id"], f"{e['topic']}: {e['reason']}") for e in run["escalations"]]
        texts = [u["text"][:1000] for u in units] + [q for _, q in queries]
        jid = f"{run['id']}:emb1"
        self.add_job(id=jid, short="emb1", kind="embed", run_id=run["id"], unit_id=None, task="embed passages",
                     capability="embed", priority=2, payload={"texts": texts}, model=self._cap_model("embed"))
        run["jobs"].append(jid)
        self._wait_jobs([jid], timeout_s=self._deadline("embed") * 2)
        j = self.jobs[jid]
        if j["state"] != "done":
            self.event("retrieval", f"embedding failed ({j.get('error')}); the coordinator gets only the involved sources",
                       run_id=run["id"])
            return
        vecs = (j["result"].get("output") or {}).get("vectors") or []
        uv, qv = vecs[:len(units)], vecs[len(units):]

        def cos(a, b):
            na = sum(x * x for x in a) ** 0.5 or 1.0
            nb = sum(x * x for x in b) ** 0.5 or 1.0
            return sum(x * y for x, y in zip(a, b)) / (na * nb)
        ranked = {}
        for (qid, _), v in zip(queries, qv):
            sc = sorted(((cos(v, u), units[i]["unit_id"]) for i, u in enumerate(uv)), reverse=True)
            ranked[qid] = [{"unit_id": uid, "score": round(s, 3)} for s, uid in sc[:top_k]]
        for e in run["escalations"]:
            e["retrieved"] = [r for r in ranked.get(e["id"], []) if r["unit_id"] not in e["units"]][:2]
        run["retrieval"] = {"model": j["result"].get("model_reported"), "request_top": ranked.get("request", []),
                            "worker": j["history"][-1]["worker"]}
        self.event("retrieval", f"MiniLM ranked {len(units)} passages for {len(queries)} queries on "
                   f"{j['history'][-1]['worker']}", run_id=run["id"])

    def _escalate(self, run: dict, planned: dict, after_recheck: bool = False):
        """Code decides what needs judgment. After rechecks, decisions carry over by signature; an escalation
        that no longer holds is recorded as cleared; a new one stays open (no second cloud round: bounded)."""
        findings = list(run["findings"].values())
        esc = find_escalations(findings)
        if after_recheck:
            sig = lambda e: (e["type"], e["topic"], tuple(e["units"]))  # noqa: E731
            old = {sig(e): e for e in run["escalations"]}
            new_sigs = {sig(e) for e in esc}
            next_n = 1 + max([int(e["id"][1:]) for e in run["escalations"]] or [0])
            for e in esc:
                prev = old.get(sig(e))
                e["decision"] = prev.get("decision") if prev else {
                    "outcome": "open_decision", "explanation": "appeared after the recheck; not reviewed (one review round)",
                    "use_finding_ids": e["finding_ids"], "organizer_question": f"Decide: {e['topic']}"}
                if prev:
                    e["id"] = prev["id"]
                    e["retrieved"] = prev.get("retrieved", [])
                else:
                    e["id"] = f"e{next_n}"; next_n += 1
            run["cleared_escalations"] = [e for k, e in old.items() if k not in new_sigs]
            for e in run["cleared_escalations"]:
                self.event("escalation", f"{e['id']} {e['topic']} cleared after recheck", run_id=run["id"])
        else:
            for e in esc:
                self.event("escalation", f"{e['id']} -> coordinator: {e['topic']} ({e['reason'][:150]})", run_id=run["id"])
        run["escalations"] = esc
        run["recheck_candidates"] = recheck_candidates(findings)
        run["missing"] = missing_required(findings, planned)
        n_checks = sum(len(f.get("checks") or []) for f in findings)
        n_fail = sum(1 for f in findings for c in f.get("checks") or [] if c["ok"] is False)
        run["checks_summary"] = {"checks_run": n_checks, "checks_failed": n_fail, "escalations": len(esc),
                                 "recheck_candidates": len(run["recheck_candidates"]), "missing": len(run["missing"])}
        if not after_recheck:
            self.event("checks", f"code checks: {n_checks} run, {n_fail} failed -> {len(esc)} escalations to the "
                       f"coordinator, {len(run['recheck_candidates'])} recheck candidates, {len(run['missing'])} missing",
                       run_id=run["id"])

    # ------------------------------------------------------------ general mode
    def _store_task_result(self, run: dict, j: dict, body: dict, wid: str):
        from .general import clean_text
        res = {"device": wid, "model": body.get("model_reported"), "seconds": round(body.get("wall_s") or 0, 1),
               "sources": j.get("sources") or ((j.get("payload") or {}).get("task") or {}).get("unit_ids"),
               "gen_tps": ((body.get("ollama") or {}).get("gen_tps"))}
        img = body.pop("image_b64", None)
        if img:
            d = os.path.join(RUNS_DIR, run["id"], "img")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, f"{j['short']}.png"), "wb") as f:
                f.write(base64.b64decode(img))
            res["image_url"] = f"/runs/{run['id']}/img/{j['short']}.png"
        else:
            res["text"] = clean_text(body.get("output_text") or "")
        run.setdefault("general", {}).setdefault("results", {})[j["short"]] = res

    def _pipeline_general(self, run: dict, coord):
        """Frontend question + files -> Gemma plans tasks -> devices work -> Gemma combines and answers."""
        from . import general as G
        from .coordinator import CoordinatorError
        rid, T = run["id"], run["timing"]
        inventory = list(run["units"].values())
        caps = [c for c, dc in G.TASK_CAPS.items() if self._has_cap(dc)]
        ocr_ids = dict(run.get("ocr_jobs") or {})  # started in _pipeline, before planning
        history = run["options"].get("history") or []  # earlier turns of this chat (question + answer)
        if not caps and not ocr_ids and not history:
            raise RuntimeError("no device is online for any task capability")
        if ocr_ids:  # OCR takes well under a second per page: let Gemma plan with the text (bounded wait)
            self._wait_jobs(list(ocr_ids.values()), timeout_s=float(self.cfg["dispatcher"].get("ocr_before_plan_s", 20)))
        # 1. plan (Gemma) -----------------------------------------------------------
        run["status"] = "planning"; T["plan_start"] = now()
        ctx = {"units": [{"unit_id": u["unit_id"], "kind": u["kind"]} for u in inventory], "capabilities": caps,
               "has_history": bool(history)}
        if self.provider.offline:
            plan = G.rules_plan(run["question"], inventory, caps)
            coord.log("plan_general", {"state": "ok", "meta": {"provider": self.provider.label(), "model": "rules"}})
        else:
            plan, rec = coord._call("plan_general", G.plan_prompt(run["question"], inventory, caps, history),
                                    G.GENERAL_PLAN_SCHEMA, lambda o: G.validate_plan(o, inventory, caps, bool(history)),
                                    context=ctx)
            if rec.get("errors"):  # still invalid after the repair round: keep only tasks that can run
                ids = set()
                keep = []
                for t in plan.get("tasks") or []:
                    if t.get("capability") in caps and (t.get("instruction") or "").strip() and t.get("id") not in ids:
                        ids.add(t["id"])
                        keep.append(t)
                units = set(run["units"])
                for t in keep:
                    t["unit_ids"] = [u for u in t.get("unit_ids") or [] if u in units]
                    t["depends_on"] = [d for d in t.get("depends_on") or [] if d in ids and d != t["id"]]
                plan["tasks"] = keep
                self.event("plan", f"plan had validation errors after repair; kept {len(keep)} runnable tasks", run_id=rid)
                if not keep and not ocr_ids and not history:
                    raise RuntimeError("Gemma produced no runnable task")
        skipped = G.drop_scan_reading(plan, inventory)
        if skipped:
            self.event("plan", f"skipped {', '.join(skipped)}: reading a scan is the OCR device's job, so its text goes "
                       "straight to Gemma (and to any task that needs it), not to a text model", run_id=rid)
        run["general"] = {"plan": plan, "results": {}, "caps": caps}
        T["plan_end"] = now()
        if plan["tasks"]:
            self.event("plan", f"Gemma planned {len(plan['tasks'])} tasks: " +
                       ", ".join(f"{t['id']}={t['capability']}" for t in plan["tasks"]), run_id=rid)
        else:
            self.event("plan", "Gemma needs no device task: it answers from the " +
                       ("OCR text" if ocr_ids else "conversation") + " directly", run_id=rid)
        # 2. MiniLM picks passages for tasks that named none (OCR is already running since the run started) --------
        run["status"] = "extracting"
        needs_retrieval = [t for t in plan["tasks"] if not t.get("unit_ids") and t["capability"] in ("information", "writing", "reasoning")]
        if needs_retrieval and inventory and self._has_cap("embed"):
            if ocr_ids:
                self._wait_jobs(list(ocr_ids.values()), timeout_s=self._deadline("ocr") * 2)
            self._retrieve_for_tasks(run, needs_retrieval)
        elif needs_retrieval and inventory:  # no separate retrieval service: give those tasks the attached files
            for t in needs_retrieval:
                t["auto_units"] = [u["unit_id"] for u in inventory[:8]]
        # 3. one job per task; dependencies wait for earlier tasks (and the OCR of the files they read) ------
        jids = []
        for t in plan["tasks"]:
            jid = f"{rid}:{t['id']}"
            deps = [f"{rid}:{d}" for d in t.get("depends_on") or []]
            deps += [ocr_ids[u] for u in (t.get("unit_ids") or t.get("auto_units") or []) if u in ocr_ids
                     and self.jobs[ocr_ids[u]]["state"] not in TERMINAL]
            cap = G.TASK_CAPS[t["capability"]]
            self.add_job(id=jid, short=t["id"], kind="task", run_id=rid, unit_id=None, task=t["instruction"],
                         capability=cap, depends_on=deps, payload={"task": t, "prompt": t["instruction"]},
                         model=self._cap_model(cap), priority=4)
            run["jobs"].append(jid)
            jids.append(jid)
        self._wait_jobs(jids + list(ocr_ids.values()))  # Gemma also reads the OCR text itself when it combines
        T["extract_end"] = now()
        for jid in jids:
            j = self.jobs[jid]
            if j["state"] == "failed":
                run["general"]["results"][j["short"]] = {"error": j.get("error"), "device": None}
        # 4. combine (Gemma) ---------------------------------------------------------
        run["status"] = "finalizing"; T["final_start"] = now()
        results = run["general"]["results"]
        ocr_texts = [(u["unit_id"], u.get("text") or "") for u in run["units"].values() if u["kind"] == "image"]
        try:
            if self.provider.offline:
                out = G.rules_combine(plan, results, ocr_texts)
            else:
                out, rec = coord._call("combine", G.combine_prompt(run["question"], plan, results, ocr_texts, history),
                                       G.COMBINE_SCHEMA, lambda o: G.validate_combine(o, plan))
        except CoordinatorError as e:
            out = G.rules_combine(plan, results, ocr_texts)
            out["answer"] = f"GEMMA COULD NOT COMBINE ({str(e)[:120]}): the task outputs are shown as they are.\n\n" + out["answer"]
            run["coordinator_fallback"] = ["combine"]
        run["general"]["answer"] = out
        T["final_end"] = now()
        run["status"] = "done"; T["done"] = now()
        self.event("run", f"run {rid} done in {T['done'] - T['submitted']:.1f}s ({len(results)} task results)", run_id=rid)

    def _retrieve_for_tasks(self, run: dict, tasks: list[dict], top_k: int = 3):
        units = [u for u in run["units"].values() if u.get("text")]
        if not units:
            return
        texts = [u["text"][:1000] for u in units] + [t["instruction"] for t in tasks]
        jid = f"{run['id']}:emb1"
        self.add_job(id=jid, short="emb1", kind="embed", run_id=run["id"], unit_id=None, task="embed passages",
                     capability="embed", priority=2, payload={"texts": texts}, model=self._cap_model("embed"))
        run["jobs"].append(jid)
        self._wait_jobs([jid], timeout_s=self._deadline("embed") * 2)
        j = self.jobs[jid]
        if j["state"] != "done":
            self.event("retrieval", f"embedding failed ({j.get('error')}): tasks get the first files instead", run_id=run["id"])
            for t in tasks:
                t["auto_units"] = [u["unit_id"] for u in units[:top_k]]
            return
        vecs = (j["result"].get("output") or {}).get("vectors") or []
        uv, qv = vecs[:len(units)], vecs[len(units):]

        def cos(a, b):
            na = sum(x * x for x in a) ** 0.5 or 1.0
            nb = sum(x * x for x in b) ** 0.5 or 1.0
            return sum(x * y for x, y in zip(a, b)) / (na * nb)
        for t, v in zip(tasks, qv):
            ranked = sorted(((cos(v, e), units[i]["unit_id"]) for i, e in enumerate(uv)), reverse=True)[:top_k]
            t["auto_units"] = [u for _, u in ranked]
            t["retrieval"] = [{"unit_id": u, "score": round(s, 3)} for s, u in ranked]
        self.event("retrieval", f"MiniLM picked passages for {len(tasks)} tasks on {j['history'][-1]['worker']}",
                   run_id=run["id"])

    def _maybe_illustrate(self, run: dict, plan: dict):
        prompt = plan.get("illustration_prompt")
        if not (self.cfg.get("illustration") or {}).get("enabled", True) or run["options"].get("illustration") is False:
            run["illustration"] = {"status": "not requested", "reason": "illustration disabled for this run"}
            return
        if not prompt:
            run["illustration"] = {"status": "not requested", "reason": "the plan has no illustration prompt"}
            return
        jid = f"{run['id']}:illus"
        with self.cond:  # only the newest run's illustration waits for an image worker
            for o in self.jobs.values():
                if o["kind"] == "illustrate" and o["state"] == "ready":
                    o["state"] = "failed"; o["error"] = f"cancelled: run {run['id']} requested a newer illustration"
        self.add_job(id=jid, short="illus", kind="illustrate", run_id=run["id"], unit_id=None, task=prompt,
                     capability="illustrate", priority=9, optional=True, model=self._cap_model("illustrate"),
                     timeout_s=(self.cfg.get("illustration") or {}).get("job_timeout_s", 300),
                     payload={"prompt": prompt})
        run["illustration_job"] = jid
        self.event("illustration", f"optional illustration job queued (the batch does not wait for it): {prompt[:100]}",
                   run_id=run["id"], job_id=jid)

    def _illustration_view(self, run: dict) -> dict:
        jid = run.get("illustration_job")
        j = self.jobs.get(jid or "")
        if not j:
            return run.get("illustration") or {"status": "not requested"}
        capable = [w for w in self.workers.values() if "illustrate" in w.get("capabilities", [])]
        online = [w for w in capable if w["status"] != "offline" and w["enabled"]]
        pre = [f"{w['worker_id']}: {(w.get('illustrate') or {}).get('reason')}" for w in self.workers.values()
               if (w.get("illustrate") or {}).get("ok") is False]
        v = {"prompt": j["task"], "attempts": j["attempts"]}
        if j["state"] == "done":
            r = j.get("result") or {}
            return v | {"status": "done", "image_url": r.get("image_url"), "worker": j["history"][-1]["worker"],
                        "wall_s": r.get("wall_s"), "peak_ram_gb": r.get("peak_ram_gb"), "simulated": r.get("simulated")}
        if j["state"] == "leased":
            return v | {"status": "generating", "worker": j["lease"]["worker"], "since": j["lease"]["started"]}
        if j["state"] == "failed":
            return v | {"status": "unavailable", "reason": f"image job failed: {j.get('error')}"}
        lost = [h for h in j["history"] if h["outcome"].startswith("lost")]
        if not online:
            why = ("the image worker went offline" if lost or (capable and not online) else
                   "no worker passed the image-generation memory/time check" if pre else "no image-generation worker is connected")
            return v | {"status": "unavailable", "reason": why, "preflight_failures": pre,
                        "note": "the job stays queued and runs if a capable worker connects"}
        return v | {"status": "pending", "reason": "queued: runs when a laptop with image generation is free"}

    def _apply_rechecks(self, run) -> list[dict]:
        notes = []
        for rc in run["rechecks"]:
            j = self.jobs[rc["job_id"]]
            for fname, orig_id in (j.get("recheck") or {}).get("of", {}).items():
                new_id = f"{rc['short']}.{fname}"
                new = run["findings"].get(new_id)
                orig = run["findings"].get(orig_id)
                if not new or not orig:
                    notes.append({"recheck": rc["short"], "field": fname, "outcome": "recheck failed", "original": orig_id})
                    continue
                agree = new["value_norm"] == orig["value_norm"]
                if agree:
                    orig["status"] = "confirmed"
                    new["status"] = "rechecked"
                else:
                    # a re-read only replaces the original if its own evidence holds AND it passes the code checks
                    # (a recheck that answers a phone number for a blank time field must not overwrite the blank)
                    good_new = new["evidence"]["status"] in ("verified", "fuzzy", "image", "n/a (null value)")                         and not failed_checks(new, WORKER_CHECKS)
                    if good_new:
                        orig["status"] = "superseded"; orig["superseded_by"] = new_id
                    else:
                        new["status"] = "doubtful"
                notes.append({"recheck": rc["short"], "unit": rc["unit_id"], "field": fname, "original": orig_id,
                              "original_value": orig["value"], "recheck_finding": new_id, "recheck_value": new["value"],
                              "worker_original": orig["worker"], "worker_recheck": new["worker"],
                              "outcome": "confirmed" if agree else ("replaced" if orig["status"] == "superseded" else "disputed")})
        run["recheck_notes"] = notes
        return notes

    def _attach_citations(self, run, final):
        """Map finding ids to sources the user can open (and verify the files exist)."""
        def cite(fid):
            f = run["findings"].get(fid)
            if not f:
                return {"finding": fid, "valid": False}
            u = run["units"][f["unit_id"]]
            ok = os.path.exists(os.path.join(RUNS_DIR, run["id"], "sources", u["doc"]))
            return {"finding": fid, "valid": ok, "unit_id": u["unit_id"], "doc": u["doc"],
                    "label": f"{u['unit_id']} - {f['field']}", "value": f["value"], "quote": f["quote"]}
        for s in final.get("schedule", []):
            s["sources"] = [cite(c) for c in s.get("citations", [])]
        for c in final.get("conflicts", []):
            for sd in c.get("sides", []):
                sd["sources"] = [cite(x) for x in sd.get("citations", [])]
        for q in final.get("questions", []):
            q["sources"] = [cite(x) for x in q.get("citations", [])]
        return final

    def _save(self, run):
        try:
            with self.lock:
                snap = json.loads(json.dumps(self.run_view(run), default=str))
            atomic_write_json(os.path.join(RUNS_DIR, run["id"], "run.json"), snap)
        except Exception as e:
            print("save failed", e)

    # ------------------------------------------------------------ chats: several turns with the cluster
    def _any_run(self, rid: str) -> dict | None:
        """A run from this session (live view) or a finished one from an earlier session (saved view)."""
        with self.lock:
            if rid in self.runs:
                return self.run_view(self.runs[rid])
            return self._archived_view(rid)

    def _index_archived(self, view: dict):
        self.archived[view["id"]] = {"id": view["id"], "status": view["status"], "question": view.get("question", ""),
                                     "submitted": view["timing"]["submitted"]}
        self._archive_cache[view["id"]] = view
        self._archive_cache.move_to_end(view["id"])
        while len(self._archive_cache) > 30:
            self._archive_cache.popitem(last=False)

    def _archived_view(self, rid: str) -> dict | None:
        """A finished run's full view: from the small cache, else from runs/<id>/run.json."""
        if rid not in self.archived:
            return None
        with self.lock:
            if rid in self._archive_cache:
                self._archive_cache.move_to_end(rid)
                return self._archive_cache[rid]
        try:
            with open(os.path.join(RUNS_DIR, os.path.basename(rid), "run.json"), encoding="utf-8") as f:
                view = json.load(f)
        except (OSError, ValueError):
            return None
        with self.lock:
            self._index_archived(view)
        return view

    def _save_chat(self, chat: dict):
        atomic_write_json(os.path.join(CHATS_DIR, f"{chat['id']}.json"), chat)

    def chat_context(self, chat_id: str | None, question: str, new_files: list[tuple[str, bytes]]):
        """Find or start the chat for a new message. Returns (chat, history, carried files): history = the earlier
        finished turns (question + answer, newest CHAT_TURNS, answers trimmed); carried = files attached earlier in
        this chat that the new message did not replace, so follow-ups can still read them."""
        with self.lock:
            chat = self.chats.get(chat_id or "")
            if not chat:
                cid = time.strftime("%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
                title = re.sub(r"\s+", " ", question).strip()
                chat = {"id": cid, "title": title[:70] + ("…" if len(title) > 70 else ""), "created": now(),
                        "updated": now(), "runs": []}
                self.chats[cid] = chat
        history, carried, names = [], [], {n for n, _ in new_files}
        for rid in reversed(chat["runs"]):
            r = self._any_run(rid)
            if not r:
                continue
            ans = ((r.get("general") or {}).get("answer") or {}).get("answer")
            if ans and len(history) < CHAT_TURNS:
                history.append({"question": r["question"], "answer": ans[:CHAT_ANSWER_CHARS] +
                                ("…" if len(ans) > CHAT_ANSWER_CHARS else "")})
            src = os.path.join(RUNS_DIR, os.path.basename(rid), "sources")
            if os.path.isdir(src):
                for fn in sorted(os.listdir(src)):
                    if fn not in names and len(carried) + len(new_files) < CHAT_MAX_FILES:
                        names.add(fn)
                        with open(os.path.join(src, fn), "rb") as f:
                            carried.append((fn, f.read()))
        history.reverse()  # oldest first, like a transcript
        return chat, history, carried

    def add_chat_run(self, chat: dict, rid: str):
        with self.lock:
            chat["runs"].append(rid)
            chat["updated"] = now()
            self._save_chat(chat)

    def chat_list(self) -> list[dict]:
        with self.lock:
            out = [{"id": c["id"], "title": c["title"], "updated": c["updated"], "turns": len(c["runs"])}
                   for c in self.chats.values() if c["runs"]]
        return sorted(out, key=lambda c: -c["updated"])[:100]

    def chat_view(self, chat_id: str) -> dict | None:
        chat = self.chats.get(chat_id)
        if not chat:
            return None
        return {**chat, "turns": [v for v in (self._any_run(r) for r in chat["runs"]) if v]}

    def delete_chat(self, chat_id: str) -> bool:
        """Forget the conversation (its runs stay on the board)."""
        with self.lock:
            chat = self.chats.pop(chat_id, None)
        if chat:
            try:
                os.remove(os.path.join(CHATS_DIR, f"{chat_id}.json"))
            except OSError:
                pass
        return bool(chat)

    # ------------------------------------------------------------ views
    def run_view(self, run: dict) -> dict:
        jobs = [self.jobs[j] for j in run["jobs"] + [r["job_id"] for r in run["rechecks"]] if j in self.jobs]
        if run.get("illustration_job") in self.jobs:
            jobs.append(self.jobs[run["illustration_job"]])
        return {**{k: v for k, v in run.items() if k not in ("events",)}, "jobs": [_job_view(j) for j in jobs],
                "illustration": self._illustration_view(run),
                "events": list(run["events"])[-200:], "overlap": overlap_stats(jobs),
                "units": {k: {kk: vv for kk, vv in u.items()} for k, u in run["units"].items()}}

    def state(self, run_id: str | None) -> dict:
        with self.lock:
            workers = []
            for w in self.workers.values():
                cj = self.jobs.get(w.get("current_job") or "")
                workers.append({**w, "age_s": round(now() - w["last_seen"], 1),
                                "current": _job_view(cj) if cj else None})
            runs = [{"id": r["id"], "status": r["status"] + " (saved)", "question": r["question"][:80],
                     "submitted": r["submitted"]} for r in self.archived.values() if r["id"] not in self.runs]
            runs += [{"id": r["id"], "status": r["status"], "question": r["question"][:80],
                      "submitted": r["timing"]["submitted"]} for r in self.runs.values()]
            runs.sort(key=lambda r: r["submitted"])
            runs = runs[-STATE_RUNS:]  # the picker needs the recent ones; older runs still open by id
            if run_id and run_id not in self.runs and run_id in self.archived:
                view = self._archived_view(run_id)
            else:
                run = self.runs.get(run_id) if run_id else (max(self.runs.values(), key=lambda r: r["timing"]["submitted"])
                                                            if self.runs else None)
                view = self.run_view(run) if run else None
            return {"now": now(), "workers": workers, "runs": runs, "run": view,
                    "events": list(self.events)[-60:], "config": {
                        "models": self.cfg["models"], "coordinator": self.provider.label(),
                        "num_ctx": self.cfg["generation"].get("num_ctx"), "ocr": self.cfg.get("ocr", {}).get("label"),
                        "max_active_jobs_per_machine": self.cfg["dispatcher"].get("max_active_jobs_per_machine", 1)}}


class _Rec(dict):
    def update(self, *a, **kw):
        super().update(*a, **kw)
        if self.get("state") != "running" and "ended" not in self:
            self["ended"] = now()


def _job_view(j: dict) -> dict:
    v = {k: j.get(k) for k in ("id", "short", "kind", "run_id", "unit_id", "task", "capability", "model", "state",
                               "attempts", "priority", "error", "recheck", "target_worker", "created")}
    v["history"] = j["history"]
    v["optional"] = bool(j.get("optional"))
    v["fields"] = [f["name"] for f in (j.get("schema") or {}).get("fields", [])]
    v["worker"] = j["history"][-1]["worker"] if j["history"] else None
    r = j.get("result") or {}
    v["model_reported"] = r.get("model_reported")
    v["ollama"] = r.get("ollama")
    v["wall_s"] = r.get("wall_s")
    v["json_retries"] = r.get("json_retries")
    v["ctx"] = r.get("ctx")
    if j["kind"] in ("tokbench", "warmup"):
        v["text"] = (r.get("output_text") or "")[:200]
    return v


def overlap_stats(jobs: list[dict]) -> dict:
    """Seconds during which >=2 distinct physical machines (and >=2 worker processes) were running jobs."""
    iv = []
    for j in jobs:
        for h in j["history"]:
            iv.append((h["start"], h["end"] or now(), None if h.get("simulated") else (h.get("machine_id") or h["worker"]),
                       h["worker"]))
    pts = sorted({p for a, b, *_ in iv for p in (a, b)})
    phys = proc = 0.0
    for a, b in zip(pts, pts[1:]):
        mid = (a + b) / 2
        active = [x for x in iv if x[0] <= mid < x[1]]
        if len({x[2] for x in active if x[2]}) >= 2:
            phys += b - a
        if len({x[3] for x in active}) >= 2:
            proc += b - a
    return {"physical_overlap_s": round(phys, 2), "process_overlap_s": round(proc, 2),
            "machines": sorted({x[2] for x in iv if x[2]}), "workers": sorted({x[3] for x in iv})}


# ------------------------------------------------------------------ HTTP
SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


# ---------------------------------------------------------------- web security
# Uploads: only the types the ingester reads. Anything else (html, svg, js, ...) is refused, because uploaded files are
# served back from this origin and could otherwise run script inside the app (stored XSS).
UPLOAD_TYPES = {".txt": "text/plain; charset=utf-8", ".eml": "text/plain; charset=utf-8",
                ".md": "text/plain; charset=utf-8", ".pdf": "application/pdf", ".png": "image/png",
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
UI_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
            ".js": "text/javascript; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml", ".ico": "image/x-icon"}
MAX_BODY = 64 * 1024 * 1024  # one request (base64 files included)
PAGE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
USER_FILE_CSP = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"  # uploaded text: never runs


def host_allowed(host_header: str | None, extra: list[str]) -> bool:
    """Protect against DNS rebinding: answer only to IP addresses, localhost, this machine's own names and
    dispatcher.allowed_hosts. A rebinding attack needs a domain name the attacker controls, so it is refused."""
    if not host_header:
        return True  # HTTP/1.0 clients on the LAN
    h = host_header.strip().lower()
    h = h[1:h.index("]")] if h.startswith("[") and "]" in h else h.rsplit(":", 1)[0] if h.count(":") == 1 else h
    try:
        import ipaddress
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    import socket
    names = {"localhost", socket.gethostname().lower(), socket.getfqdn().lower()}
    names |= {n + ".local" for n in list(names)} | {x.lower() for x in extra}
    return h in names or h.endswith(".localhost")


PUBLIC_PATHS = {"/welcome", "/ui/welcome.js", "/login", "/ui/login.js", "/ui/theme.css", "/ui/theme.js", "/ui/ask.css",
                "/ui/auth.js", "/api/login", "/api/whoami"}


def make_handler(hub: Hub):
    from .webauth import COOKIE, SESSION_S, Auth
    extra_hosts = list(hub.cfg.get("dispatcher", {}).get("allowed_hosts") or [])
    auth = Auth(RUNS_DIR)
    hub.auth = auth

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json", extra=None):
            data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            if ctype.startswith("text/html"):
                self.send_header("Content-Security-Policy", PAGE_CSP)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _json(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}") if n else {}

        def _blocked(self, post: bool) -> bool:
            """Refuse requests a hostile web page could make on a LAN user's behalf (sends the error itself)."""
            if not host_allowed(self.headers.get("Host"), extra_hosts):
                self._send(421, {"error": "unknown host name; add it to dispatcher.allowed_hosts"})
                return True
            if not post:
                return False
            # CSRF: browsers can only send application/json cross-site after a CORS preflight, which is never
            # granted here; same-site pages and the LAN tools (workers, n8n, bench) all send JSON
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                self._send(415, {"error": "send JSON (Content-Type: application/json)"})
                return True
            origin, host = self.headers.get("Origin"), self.headers.get("Host")
            if origin and origin != "null" and urllib.parse.urlparse(origin).netloc.lower() != (host or "").lower():
                self._send(403, {"error": "cross-origin request refused"})
                return True
            if origin == "null" or (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
                self._send(403, {"error": "cross-site request refused"})
                return True
            if int(self.headers.get("Content-Length") or 0) > MAX_BODY:
                self._send(413, {"error": f"request too large (max {MAX_BODY // 2 ** 20} MB)"})
                self.close_connection = True
                return True
            return False

        # ---- login
        def _token(self):
            for part in (self.headers.get("Cookie") or "").split(";"):
                k, _, v = part.strip().partition("=")
                if k == COOKIE:
                    return v
            return None

        def _signed_in(self) -> bool:
            return auth.session_ok(self._token())

        def _gate(self, path: str) -> bool:
            """True when the request may go on; otherwise the login redirect / 401 has been sent."""
            if path in PUBLIC_PATHS or not auth.enabled or self._signed_in():
                return True
            if path.startswith("/api/") and auth.machine_ok(self.headers.get("X-Frankenstein-Key")):
                return True  # n8n, workers, bench: the dispatcher key opens the API, never the pages
            if path.startswith("/api/"):
                self._send(401, {"error": "login required", "login": "/login"})
            else:
                nxt = urllib.parse.quote(self.path, safe="/?=&")
                self._send(303, b"", "text/plain", {"Location": f"/welcome?next={nxt}"})  # welcome page, then sign in
            return False

        def _cookie(self, token: str | None) -> dict:
            if token:
                return {"Set-Cookie": f"{COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_S}"}
            return {"Set-Cookie": f"{COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"}

        def do_GET(self):
            if self._blocked(post=False):
                return
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
            if not self._gate(u.path):
                return
            try:
                if u.path == "/welcome":
                    return self._file(os.path.join(UI_DIR, "welcome.html"))
                if u.path == "/login":
                    if not auth.enabled or self._signed_in():
                        return self._send(303, b"", "text/plain", {"Location": "/"})
                    return self._file(os.path.join(UI_DIR, "login.html"))
                if u.path == "/api/whoami":
                    return self._send(200, {"login": auth.enabled, "signed_in": self._signed_in()})
                if u.path in ("/", "/ask"):  # the simple page for people asking the cluster
                    return self._file(os.path.join(UI_DIR, "ask.html"))
                if u.path in ("/board", "/index.html"):  # the full machine / job board
                    return self._file(os.path.join(UI_DIR, "index.html"))
                if parts[:1] == ["ui"] and len(parts) == 2:
                    return self._file(os.path.join(UI_DIR, os.path.basename(parts[1])))
                if u.path == "/api/state":
                    return self._send(200, hub.state((q.get("run") or [None])[0]))
                if u.path == "/api/chats":
                    return self._send(200, {"chats": hub.chat_list()})
                if parts[:2] == ["api", "chats"] and len(parts) == 3:
                    view = hub.chat_view(parts[2])
                    return self._send(200, view) if view else self._send(404, {"error": "unknown chat"})
                if parts[:2] == ["api", "batch"] and len(parts) == 3:
                    with hub.lock:
                        ids = hub.batches.get(parts[2], [])
                        return self._send(200, {"jobs": [_job_view(hub.jobs[i]) | {"result": hub.jobs[i]["result"]}
                                                         for i in ids]})
                if parts[:1] == ["runs"] and len(parts) == 4 and parts[2] == "img":
                    return self._file(os.path.join(RUNS_DIR, os.path.basename(parts[1]), "img", os.path.basename(parts[3])))
                if parts[:1] == ["runs"] and len(parts) == 3 and parts[2] == "illustration.png":
                    return self._file(os.path.join(RUNS_DIR, os.path.basename(parts[1]), "illustration.png"))
                if parts[:1] == ["runs"] and len(parts) == 4 and parts[2] == "src":
                    rid, name = os.path.basename(parts[1]), os.path.basename(parts[3])
                    return self._file(os.path.join(RUNS_DIR, rid, "sources", name), user_content=True)
                if parts[:1] == ["packets"] and len(parts) == 3:  # warm-up inputs for benchmarks
                    return self._file(os.path.join(PACKETS_DIR, os.path.basename(parts[1]), os.path.basename(parts[2])),
                                      user_content=True)
                return self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

        def _file(self, path, user_content=False):
            """user_content=True: an uploaded file or packet file. Served only as one of the upload types, text
            sandboxed (never runs), anything else as a download; never as HTML/SVG/JS from this origin."""
            if not os.path.isfile(path):
                return self._send(404, {"error": "not found"})
            ext = os.path.splitext(path)[1].lower()
            with open(path, "rb") as f:
                data = f.read()
            if not user_content:
                return self._send(200, data, UI_TYPES.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream")
            ctype = UPLOAD_TYPES.get(ext)
            if not ctype:
                return self._send(200, data, "application/octet-stream",
                                  {"Content-Disposition": "attachment", "Content-Security-Policy": USER_FILE_CSP})
            return self._send(200, data, ctype, {"Content-Security-Policy": USER_FILE_CSP} if ctype.startswith("text/") else None)

        def do_POST(self):
            if self._blocked(post=True):
                return
            u = urllib.parse.urlparse(self.path)
            parts = [urllib.parse.unquote(p) for p in u.path.split("/") if p]
            if not self._gate(u.path):
                n = int(self.headers.get("Content-Length") or 0)
                if n:
                    self.rfile.read(n)
                return
            try:
                body = self._json()
                if u.path == "/api/login":
                    token, why = auth.login(self.client_address[0], body.get("password"))
                    if not token:
                        return self._send(429 if why.startswith("too many") else 401, {"error": why})
                    return self._send(200, {"ok": True}, extra=self._cookie(token))
                if u.path == "/api/logout":
                    auth.logout(self._token())
                    return self._send(200, {"ok": True}, extra=self._cookie(None))
                if u.path == "/api/workers/register":
                    return self._send(200, hub.register(body))
                if u.path == "/api/workers/heartbeat":
                    ok = hub.heartbeat(body.get("worker_id"), body)
                    return self._send(200 if ok else 404, {"ok": ok})
                if u.path == "/api/workers/pull":
                    job = hub.pull(body.get("worker_id"), float(body.get("wait_s", 15)))
                    if job == "unknown":
                        return self._send(404, {"error": "register first"})
                    return self._send(200, {"job": job})
                if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "result":
                    code, resp = hub.complete(body.get("worker_id"), parts[2], body)
                    return self._send(code, resp)
                if parts[:2] == ["api", "workers"] and len(parts) == 4 and parts[3] == "enable":
                    hub.set_enabled(parts[2], body.get("enabled", True))
                    return self._send(200, {"ok": True})
                if u.path == "/api/runs":
                    files = []
                    if body.get("packet"):
                        d = os.path.join(PACKETS_DIR, os.path.basename(body["packet"]))
                        if not os.path.isdir(d):
                            return self._send(400, {"error": "unknown packet"})
                        for name in sorted(os.listdir(d)):
                            with open(os.path.join(d, name), "rb") as f:
                                files.append((name, f.read()))
                    for fobj in body.get("files") or []:
                        name = SAFE_NAME.sub("_", os.path.basename(str(fobj.get("name") or "")))[:120].lstrip(".") or "upload"
                        if os.path.splitext(name)[1].lower() not in UPLOAD_TYPES:
                            return self._send(400, {"error": f"{name}: only " + ", ".join(sorted(UPLOAD_TYPES)) +
                                                             " files can be attached"})
                        files.append((name, base64.b64decode(fobj["data_b64"], validate=True)))
                    opts = body.get("options") or {}
                    if not files and opts.get("mode") != "general":  # a plain question needs no attachments
                        return self._send(400, {"error": "no files"})
                    if not (body.get("question") or "").strip() and opts.get("mode") == "general":
                        return self._send(400, {"error": "empty request"})
                    if opts.get("plan_file") and not os.path.normpath(opts["plan_file"]).startswith("bench"):
                        return self._send(400, {"error": "plan_file must live under bench/"})
                    chat = None
                    if opts.get("mode") == "general":  # every question belongs to a chat; follow-ups see earlier turns
                        chat, hist, carried = hub.chat_context(opts.get("chat_id"), body.get("question") or "", files)
                        opts = {**opts, "chat_id": chat["id"], "history": hist,
                                "carried_files": [n for n, _ in carried]}
                        files = files + carried
                    run = hub.create_run(body.get("question") or "", files, opts)
                    if chat:
                        hub.add_chat_run(chat, run["id"])
                    return self._send(200, {"run_id": run["id"], "chat_id": chat["id"] if chat else None})
                if parts[:2] == ["api", "chats"] and len(parts) == 4 and parts[3] == "delete":
                    return self._send(200 if hub.delete_chat(parts[2]) else 404, {"ok": True})
                if u.path == "/api/batch":
                    bid = uuid.uuid4().hex[:8]
                    ids = []
                    for k, spec in enumerate(body.get("jobs", [])):
                        j = hub.add_job(id=f"{bid}:{k}", short=f"{spec.get('kind', 'tokbench')}{k}", run_id=f"batch-{bid}",
                                        kind=spec.get("kind", "tokbench"), capability=spec.get("capability", "text"),
                                        prompt=spec.get("prompt"), target_worker=spec.get("target_worker"),
                                        gen_overrides=spec.get("generation"), unit_id=None, task=spec.get("task", ""),
                                        source_path=spec.get("source_path"), unit_kind=spec.get("unit_kind"),
                                        payload=spec.get("payload"))
                        ids.append(j["id"])
                    with hub.lock:
                        hub.batches[bid] = ids
                    return self._send(200, {"batch_id": bid, "jobs": ids})
                return self._send(404, {"error": "not found"})
            except Exception as e:
                traceback.print_exc()
                return self._send(500, {"error": str(e)})

    return H


class QuietServer(ThreadingHTTPServer):
    """A browser closing its connection (tab closed, page reloaded mid-poll) is normal, not a crash: no traceback."""

    def handle_error(self, request, client_address):
        import sys
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser(description="Frankenstein dispatcher + job board")
    ap.add_argument("--host"); ap.add_argument("--port", type=int); ap.add_argument("--config")
    args = ap.parse_args()
    cfg = load_config(args.config)
    host = args.host or cfg["dispatcher"]["host"]
    port = args.port or cfg["dispatcher"]["port"]
    os.makedirs(RUNS_DIR, exist_ok=True)
    hub = Hub(cfg)
    from .devices import load_devices, start_executors
    dcfg = load_devices()
    if dcfg:
        hub.devices_cfg = dcfg
        start_executors(hub, dcfg)
    srv = QuietServer((host, port), make_handler(hub))
    srv.daemon_threads = True
    print(f"Frankenstein dispatcher on http://{host}:{port}  coordinator={hub.provider.label()}  models={cfg['models']}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
