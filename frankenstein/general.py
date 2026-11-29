"""General mode: any question + any files -> Gemma plans tasks -> the cluster works -> Gemma combines and answers.

  frontend (question, prompt, files) -> Gemma (plan: tasks for capable devices) -> devices work in parallel
  (dependencies pass earlier outputs along) -> Gemma (combine) -> answer, with every task's device and output shown.

Task capabilities (what Gemma may plan) and the device capability that runs each:
  information  read / extract / answer from the files       -> "text"       Qwen2.5-1.5B-Instruct (Pi)
  writing      drafts, summaries, rewrites, announcements    -> "summarize"  LFM2.5-1.2B-Instruct (macbian)
  code         programs, scripts, formulas                    -> "code"       Qwen2.5-Coder-1.5B-Instruct
  reasoning    math, step-by-step logic, checking a result    -> "check"      LFM2.5-1.2B-Thinking
  image        one picture from a text prompt                 -> "illustrate" SD-Turbo
Scanned images are OCR'd automatically (PP-OCRv6) before any task reads them; MiniLM picks the most relevant
passages for tasks that do not name their files. Only capabilities with an online device are offered to Gemma.
"""
from __future__ import annotations

import json
import re

TASK_CAPS = {"information": "text", "writing": "summarize", "code": "code", "reasoning": "check", "image": "illustrate"}
CAP_HELP = {
    "information": "read the attached files (or general knowledge) and extract or answer facts; small model, keep it focused",
    "writing": "write or rewrite prose: emails, announcements, summaries, plans",
    "code": "write a program, script, spreadsheet formula or SQL",
    "reasoning": "math or step-by-step logic; checks a calculation",
    "image": "generate ONE picture; the instruction is the image prompt (visual description, no text in the image)",
}
SYSTEM_FOR = {
    "information": "You answer using only the source material given. Quote short phrases from it for every fact and "
                   "say which source (its id) each fact comes from. If the material does not contain the answer, say so.",
    "writing": "You are a clear, concise writer. Follow the instruction exactly and use the facts provided; do not invent facts.",
    "code": "You are a careful programmer. Reply with working code in one fenced block, then at most three lines of explanation.",
    "reasoning": "You solve the problem step by step and end with a line 'ANSWER: <result>'.",
}

STR_LIST = {"type": "array", "items": {"type": "string"}}
GENERAL_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "tasks": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"},
            "capability": {"type": "string", "enum": sorted(TASK_CAPS)},
            "instruction": {"type": "string"},
            "unit_ids": STR_LIST,
            "depends_on": STR_LIST},
            "required": ["id", "capability", "instruction", "unit_ids", "depends_on"]}},
        "combine": {"type": "string"},
    },
    "required": ["summary", "tasks", "combine"],
}
COMBINE_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "used_tasks": STR_LIST,
        "open_questions": STR_LIST,
    },
    "required": ["answer", "used_tasks", "open_questions"],
}


def plan_prompt(question: str, inventory: list[dict], caps: list[str]) -> str:
    inv = [{"unit_id": u["unit_id"], "kind": "scanned image (OCR first)" if u["kind"] == "image" else "text",
            "preview": (u.get("preview") or "")[:200]} for u in inventory]
    capl = "\n".join(f"- {c}: {CAP_HELP[c]}" for c in caps)
    return (f"USER REQUEST:\n{question}\n\nATTACHED FILES (one unit per page / message / image):\n"
            f"{json.dumps(inv, indent=1) if inv else '(none)'}\n\n"
            f"DEVICES AVAILABLE (capability: what its small model is good at):\n{capl}\n\n"
            "Plan how the cluster answers the request:\n"
            "- tasks: as FEW as needed (1-6). Each is done by ONE small model (1-1.5B parameters), so make each "
            "instruction short, specific and self-contained. Task ids t1, t2, ...\n"
            "- capability: only from the list above. Prefer independent tasks (they run in parallel on different devices).\n"
            "- unit_ids: FILE ids only (exact ids from the list above), or []. Never put a task id here.\n"
            "- depends_on: task ids whose OUTPUT this task needs as input (e.g. writing that uses facts found by an "
            "information task). No cycles.\n"
            "- combine: one sentence on how you will merge the results into the final answer.")


