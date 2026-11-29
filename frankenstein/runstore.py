"""Runs as records: creating a run, saving it (atomically), the read-only archive of finished runs (a small
index in memory, full views from runs/<id>/run.json on demand), and the views the web UI polls.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid

from . import storage
from .common import now
from .ingest import build_inventory
from .storage import atomic_write_json

STATE_RUNS = 200          # newest runs listed by /api/state (the run picker); older ones open by id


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


class RunStoreMixin:
    """Part of Hub (frankenstein/dispatcher.py); uses the Hub's shared state (self.lock, self.jobs, self.runs, ...)."""

    # ------------------------------------------------------------ runs
    def create_run(self, question: str, files: list[tuple[str, bytes]], options: dict) -> dict:
        rid = time.strftime("%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        src = os.path.join(storage.RUNS_DIR, rid, "sources")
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
        self._save(run)  # on disk from the start: a restart mid-run shows it as interrupted instead of losing it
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

    def _save(self, run):
        try:
            with self.lock:
                snap = json.loads(json.dumps(self.run_view(run), default=str))
            atomic_write_json(os.path.join(storage.RUNS_DIR, run["id"], "run.json"), snap)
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
        if view["id"] not in self.runs and view.get("status") not in ("done", "error"):
            # saved while still running, and its dispatcher is gone: it will never finish. Show it as failed so the
            # chat stops waiting and the person can send it again.
            view["status"] = "error"
            view["error"] = "interrupted: the dispatcher restarted before this finished. Please send it again."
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
            with open(os.path.join(storage.RUNS_DIR, os.path.basename(rid), "run.json"), encoding="utf-8") as f:
                view = json.load(f)
        except (OSError, ValueError):
            return None
        with self.lock:
            self._index_archived(view)
        return view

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
