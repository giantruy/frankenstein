"""Solo-vs-cluster benchmark. Run against a live dispatcher with the workers already connected.

  py bench/bench.py                                  # auto: fastest laptop solo, then all laptops
  py bench/bench.py --solo <worker_id> --skip-e2e
  py bench/bench.py --configs solo                   # only the solo leg

For every configuration the same things are held constant: the frozen plan (same jobs, same prompts),
model IDs + digests + quantization, generation settings (from the dispatcher config), and warm-up:
before each measured batch every participating worker unloads its models (dropping Ollama's prompt/image
caches), reloads them on warm-up inputs that are not in the batch, and runs one calibration call.

Metrics
  correct pages / min   pages fully correct per the answer key / warm extraction wall time (first lease -> last result)
  accuracy              correct pages / pages in batch (denominators reported)
  model load            cold load per model after an explicit unload (reported separately; never inside warm time)
  peak RAM              whole-system RAM per physical laptop, sampled every 0.5 s by the worker during the measured batch
  retries / escalations job re-attempts (lost leases, errors), JSON retries, code escalations to the coordinator
  end-to-end            submission -> event brief (live cloud plan + code checks + cloud review + rechecks + brief),
                        same coordinator model and review policy (max rechecks, one round) in every leg;
                        the optional illustration job is off in benchmark runs
  output tokens / s     matched text batch on the same model: total generated tokens / batch wall time

The cluster leg needs two physical machines: with one active job per laptop, two worker processes on one laptop
cannot overlap, so a one-machine "cluster" would only repeat the solo leg. It is skipped (not simulated).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)
import score_run  # noqa: E402
from frankenstein.submit import QUESTION, QUESTIONS  # noqa: E402

TOK_PROMPTS = [f"In about 180 words, explain to a student club how to reuse an old {thing} for an event."
               for thing in ("laptop", "projector", "speaker", "router", "monitor", "printer", "tablet", "webcam",
                             "keyboard", "phone", "camera", "extension cord")]


class Bench:
    def __init__(self, a):
        self.a = a
        self.base = a.dispatcher.rstrip("/")
        self.log_lines = []

    def log(self, *m):
        line = time.strftime("%H:%M:%S") + " " + " ".join(str(x) for x in m)
        print(line, flush=True)
        self.log_lines.append(line)

    def get(self, path):
        from frankenstein.common import dispatcher_headers
        return json.load(urllib.request.urlopen(urllib.request.Request(self.base + path, headers=dispatcher_headers()), timeout=60))

    def post(self, path, body):
        from frankenstein.common import dispatcher_headers
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), headers=dispatcher_headers())
        return json.load(urllib.request.urlopen(req, timeout=60))

    # ---------------------------------------------------------------- helpers
    def workers(self):
        ws = [w for w in self.get("/api/state")["workers"] if w["status"] != "offline"]
        if not self.a.allow_simulated:
            ws = [w for w in ws if not w.get("simulated")]
        return ws

    def set_enabled(self, enabled_ids):
        for w in self.get("/api/state")["workers"]:
            self.post(f"/api/workers/{urllib.request.quote(w['worker_id'], safe='')}/enable",
                      {"enabled": w["worker_id"] in enabled_ids})

    def wait_batch(self, bid):
        while True:
            jobs = self.get(f"/api/batch/{bid}")["jobs"]
            if all(j["state"] in ("done", "failed") for j in jobs):
                return jobs
            time.sleep(1)

    def wait_run(self, rid):
        while True:
            run = self.get(f"/api/state?run={rid}")["run"]
            if run["status"] in ("done", "error"):
                return run
            time.sleep(1)

    def reset_warmup(self, wids):
        jobs = [{"kind": "reset_warmup", "capability": "any", "target_worker": w,
                 "payload": {"warmup_images": ["/packets/_warmup/warmup_a.png", "/packets/_warmup/warmup_b.png"]}}
                for w in wids]
        bid = self.post("/api/batch", {"jobs": jobs})["batch_id"]
        res = self.wait_batch(bid)
        out = {}
        for j in res:
            out[j["target_worker"]] = (j.get("result") or {}).get("output") or {"error": j.get("error")}
        self.log("reset + warm-up done:", json.dumps(out))
        return out

    def peak_ram(self, wids):
        """Peak whole-system RAM per physical machine since the last reset_warmup (from worker heartbeats)."""
        time.sleep(2.5)  # one more heartbeat
        out = {}
        for w in self.get("/api/state")["workers"]:
            if w["worker_id"] in wids and w.get("ram"):
                m = out.setdefault(w["machine_id"], {"host": w["hostname"], "peak_gb": 0, "total_gb": w["ram"]["total_gb"]})
                m["peak_gb"] = max(m["peak_gb"], w["ram"]["peak_gb"])
        return out

    @staticmethod
    def retries(run):
        jobs = [j for j in run["jobs"] if j["kind"] in ("extract", "recheck")]
        return {"job_reattempts": sum(max(0, j["attempts"] - 1) for j in jobs),
                "lost_or_error_attempts": sum(1 for j in jobs for h in j["history"] if h["outcome"] not in ("done", "running")),
                "json_retries": sum(j.get("json_retries") or 0 for j in jobs),
                "context_window_full": sum(1 for j in jobs if (j.get("ctx") or {}).get("full")),
                "model_reloads_in_batch": sum(1 for j in jobs if ((j.get("ollama") or {}).get("load_duration") or 0) > 5e8)}

    # ---------------------------------------------------------------- legs
    def frozen_plan(self):
        path = os.path.join(ROOT, "bench", f"frozen_plan_{self.a.packet}.json")
        if os.path.exists(path):
            return os.path.relpath(path, ROOT).replace("\\", "/")
        self.log("no frozen plan yet: asking the cloud coordinator for one (plan_only run)")
        rid = self.post("/api/runs", {"question": QUESTIONS.get(self.a.packet, QUESTION), "packet": self.a.packet, "options": {"mode": "plan_only"}})["run_id"]
        run = self.wait_run(rid)
        plan = run["plan"]
        calls = run["coordinator_calls"]
        plan["frozen_meta"] = {"from_run": rid, "frozen_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "coordinator": run["coordinator"],
                               "model": (calls[-1].get("meta") or {}).get("model") if calls else None}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(plan, f, indent=1)
        self.log(f"froze plan with {len(plan['jobs'])} jobs -> {path}")
        return os.path.relpath(path, ROOT).replace("\\", "/")

    def throughput(self, plan_file, key):
        rid = self.post("/api/runs", {"question": QUESTIONS.get(self.a.packet, QUESTION), "packet": self.a.packet,
                                      "options": {"plan_file": plan_file, "mode": "extract_only", "illustration": False}})["run_id"]
        run = self.wait_run(rid)
        T = run["timing"]
        wall = T["extract_end"] - T["first_lease"]
        sc = score_run.score_pages(run, key, only_units=(self.subset or {}).get("covers_units"))
        per_worker = {}
        for j in run["jobs"]:
            for h in j["history"]:
                if h["outcome"] == "done":
                    per_worker[h["worker"]] = per_worker.get(h["worker"], 0) + 1
        res = {"run_id": rid, "extract_wall_s": round(wall, 2), "pages_total": sc["pages_total"],
               "pages_correct": sc["pages_correct"], "accuracy": sc["page_accuracy"],
               "fields_correct": sc["fields_correct"], "fields_total": sc["fields_total"],
               "explicit_nulls_correct": sc["explicit_nulls_correct"], "explicit_nulls_total": sc["explicit_nulls_total"],
               "correct_pages_per_min": round(sc["pages_correct"] / wall * 60, 2),
               "all_pages_per_min": round(sc["pages_total"] / wall * 60, 2),
               "jobs_per_worker": per_worker, "overlap": run["overlap"],
               "retries": self.retries(run), "code_checks": run.get("checks_summary"),
               "failed_pages": [p["unit"] for p in sc["pages"] if not p["correct"]]}
        self.log("throughput:", json.dumps({k: v for k, v in res.items() if k != "failed_pages"}))
        return res

    def tokens(self):
        jobs = [{"kind": "tokbench", "capability": "text", "prompt": p,
                 "generation": {"num_predict": 256}} for p in TOK_PROMPTS[: self.a.tok_jobs]]
        bid = self.post("/api/batch", {"jobs": jobs})["batch_id"]
        res = self.wait_batch(bid)
        starts = [h["start"] for j in res for h in j["history"] if h["outcome"] == "done"]
        ends = [h["end"] for j in res for h in j["history"] if h["outcome"] == "done"]
        wall = max(ends) - min(starts)
        total = sum(((j.get("result") or {}).get("ollama") or {}).get("eval_count") or 0 for j in res)
        per = {}
        for j in res:
            o = (j.get("result") or {}).get("ollama") or {}
            w = j["history"][-1]["worker"]
            d = per.setdefault(w, {"jobs": 0, "tokens": 0, "eval_s": 0.0})
            d["jobs"] += 1; d["tokens"] += o.get("eval_count") or 0; d["eval_s"] += (o.get("eval_duration") or 0) / 1e9
        for d in per.values():
            d["generation_tok_per_s"] = round(d["tokens"] / d["eval_s"], 2) if d["eval_s"] else None
            d["eval_s"] = round(d["eval_s"], 2)
        out = {"jobs": len(res), "model": res[0]["model"], "total_generated_tokens": total, "batch_wall_s": round(wall, 2),
               "aggregate_tok_per_s": round(total / wall, 2), "per_worker": per}
        self.log("tokens:", json.dumps(out))
        return out

    def e2e(self, key):
        body = {"question": QUESTIONS.get(self.a.packet, QUESTION), "options": {"illustration": False}}
        if self.subset:  # the same text-only inputs in every leg
            import base64
            d = os.path.join(ROOT, "packets", self.a.packet)
            body["files"] = [{"name": f, "data_b64": base64.b64encode(open(os.path.join(d, f), "rb").read()).decode()}
                             for f in self.subset["files"]]
        else:
            body["packet"] = self.a.packet
        rid = self.post("/api/runs", body)["run_id"]
        run = self.wait_run(rid)
        T = run["timing"]
        g = lambda a, b: round(T[b] - T[a], 2) if T.get(a) and T.get(b) else None  # noqa: E731
        fin = score_run.score_final(run, key) if run.get("final") else {"passed": 0, "total": 0, "checks": []}
        only = (self.subset or {}).get("covers_units")
        pages = score_run.score_pages(run, key, only_units=only)
        after = score_run.score_pages(run, key, use_rechecks=True, only_units=only)
        out = {"run_id": rid, "status": run["status"], "error": run.get("error"), "end_to_end_s": g("submitted", "done"),
               "cloud_plan_s": g("plan_start", "plan_end"), "extraction_s": g("plan_end", "extract_end"),
               "cloud_review_s": g("review_start", "review_end"), "rechecks_s": g("recheck_start", "recheck_end"),
               "cloud_final_s": g("final_start", "final_end"), "rechecks": len(run["rechecks"]),
               "escalations": len(run.get("escalations") or []),
               "decisions": {o: sum(1 for e in run.get("escalations") or [] if (e.get("decision") or {}).get("outcome") == o)
                             for o in ("resolved", "open_decision")},
               "retries": self.retries(run),
               "first_pass_pages_correct": f"{pages['pages_correct']}/{pages['pages_total']}",
               "after_recheck_pages_correct": f"{after['pages_correct']}/{after['pages_total']}",
               "final_checks": f"{fin['passed']}/{fin['total']}",
               "final_checks_failed": [c["check"] for c in fin["checks"] if not c["pass"]],
               "validation_warnings": run.get("final_errors"), "overlap": run["overlap"]}
        self.log("e2e:", json.dumps(out))
        return out

    # ---------------------------------------------------------------- main
    def run(self):
        key = json.load(open(os.path.join(ROOT, "answer_keys", f"{self.a.packet}.json"), encoding="utf-8"))
        state = self.get("/api/state")
        ws = self.workers()
        if not ws:
            sys.exit("no online workers")
        plan_file = self.frozen_plan()
        plan = json.load(open(os.path.join(ROOT, plan_file), encoding="utf-8"))
        img_ext = (".png", ".jpg", ".jpeg", ".webp")
        needed = sorted({c for j in plan["jobs"]
                         for c in (["ocr", "text"] if j["unit_id"].lower().endswith(img_ext) else j["capabilities"])})
        capable = [w for w in ws if all(c in w["capabilities"] for c in needed)]
        self.log(f"batch needs capabilities {needed}; workers able to run all of it: {[w['worker_id'] for w in capable]}")
        self.subset = None
        if not capable and not self.a.solo:
            # No single device runs the whole mixed batch (e.g. OCR on one device, Qwen on another): benchmark the
            # largest shared subset the text devices can run alone, on the SAME inputs in both legs, and say so.
            keep = [j for j in plan["jobs"] if not j["unit_id"].lower().endswith(img_ext)]
            drop = [j["unit_id"] for j in plan["jobs"] if j["unit_id"].lower().endswith(img_ext)]
            plan = {**plan, "jobs": keep, "review": {**plan.get("review", {}),
                                                    "depends_on": [j["id"] for j in keep]}}
            plan_file = plan_file.replace(".json", "_subset_text.json")
            json.dump(plan, open(os.path.join(ROOT, plan_file), "w", encoding="utf-8"), indent=1)
            needed = sorted({c for j in keep for c in j["capabilities"]})
            capable = [w for w in ws if all(c in w["capabilities"] for c in needed)]
            files = sorted({u.split("#")[0] for u in (j["unit_id"] for j in keep)})
            self.subset = {"covers_units": [j["unit_id"] for j in keep], "excluded_units": drop, "files": files,
                           "reason": "no single device can run every capability the full batch needs "
                                     "(scanned pages need 'ocr' + 'text' on one device)"}
            self.log(f"SUBSET MODE: {len(keep)} text units from {files}; excluded {len(drop)} scanned pages")
        all_ids = [w["worker_id"] for w in ws]
        self.set_enabled(all_ids)
        calib = self.reset_warmup(all_ids)
        if self.a.solo:
            solo = self.a.solo
        else:
            def cost(w):
                c = calib.get(w["worker_id"], {})
                return sum((c.get(cap) or {}).get("calibration_wall_s") or 1e9 for cap in needed)
            if not capable:
                sys.exit("no single worker has every model the batch needs; cannot run the solo leg")
            solo = min(capable, key=cost)["worker_id"]
        if solo not in [w["worker_id"] for w in capable]:
            sys.exit(f"solo worker {solo} cannot run every model the batch needs ({needed})")
        machines = {w["machine_id"] for w in ws if not w.get("simulated")}
        # one worker process per physical machine takes part (one active job per laptop)
        per_machine = {}
        for w in ws:
            per_machine.setdefault(w["machine_id"], w["worker_id"])
        if solo in [w["worker_id"] for w in ws]:
            per_machine[next(w["machine_id"] for w in ws if w["worker_id"] == solo)] = solo
        all_ids = sorted(per_machine.values())
        cluster_label = ("REAL CLUSTER: " + str(len(machines)) + " physical machines" if len(machines) >= 2 else
                         "NOT RUN: only one physical machine is connected")
        self.log(f"solo worker (fastest by calibration): {solo}; cluster = {all_ids} -> {cluster_label}")
        setup = {
            "date": time.strftime("%Y-%m-%d %H:%M:%S"), "dispatcher": self.base, "packet": self.a.packet,
            "plan_file": plan_file, "plan_jobs": len(plan["jobs"]), "plan_meta": plan.get("frozen_meta"),
            "models": state["config"]["models"], "coordinator": state["config"]["coordinator"],
            "generation": "dispatcher config 'generation' (sent with every job): see frankenstein.config.json / common.DEFAULT_CONFIG",
            "warmup": "per leg: unload all required models (keep_alive=0), reload on 2 warm-up inputs outside the batch, 1 timed calibration call per model",
            "workers": [{k: w.get(k) for k in ("worker_id", "hostname", "machine_id", "machine", "ollama_version", "capabilities",
                                               "simulated", "label")} | {"models": [m for m in w["models"] if m["name"] in state["config"]["models"].values()]}
                        for w in ws],
            "calibration": calib, "solo_worker": solo, "cluster_workers": all_ids, "cluster_label": cluster_label,
            "num_ctx": state["config"].get("num_ctx"), "one_job_per_machine": state["config"].get("max_active_jobs_per_machine") == 1,
        }
        results = {}
        configs = [("solo", [solo]), ("cluster", all_ids)]
        if self.a.configs:
            configs = [c for c in configs if c[0] in self.a.configs]
        if len(all_ids) < 2:
            configs = [c for c in configs if c[0] == "solo"]
            self.log("only one physical machine online: skipping the cluster leg (it would repeat the solo leg)")
        try:
            for name, ids in configs:
                self.log(f"===== {name}: {ids}")
                self.set_enabled(ids)
                r = {"workers": ids}
                r["model_load"] = self.reset_warmup(ids)
                r["throughput"] = self.throughput(plan_file, key)
                r["throughput"]["peak_ram"] = self.peak_ram(ids)
                self.reset_warmup(ids)
                r["tokens"] = self.tokens()
                if not self.a.skip_e2e:
                    self.reset_warmup(ids)
                    r["e2e"] = self.e2e(key)
                    r["e2e"]["peak_ram"] = self.peak_ram(ids)
                results[name] = r
        finally:
            self.set_enabled(all_ids)
        if self.subset and "cluster" in [c[0] for c in configs] and not self.a.skip_e2e:
            self.log("===== cluster_full: the FULL mixed batch on the cluster (no solo counterpart exists)")
            self.set_enabled([w["worker_id"] for w in self.workers()])
            sub, self.subset = self.subset, None
            results["cluster_full"] = {"workers": [w["worker_id"] for w in self.workers()], "e2e": self.e2e(key)}
            self.subset = sub
            self.set_enabled([w["worker_id"] for w in self.workers()])
        setup["subset"] = self.subset
        out = {"setup": setup, "results": results}
        if "solo" in results and "cluster" in results:
            s, c = results["solo"], results["cluster"]
            out["speedup"] = {
                "correct_pages_per_min": round(c["throughput"]["correct_pages_per_min"] / s["throughput"]["correct_pages_per_min"], 3)
                if s["throughput"]["correct_pages_per_min"] else None,
                "aggregate_tok_per_s": round(c["tokens"]["aggregate_tok_per_s"] / s["tokens"]["aggregate_tok_per_s"], 3),
                "end_to_end": round(s["e2e"]["end_to_end_s"] / c["e2e"]["end_to_end_s"], 3) if "e2e" in s and "e2e" in c else None,
            }
        stamp = time.strftime("%Y%m%d-%H%M%S")
        os.makedirs(os.path.join(ROOT, "bench", "results"), exist_ok=True)
        jpath = os.path.join(ROOT, "bench", "results", f"{stamp}-{self.a.packet}.json")
        with open(jpath, "w", encoding="utf-8") as f:
            json.dump(out | {"log": self.log_lines}, f, indent=1)
        mpath = jpath[:-5] + ".md"
        with open(mpath, "w", encoding="utf-8") as f:
            f.write(report_md(out))
        self.log("wrote", jpath, "and", mpath)


def report_md(o: dict) -> str:
    s = o["setup"]
    L = [f"# Frankenstein benchmark - {s['date']}", "",
         f"**Cluster leg:** {s['cluster_label']}", "",
         *( [f"**SUBSET benchmark:** {s['subset']['reason']}. Solo and cluster both ran the same "
             f"{len(s['subset']['covers_units'])} text units from {', '.join(s['subset']['files'])}; excluded "
             f"{len(s['subset']['excluded_units'])} scanned pages ({', '.join(s['subset']['excluded_units'])}). "
             "The full mixed batch is reported separately as cluster_full (no solo counterpart).", ""]
            if s.get("subset") else [] ),
         "## Setup", "",
         f"- Packet: `{s['packet']}` ({s['plan_jobs']} jobs from frozen plan `{s['plan_file']}`)",
         f"- Models: text `{s['models']['text']}`, vision `{s['models']['image']}`; coordinator `{s['coordinator']}`",
         f"- Context window: {s.get('num_ctx', '?')} tokens; one active job per laptop: {s.get('one_job_per_machine', '?')}",
         f"- Warm-up: {s['warmup']}", f"- Generation settings: {s['generation']}", ""]
    L += ["| worker | host | machine id | hardware | Ollama | model digests / quant |", "|---|---|---|---|---|---|"]
    for w in s["workers"]:
        m = w["machine"] or {}
        L.append(f"| {w['worker_id']}{' (SIMULATED)' if w.get('simulated') else ''} | {w['hostname']} | {w['machine_id']} | "
                 f"{m.get('model') or ''}, {m.get('cpu')}, {m.get('ram_gb')} GB | {w['ollama_version']} | "
                 + ", ".join(f"{x['name']} {x.get('digest')} {x.get('quantization')}" for x in w["models"]) + " |")
    L += ["", f"Solo worker (fastest by calibration): `{s['solo_worker']}`", "", "## Results", "",
          "| metric | " + " | ".join(k if k != "cluster" or s["cluster_label"] == "REAL CLUSTER"
                                   else "cluster (SIMULATED: same machine)" for k in o["results"]) + " |",
          "|---|" + "---|" * len(o["results"])]
    R = o["results"]

    def row(label, fn):
        vals = []
        for k in R:
            try:
                vals.append(str(fn(R[k])))
            except (KeyError, TypeError):
                vals.append("-")
        L.append(f"| {label} | " + " | ".join(vals) + " |")
    row("correct pages / min", lambda r: r["throughput"]["correct_pages_per_min"])
    row("model load, cold (s)", lambda r: "; ".join(f"{w.split('-')[-1]}: " + ", ".join(
        f"{v['model']} " + (f"{v['ollama_load_s']} s" if v.get('ollama_load_s') is not None else "resident (loaded at device start)") for k, v in d.items() if not k.startswith("_") and isinstance(v, dict) and "model" in v)
        for w, d in r["model_load"].items()))
    row("warm extraction wall (s)", lambda r: r["throughput"]["extract_wall_s"])
    row("peak whole-system RAM (GB)", lambda r: "; ".join(f"{m['host']} {m['peak_gb']} / {m['total_gb']}"
                                                         for m in r["throughput"]["peak_ram"].values()))
    row("retries (re-attempts / JSON / ctx full / reloads)", lambda r: "{job_reattempts} / {json_retries} / {context_window_full} / {model_reloads_in_batch}".format(**r["throughput"]["retries"]))
    row("code checks failed / escalated", lambda r: f"{r['throughput']['code_checks']['checks_failed']}/{r['throughput']['code_checks']['checks_run']} failed; {r['throughput']['code_checks']['escalations']} escalations")
    row("page accuracy", lambda r: f"{r['throughput']['pages_correct']}/{r['throughput']['pages_total']} ({r['throughput']['accuracy']:.0%})")
    row("fields correct", lambda r: f"{r['throughput']['fields_correct']}/{r['throughput']['fields_total']}")
    row("explicit nulls correct", lambda r: f"{r['throughput']['explicit_nulls_correct']}/{r['throughput']['explicit_nulls_total']}")
    row("extraction wall (s)", lambda r: r["throughput"]["extract_wall_s"])
    row("all pages / min", lambda r: r["throughput"]["all_pages_per_min"])
    row("jobs per worker", lambda r: r["throughput"]["jobs_per_worker"])
    row("physical overlap (s)", lambda r: r["throughput"]["overlap"]["physical_overlap_s"])
    row("process overlap (s)", lambda r: r["throughput"]["overlap"]["process_overlap_s"])
    row("aggregate output tok/s (matched batch)", lambda r: f"{r['tokens']['aggregate_tok_per_s']} ({r['tokens']['total_generated_tokens']} tok / {r['tokens']['batch_wall_s']} s)")
    row("per-worker generation tok/s", lambda r: {w: d["generation_tok_per_s"] for w, d in r["tokens"]["per_worker"].items()})
    row("end-to-end (s)", lambda r: r["e2e"]["end_to_end_s"])
    row("  cloud plan / review / final (s)", lambda r: f"{r['e2e']['cloud_plan_s']} / {r['e2e']['cloud_review_s']} / {r['e2e']['cloud_final_s']}")
    row("  local extraction / rechecks (s)", lambda r: f"{r['e2e']['extraction_s']} / {r['e2e']['rechecks_s']}")
    row("  final-answer checks", lambda r: r["e2e"]["final_checks"])
    row("  escalations (resolved / open) · rechecks", lambda r: f"{r['e2e']['escalations']} ({r['e2e']['decisions']['resolved']} / {r['e2e']['decisions']['open_decision']}) · {r['e2e']['rechecks']}")
    row("  peak whole-system RAM, e2e (GB)", lambda r: "; ".join(f"{m['host']} {m['peak_gb']}" for m in r["e2e"]["peak_ram"].values()))
    if o.get("speedup"):
        L += ["", f"**Speedup (cluster vs solo):** {json.dumps(o['speedup'])}"]
    for k, r in R.items():
        if "throughput" in r:
            L += ["", f"Incorrect pages ({k}): {', '.join(r['throughput']['failed_pages']) or 'none'}"]
    return "\n".join(L) + "\n"


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--report":  # re-render a saved result: bench.py --report results/x.json
        o = json.load(open(sys.argv[2], encoding="utf-8"))
        open(sys.argv[2][:-5] + ".md", "w", encoding="utf-8").write(report_md(o))
        return
    ap = argparse.ArgumentParser()
    ap.add_argument("--dispatcher", default="http://127.0.0.1:8700")
    ap.add_argument("--packet", default="club")
    ap.add_argument("--solo", help="worker_id for the solo leg (default: fastest by calibration)")
    ap.add_argument("--configs", nargs="*", choices=["solo", "cluster"])
    ap.add_argument("--skip-e2e", action="store_true")
    ap.add_argument("--tok-jobs", type=int, default=12)
    ap.add_argument("--allow-simulated", action="store_true", help="include mock workers (results labelled SIMULATED)")
    Bench(ap.parse_args()).run()


if __name__ == "__main__":
    main()