def validate_plan(obj: dict, inventory: list[dict], caps: list[str]):
    errs = []
    units = {u["unit_id"] for u in inventory}
    tasks = obj.get("tasks") or []
    if not tasks:
        errs.append("plan has no tasks")
    if len(tasks) > 8:
        errs.append("too many tasks (max 8)")
    ids = [t.get("id") for t in tasks]
    if len(ids) != len(set(ids)):
        errs.append("task ids are not unique")
    for t in tasks:  # auto-repair: a task id in unit_ids means "uses that task's output"
        moved = [u for u in t.get("unit_ids") or [] if u in ids and u not in units]
        if moved:
            t["unit_ids"] = [u for u in t["unit_ids"] if u not in moved]
            t["depends_on"] = list(dict.fromkeys(list(t.get("depends_on") or []) + moved))
            obj.setdefault("auto_repairs", []).append(f"{t.get('id')}: moved {moved} from unit_ids to depends_on")
    for t in tasks:
        tid = t.get("id")
        if t.get("capability") not in caps:
            errs.append(f"{tid}: capability {t.get('capability')!r} has no online device (use one of {caps})")
        bad = [u for u in t.get("unit_ids") or [] if u not in units]
        if bad:
            errs.append(f"{tid}: unknown unit_ids {bad}")
        for d in t.get("depends_on") or []:
            if d not in ids or d == tid:
                errs.append(f"{tid}: depends_on unknown task {d}")
        if not (t.get("instruction") or "").strip():
            errs.append(f"{tid}: empty instruction")
    graph = {t.get("id"): set(t.get("depends_on") or []) for t in tasks}
    state: dict = {}

    def dfs(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        c = any(dfs(m) for m in graph.get(n, ()) if m in graph)
        state[n] = 2
        return c
    if any(dfs(n) for n in graph):
        errs.append("dependency cycle")
    return errs, obj


def combine_prompt(question: str, plan: dict, results: dict) -> str:
    rows = []
    for t in plan["tasks"]:
        r = results.get(t["id"]) or {}
        if r.get("image_url"):
            out = f"[image generated by {r.get('device')}: shown to the user next to your answer]"
        elif r.get("error"):
            out = f"[task failed: {r['error'][:160]}]"
        else:
            out = (r.get("text") or "")[:2500]
        rows.append({"task": t["id"], "capability": t["capability"], "device": r.get("device"), "model": r.get("model"),
                     "instruction": t["instruction"], "output": out})
    return (f"USER REQUEST:\n{question}\n\nYOUR PLAN: {plan.get('summary', '')}\nCOMBINE: {plan.get('combine', '')}\n\n"
            f"RESULTS FROM THE CLUSTER (each task ran on the device named):\n{json.dumps(rows, indent=1)}\n\n"
            "Write the final answer for the user:\n"
            "- answer: complete and well organized (markdown allowed), covering EVERY part of the request. Use the task "
            "outputs; correct obvious mistakes of the small models instead of copying them; keep facts traceable by naming "
            "the FILE they came from (e.g. venue_rules.pdf). Never mention task ids like t1 or t2: the user never sees them.\n"
            "- Code: check each code output against the request. If it is wrong, incomplete or in the wrong language, "
            "write a correct version yourself in a ```python block and add one line saying you corrected the device's code.\n"
            "- Never leave a requested part out silently: if a task failed and you cannot do it yourself, say so.\n"
            "- used_tasks: the task ids whose output you used.\n"
            "- open_questions: anything the user still needs to decide or provide (may be empty).")


def validate_combine(obj: dict, plan: dict):
    ids = {t["id"] for t in plan["tasks"]}
    errs = []
    if not (obj.get("answer") or "").strip():
        errs.append("empty answer")
    bad = [x for x in obj.get("used_tasks") or [] if x not in ids]
    if bad:
        errs.append(f"used_tasks has unknown ids {bad}")
    code_tasks = [t["id"] for t in plan["tasks"] if t["capability"] == "code"]
    if code_tasks and "```" not in (obj.get("answer") or ""):
        errs.append(f"the request asked for code (task {', '.join(code_tasks)}) but the answer has no ``` code block: "
                    "include the complete working code (write it yourself if the device's output is not usable code)")
    return errs, obj


def task_prompt(task: dict, sources: list[tuple[str, str]], deps: list[tuple[str, dict]], max_chars: int = 6000) -> list:
    """Messages for one task on a small device model: instruction + source passages + outputs of earlier tasks."""
    cap = task["capability"]
    parts = [f"TASK: {task['instruction']}"]
    budget = max_chars
    if sources:
        parts.append("SOURCE MATERIAL:")
        for uid, text in sources:
            chunk = (text or "")[: max(300, budget // max(1, len(sources)))]
            parts.append(f"[{uid}]\n{chunk}")
            budget -= len(chunk)
    for tid, r in deps:
        if r.get("text"):
            parts.append(f"RESULT OF EARLIER TASK {tid}:\n{r['text'][:2500]}")
    return [{"role": "system", "content": SYSTEM_FOR.get(cap, "Follow the task.")},
            {"role": "user", "content": "\n\n".join(parts)}]


def clean_text(text: str) -> str:
    """Drop a reasoning model's <think> block from the visible output."""
    return re.sub(r"<think>.*?</think>", "", text or "", flags=re.S).strip()


# ------------------------------------------------------------------ offline rules (tests only, labelled)
def rules_plan(question: str, inventory: list[dict], caps: list[str]) -> dict:
    q = question.lower()
    tasks = []
    if "image" in caps and re.search(r"\b(image|picture|poster|draw|illustrat)", q):
        tasks.append({"id": f"t{len(tasks) + 1}", "capability": "image", "instruction": question[:200], "unit_ids": [],
                      "depends_on": []})
    if "code" in caps and re.search(r"\b(code|script|function|program|python|formula)", q):
        tasks.append({"id": f"t{len(tasks) + 1}", "capability": "code", "instruction": question[:300], "unit_ids": [],
                      "depends_on": []})
    if "information" in caps and inventory:
        tasks.append({"id": f"t{len(tasks) + 1}", "capability": "information",
                      "instruction": f"Extract the facts needed for: {question[:200]}",
                      "unit_ids": [u["unit_id"] for u in inventory[:6]], "depends_on": []})
    if "writing" in caps:
        tasks.append({"id": f"t{len(tasks) + 1}", "capability": "writing", "instruction": f"Answer: {question[:300]}",
                      "unit_ids": [], "depends_on": [t["id"] for t in tasks if t["capability"] == "information"]})
    if not tasks:
        tasks.append({"id": "t1", "capability": caps[0], "instruction": question[:300], "unit_ids": [], "depends_on": []})
    return {"summary": "offline-rules plan (test mode, not Gemma)", "tasks": tasks, "combine": "concatenate the outputs"}


def rules_combine(plan: dict, results: dict) -> dict:
    parts = []
    for t in plan["tasks"]:
        r = results.get(t["id"]) or {}
        body = "(image)" if r.get("image_url") else (r.get("text") or f"(failed: {r.get('error')})")
        parts.append(f"### {t['id']} · {t['capability']} on {r.get('device')}\n{body}")
    return {"answer": "OFFLINE-RULES COMBINE (test mode, not Gemma)\n\n" + "\n\n".join(parts),
            "used_tasks": [t["id"] for t in plan["tasks"]], "open_questions": []}
