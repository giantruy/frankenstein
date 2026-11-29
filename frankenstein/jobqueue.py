"""The job queue: workers and devices, leases and heartbeats, deadlines and retries, dependencies, the
parallel overflow routing, job payloads and results, and the memory clean-up of finished work.
"""
from __future__ import annotations

import json
import time
import uuid

from .common import now

TERMINAL = ("done", "failed")

KEEP_FINISHED_S = 1800    # finished runs leave memory after this (dispatcher.keep_finished_runs_s); they stay on disk

# Parallel overflow: when no device of a job's own capability is free, an idle device whose chat model can do the same
# kind of work takes it (in this order), so independent jobs run side by side instead of queueing on one device.
# Override with dispatcher.overflow in the config ({} turns it off). OCR, images and embeddings never overflow.
DEFAULT_OVERFLOW = {"text": ["summarize", "code", "check"], "summarize": ["text", "code"]}

OVERFLOW_KINDS = ("extract", "recheck", "task", "summarize")


class JobQueueMixin:
    """Part of Hub (frankenstein/dispatcher.py); uses the Hub's shared state (self.lock, self.jobs, self.runs, ...)."""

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

    def _wait_jobs(self, ids: list[str], timeout_s: float | None = None) -> bool:
        """Wait until every job is done or failed; optional jobs get a timeout so they never block the batch."""
        end = time.time() + timeout_s if timeout_s else None
        with self.cond:
            while not all(self.jobs[i]["state"] in TERMINAL for i in ids):
                if end and time.time() > end:
                    return False
                self.cond.wait(1.0)
        return True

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
