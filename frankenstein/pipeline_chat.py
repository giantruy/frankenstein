"""Chat mode (general mode): Gemma plans tasks for the devices, the devices work in parallel, Gemma answers.
Also the chats themselves: conversation records, the history Gemma sees, files carried between turns.
"""
from __future__ import annotations

import base64
import os
import re
import time
import uuid

from . import storage
from .common import now
from .coordinator import CoordinatorError
from .jobqueue import TERMINAL
from .storage import atomic_write_json

CHAT_TURNS = 6           # earlier turns Gemma sees (newest first are kept)

CHAT_ANSWER_CHARS = 1500  # per earlier answer, so the history fits Gemma's context

CHAT_MAX_FILES = 12       # files carried over from earlier turns of the chat


class ChatPipelineMixin:
    """Part of Hub (frankenstein/dispatcher.py); uses the Hub's shared state (self.lock, self.jobs, self.runs, ...)."""

    # ------------------------------------------------------------ general mode
    def _store_task_result(self, run: dict, j: dict, body: dict, wid: str):
        from .general import clean_text
        res = {"device": wid, "model": body.get("model_reported"), "seconds": round(body.get("wall_s") or 0, 1),
               "sources": j.get("sources") or ((j.get("payload") or {}).get("task") or {}).get("unit_ids"),
               "gen_tps": ((body.get("ollama") or {}).get("gen_tps"))}
        img = body.pop("image_b64", None)
        if img:
            d = os.path.join(storage.RUNS_DIR, run["id"], "img")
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
        # no device online is fine: Gemma can still answer by itself (it is offered no capabilities to plan)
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
                # nothing runnable left: Gemma answers by itself (combine), rather than the run failing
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

    def _save_chat(self, chat: dict):
        atomic_write_json(os.path.join(storage.CHATS_DIR, f"{chat['id']}.json"), chat)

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
            src = os.path.join(storage.RUNS_DIR, os.path.basename(rid), "sources")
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
                os.remove(os.path.join(storage.CHATS_DIR, f"{chat_id}.json"))
            except OSError:
                pass
        return bool(chat)
