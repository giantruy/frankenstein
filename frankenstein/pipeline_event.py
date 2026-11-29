"""The event-brief pipeline: plan -> extraction (OCR first for scans) -> code checks and escalations ->
coordinator review -> bounded rechecks -> cited brief. Also the run entry point that hands chat runs to
pipeline_chat.
"""
from __future__ import annotations

import base64
import json
import os
import traceback
import urllib.parse

from . import storage
from .common import ROOT, norm_value, now, ocr_locate, resolve_schema, value_supported, verify_quote
from .checks import WORKER_CHECKS, failed as failed_checks, finding_checks, find_escalations, missing_required, recheck_candidates, unit_checks
from .coordinator import Coordinator, CoordinatorError, derive_rules


class EventPipelineMixin:
    """Part of Hub (frankenstein/dispatcher.py); uses the Hub's shared state (self.lock, self.jobs, self.runs, ...)."""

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

    def _save_illustration(self, j: dict, body: dict) -> dict:
        body = dict(body)
        data = body.pop("image_b64", None)
        if data and j["run_id"] in self.runs:
            path = os.path.join(storage.RUNS_DIR, j["run_id"], "illustration.png")
            with open(path, "wb") as f:
                f.write(base64.b64decode(data))
            body["image_url"] = f"/runs/{j['run_id']}/illustration.png"
            self.event("illustration", f"illustration for {j['run_id']} done on {body.get('worker_id')} in "
                       f"{body.get('wall_s', 0):.0f}s", run_id=j["run_id"], job_id=j["id"])
            run = self.runs[j["run_id"]]
            if run["status"] == "done":
                self._save(run)
        return body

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
            ok = os.path.exists(os.path.join(storage.RUNS_DIR, run["id"], "sources", u["doc"]))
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
