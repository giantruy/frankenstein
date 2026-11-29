"""Cloud coordinator: plan -> review (bounded rechecks) -> final answer, each validated locally.

The coordinator never sees images; it sees the document inventory and the findings that the
local workers extracted, with the supporting quotes and the dispatcher's evidence checks.
"""
from __future__ import annotations

import json
import re

from .checks import REQUIRED_PER_UNIT
from .common import CATALOG, FIELD_TYPES, catalog_for_prompt, norm_time
from .providers import Provider, ProviderError

# ------------------------------------------------------------------ JSON schemas (provider-independent)
STR_LIST = {"type": "array", "items": {"type": "string"}}

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "jobs": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"},
            "unit_id": {"type": "string"},
            "task": {"type": "string"},
            "capabilities": {"type": "array", "items": {"type": "string", "enum": ["text", "image"]}},
            "output_schema": {"type": "object", "properties": {
                "name": {"type": "string"},
                "fields": STR_LIST,
                "custom_fields": {"type": "array", "items": {"type": "object", "properties": {
                    "name": {"type": "string"}, "type": {"type": "string", "enum": sorted(FIELD_TYPES)},
                    "description": {"type": "string"}}, "required": ["name", "type", "description"]}}},
                "required": ["name", "fields"]},
            "depends_on": STR_LIST},
            "required": ["id", "unit_id", "task", "capabilities", "output_schema", "depends_on"]}},
        "review": {"type": "object", "properties": {"depends_on": STR_LIST, "focus": {"type": "string"}},
                   "required": ["depends_on", "focus"]},
        "illustration_prompt": {"type": ["string", "null"]},
        "notes": {"type": "string"},
    },
    "required": ["jobs", "review"],
}

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "decisions": {"type": "array", "items": {"type": "object", "properties": {
            "escalation_id": {"type": "string"},
            "outcome": {"type": "string", "enum": ["resolved", "open_decision"]},
            "explanation": {"type": "string"},
            "use_finding_ids": STR_LIST,
            "organizer_question": {"type": ["string", "null"]}},
            "required": ["escalation_id", "outcome", "explanation", "use_finding_ids", "organizer_question"]}},
        "doubtful": {"type": "array", "items": {"type": "object", "properties": {
            "finding_id": {"type": "string"}, "reason": {"type": "string"}}, "required": ["finding_id", "reason"]}},
        "rechecks": {"type": "array", "items": {"type": "object", "properties": {
            "unit_id": {"type": "string"}, "fields": STR_LIST, "reason": {"type": "string"},
            "instruction": {"type": "string"}}, "required": ["unit_id", "fields", "reason", "instruction"]}},
        "notes": {"type": "string"},
    },
    "required": ["decisions", "doubtful", "rechecks"],
}

FINAL_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "key_facts": {"type": "array", "items": {"type": "object", "properties": {
            "fact": {"type": "string"}, "value": {"type": "string"}, "citations": STR_LIST},
            "required": ["fact", "value", "citations"]}},
        "schedule": {"type": "array", "items": {"type": "object", "properties": {
            "start": {"type": "string"}, "end": {"type": ["string", "null"]}, "activity": {"type": "string"},
            "owner": {"type": ["string", "null"]}, "citations": STR_LIST, "note": {"type": ["string", "null"]}},
            "required": ["start", "end", "activity", "owner", "citations", "note"]}},
        "conflicts": {"type": "array", "items": {"type": "object", "properties": {
            "topic": {"type": "string"}, "description": {"type": "string"},
            "sides": {"type": "array", "items": {"type": "object", "properties": {
                "claim": {"type": "string"}, "citations": STR_LIST}, "required": ["claim", "citations"]}},
            "how_schedule_handles_it": {"type": "string"}},
            "required": ["topic", "description", "sides", "how_schedule_handles_it"]}},
        "questions": {"type": "array", "items": {"type": "object", "properties": {
            "question": {"type": "string"}, "why": {"type": "string"}, "citations": STR_LIST},
            "required": ["question", "why", "citations"]}},
    },
    "required": ["summary", "key_facts", "schedule", "conflicts", "questions"],
}

SYSTEM = ("You are the coordinator of 'Frankenstein', a cluster of retired laptops and small devices that run small local "
          "models (a tiny OCR model for scanned pages, a 1.5B text model). The laptops do all document reading and code checks "
          "routine facts; you plan, judge the cases code cannot settle, and write the event brief. You never see images "
          "yourself. Be precise and terse. Return only the JSON object requested.")


class CoordinatorError(RuntimeError):
    pass


class Coordinator:
    def __init__(self, provider: Provider, cfg: dict, log):
        self.p = provider
        self.cfg = cfg
        self.log = log  # log(purpose, meta_dict)

    # -------------------------------------------------------------- helpers
    def _call(self, purpose: str, prompt: str, schema: dict, validate, max_repairs: int = 1, context: dict | None = None):
        errors: list[str] = []
        attempt_prompt = prompt
        for attempt in range(max_repairs + 1):
            rec = self.log(purpose, {"state": "running", "attempt": attempt + 1})
            try:
                if self.p.name in ("n8n-gemma", "llamacpp"):
                    obj, meta = self.p.complete_json(SYSTEM, attempt_prompt, schema, purpose=purpose, context=context)
                else:
                    obj, meta = self.p.complete_json(SYSTEM, attempt_prompt, schema)
            except (ProviderError, OSError, ValueError, TimeoutError) as e:
                rec.update(state="error", error=str(e)[:400])
                if attempt == max_repairs:
                    raise CoordinatorError(f"{purpose}: {e}")
                continue
            errors, fixed = validate(obj)
            nv = (meta or {}).get("n8n_validation") or {}
            errors = list(errors) + ["n8n: " + e for e in nv.get("errors") or []]
            rec.update(state="ok" if not errors else "invalid", meta=meta, errors=errors[:12])
            if not errors:
                return fixed, rec
            attempt_prompt = (prompt + "\n\nYOUR PREVIOUS ANSWER FAILED VALIDATION. Fix these problems and answer again:\n- "
                              + "\n- ".join(errors[:20]) + "\n\nPrevious answer:\n" + json.dumps(obj)[:6000])
        return fixed, rec  # best effort; remaining errors are surfaced by the caller

    # -------------------------------------------------------------- 1. plan
    def plan(self, question: str, inventory: list[dict]):
        if self.p.offline:
            plan = rules_plan(inventory)
            self.log("plan", {"state": "ok", "meta": {"provider": self.p.label(), "model": "rules"}})
            return plan, []
        inv = [{"unit_id": u["unit_id"], "kind": u["kind"], "preview": u["preview"]} for u in inventory]
        prompt = (
            f"ORGANIZER REQUEST:\n{question}\n\nDOCUMENT INVENTORY (each unit is one page or one short passage):\n"
            f"{json.dumps(inv, indent=1)}\n\nFIELD CATALOG (output schemas the workers know):\n{catalog_for_prompt()}\n\n"
            "Make an extraction plan. Rules:\n"
            "- One job per unit that could matter for the request (normally every unit). A job reads exactly one unit.\n"
            "- capabilities: ['text'] for every unit (scanned images are OCR'd on the OCR laptop first; the text model "
            "reads the OCR text).\n"
            "- output_schema.name: the matching catalog schema; fields: every structured field of that schema (you only see a "
            "preview, and an explicit null from the worker is useful information); free-text fields are optional. "
            "Add custom_fields only for facts the catalog lacks (snake_case, at most 2).\n"
            "- task: one short imperative sentence a 1.5B model can follow, specific to that unit.\n"
            "- Extraction jobs are independent: depends_on = []. Job ids: j1, j2, ...\n"
            "- review.depends_on lists every extraction job id; review.focus says what the reviewer must check.\n"
            "- illustration_prompt: one sentence describing a simple poster illustration for the event (no words, no real "
            "people), or null if the request has no event.")
        valid = lambda obj: validate_plan(obj, inventory)  # noqa: E731
        ctx = {"units": [{"unit_id": u["unit_id"], "kind": u["kind"]} for u in inventory],
               "capabilities": ["text"], "schemas": sorted(CATALOG)}
        plan, rec = self._call("plan", prompt, PLAN_SCHEMA, valid, context=ctx)
        return plan, rec.get("errors") or []

    # -------------------------------------------------------------- 2. review (escalations only)
    def review(self, question: str, escalations: list[dict], candidates: list[dict], findings: list[dict],
               units: dict, failures: list[dict], max_rechecks: int, planned: dict | None = None):
        """Only what code could not settle reaches the cloud: each escalation arrives with the worker outputs
        and the ORIGINAL excerpts of every source involved, so the coordinator judges the documents, not the model."""
        if self.p.offline:
            rv = rules_review(escalations, candidates, max_rechecks)
            self.log("review", {"state": "ok", "meta": {"provider": self.p.label(), "model": "rules"}})
            return rv
        fmap = {f["id"]: f for f in findings}
        esc_rows = []
        for e in escalations:
            esc_rows.append({"escalation_id": e["id"], "type": e["type"], "topic": e["topic"], "why_escalated": e["reason"],
                             "worker_outputs": [_finding_row(fmap[x]) for x in e["finding_ids"] if x in fmap],
                             "original_excerpts": {u: (units.get(u) or {}).get("text", "")[:1500] for u in e["units"]},
                             # MiniLM retrieval: other passages in the batch most related to this escalation
                             "related_passages": {r["unit_id"]: (units.get(r["unit_id"]) or {}).get("text", "")[:600]
                                                  for r in e.get("retrieved") or []}})
        cand_rows = [{**c, "worker_output": _finding_row(fmap[c["finding_id"]]),
                      "original_excerpt": ((units.get(c["unit_id"]) or {}).get("text") or "(scanned image)")[:1200]}
                     for c in candidates if c["finding_id"] in fmap]
        prompt = (
            f"ORGANIZER REQUEST:\n{question}\n\n"
            "Local code already accepted every routine finding whose quote was found in its source and that passed its "
            "checks (dates, clock times, totals). You only see what code could not settle.\n\n"
            f"ESCALATIONS (each with the worker outputs and the original source excerpts):\n{json.dumps(esc_rows, indent=0)}\n\n"
            f"RECHECK CANDIDATES (weak evidence, or a blank required field):\n{json.dumps(cand_rows, indent=0)}\n\n"
            f"FAILED JOBS (no findings; a recheck re-runs them): {json.dumps(failures)}\n\n"
            "Decide, reading the ORIGINAL excerpts, not just the worker outputs:\n"
            "- decisions: exactly one per escalation. outcome 'resolved' only when the documents themselves settle it "
            "(e.g. a later email explicitly replaces an earlier proposal; the worker misread and the excerpt shows the "
            "right value): use_finding_ids = the finding(s) to rely on, explanation = why. outcome 'open_decision' when the "
            "evidence leaves it open (two official documents disagree and neither says it replaces the other; a document "
            "states an impossible date or a wrong total): use_finding_ids = the findings on every side, "
            "organizer_question = what the organizer must decide or confirm. Never settle an open case by guessing.\n"
            "- doubtful: findings whose value is not supported by their original excerpt.\n"
            f"- rechecks: at most {max_rechecks} focused re-reads by a local worker, only where a re-read could change the "
            "answer (a candidate above, a failed job, or one side of an escalation that looks misread). Each names one "
            "unit_id, the field names to re-read, the reason, and a one-sentence instruction for a small model.")
        valid = lambda obj: validate_review(obj, findings, max_rechecks, planned, escalations)  # noqa: E731
        rv, rec = self._call("review", prompt, REVIEW_SCHEMA, valid)
        return rv

    # -------------------------------------------------------------- 3. final answer
    def finalize(self, question: str, findings: list[dict], escalations: list[dict], missing: list[dict],
                 recheck_notes: list[dict], units: dict):
        rules = derive_rules(findings)
        if self.p.offline:
            final = rules_final(findings, escalations, missing, rules)
            errs, final = validate_final(final, findings, units, rules, escalations, missing)
            self.log("final", {"state": "ok" if not errs else "invalid", "errors": errs,
                               "meta": {"provider": self.p.label(), "model": "rules"}})
            return final, errs
        rows = [_finding_row(f, brief=True) for f in findings
                if f.get("status") not in ("superseded", "doubtful") and (f.get("value_norm") is not None
                                                                         or f["field"] in REQUIRED_PER_UNIT)]
        esc = [{k: e.get(k) for k in ("id", "type", "topic", "reason", "finding_ids", "decision")} for e in escalations]
        summaries = {u: s["summary"]["text"] for u, s in units.items() if (s.get("summary") or {}).get("text")}
        prompt = (
            f"ORGANIZER REQUEST:\n{question}\n\nFINDINGS (accepted by code or review; cite them by id):\n"
            f"{json.dumps(rows, indent=0)}\n\n"
            f"ESCALATIONS and the review decisions:\n{json.dumps(esc, indent=0)}\n\n"
            f"MISSING REQUIRED INFORMATION (found by code):\n{json.dumps(missing)}\n\n"
            f"RECHECK OUTCOMES:\n{json.dumps(recheck_notes)}\n\n"
            + (f"ONE-LINE SUMMARIES of each source (context only; cite findings, not summaries):\n{json.dumps(summaries)}\n\n"
               if summaries else "") +
            f"HARD CONSTRAINTS derived from the venue findings: {json.dumps(rules)}\n\n"
            "Write the organizer's event brief:\n"
            "- key_facts: at most 8 facts the organizer needs (date, venue/room, access and end times, budget totals, "
            "headcount limits), each citing its findings. For a fact under an open decision, give both values.\n"
            "- schedule: a proposed run of show in time order (start/end as HH:MM 24h). It must obey the hard "
            "constraints (no activity, including setup, before the earliest start; nothing ends after the latest end). "
            "Every item cites the findings that justify it. Name a volunteer as owner only when their known "
            "availability covers the slot.\n"
            "- conflicts: every open_decision escalation that involves two or more sources, with each side as a "
            "separate claim citing its findings, and how the proposed schedule handles it. At most 6, most important first.\n"
            "- questions: every other open decision (e.g. an impossible date or a wrong total, citing that finding), "
            "every missing required item (citing its finding when it has one), and anything else the organizer must "
            "confirm. At most 8, most important first.\n"
            "- Cite only finding ids from the lists above. Do not invent facts that no finding supports.")
        valid = lambda obj: validate_final(obj, findings, units, rules, escalations, missing)  # noqa: E731
        final, rec = self._call("final", prompt, FINAL_SCHEMA, valid)
        errs = rec.get("errors") or []
        if errs:  # still invalid after a repair round: strip what cannot be cited, keep the warnings visible
            errs, final = validate_final(final, findings, units, rules, escalations, missing, strip=True)
        return final, errs


# ------------------------------------------------------------------ validation
CHECK_INPUTS = {"line_item_amounts"}  # free-text fields a code check needs (the totals calculator)


def validate_plan(obj: dict, inventory: list[dict]):
    errs = []
    units = {u["unit_id"]: u for u in inventory}
    jobs = obj.get("jobs") or []
    if not jobs:
        errs.append("plan has no jobs")
    ids = [j.get("id") for j in jobs]
    if len(ids) != len(set(ids)):
        errs.append("job ids are not unique")
    seen_units = set()
    for j in jobs:
        jid = j.get("id")
        u = units.get(j.get("unit_id"))
        if not u:
            errs.append(f"{jid}: unit_id {j.get('unit_id')!r} is not in the inventory")
            continue
        seen_units.add(u["unit_id"])
        caps = j.get("capabilities") or []
        need = "text"  # scanned images are OCR'd first, then read as text
        if caps != [need]:
            errs.append(f"{jid}: capabilities must be ['{need}'] for {u['kind']} unit {u['unit_id']}")
        sch = j.get("output_schema") or {}
        base = CATALOG.get(sch.get("name"))
        fields = sch.get("fields") or []
        if base is None and not sch.get("custom_fields"):
            errs.append(f"{jid}: output_schema.name {sch.get('name')!r} is not in the catalog and has no custom_fields")
        if base is not None:
            bad = [f for f in fields if f not in base["fields"]]
            if bad:
                errs.append(f"{jid}: fields {bad} are not in catalog schema {sch['name']}")
            # The coordinator only saw a short preview; only the worker reads the whole unit. So every structured
            # catalog field is always extracted (an explicit null is information too). Free-text fields stay optional.
            must = [f for f, (t, _) in base["fields"].items() if (t != "text" or f in CHECK_INPUTS) and f not in fields]
            if must:
                sch["fields"] = [f for f in base["fields"] if f in fields or f in must]
                fields = sch["fields"]
                obj.setdefault("auto_repairs", []).append(f"{jid}: added structured fields {must}")
            if base["capability"] != need:
                errs.append(f"{jid}: schema {sch['name']} is for {base['capability']} units")
        for cf in sch.get("custom_fields") or []:
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", cf.get("name", "")):
                errs.append(f"{jid}: custom field name {cf.get('name')!r} is not snake_case")
        if len(fields) + len(sch.get("custom_fields") or []) == 0:
            errs.append(f"{jid}: no fields requested")
        if len(fields) + len(sch.get("custom_fields") or []) > 8:
            errs.append(f"{jid}: more than 8 fields; small workers need short schemas")
        for d in j.get("depends_on") or []:
            if d not in ids:
                errs.append(f"{jid}: depends_on unknown job {d}")
        if not (j.get("task") or "").strip():
            errs.append(f"{jid}: empty task")
    # cycle check
    graph = {j.get("id"): set(j.get("depends_on") or []) for j in jobs}
    state: dict = {}

    def dfs(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        cyc = any(dfs(m) for m in graph.get(n, ()) if m in graph)
        state[n] = 2
        return cyc
    if any(dfs(n) for n in graph):
        errs.append("dependency cycle")
    rv = obj.setdefault("review", {"depends_on": [], "focus": ""})
    missing = [i for i in ids if i not in rv.get("depends_on", [])]
    if missing:  # auto-repair: review must wait for every extraction job
        rv["depends_on"] = list(rv.get("depends_on", [])) + missing
        obj.setdefault("auto_repairs", []).append(f"review.depends_on extended with {missing}")
    # The whole batch is read: a unit the coordinator skipped from its preview gets a catalog job anyway.
    uncovered = [u for u in units if u not in seen_units]
    n = len(jobs)
    for uid in uncovered:
        sch = guess_schema(units[uid])
        n += 1
        while f"j{n}" in ids:
            n += 1
        jobs.append({"id": f"j{n}", "unit_id": uid, "task": f"Extract the {sch.replace('_', ' ')} fields from this unit.",
                     "capabilities": [CATALOG[sch]["capability"]],
                     "output_schema": {"name": sch, "fields": list(CATALOG[sch]["fields"])}, "depends_on": []})
        ids.append(f"j{n}")
        obj["review"]["depends_on"].append(f"j{n}")
    if uncovered:
        obj["jobs"] = jobs
        obj.setdefault("auto_repairs", []).append(f"added jobs for units the plan skipped: {uncovered}")
    return errs, obj


def validate_review(obj: dict, findings: list[dict], max_rechecks: int, planned: dict | None = None,
                    escalations: list[dict] | None = None):
    errs = []
    fids = {f["id"] for f in findings}
    unit_fields: dict[str, set] = {u: set(fs) for u, fs in (planned or {}).items()}
    for f in findings:
        unit_fields.setdefault(f["unit_id"], set()).add(f["field"])
    emap = {e["id"]: e for e in escalations or []}
    seen = set()
    for d in obj.get("decisions") or []:
        e = emap.get(d.get("escalation_id"))
        if not e:
            errs.append(f"decision for unknown escalation {d.get('escalation_id')}")
            continue
        seen.add(e["id"])
        bad = [x for x in d.get("use_finding_ids") or [] if x not in fids]
        if bad:
            errs.append(f"decision {e['id']} cites unknown findings {bad}")
        if not d.get("use_finding_ids"):
            errs.append(f"decision {e['id']} must cite the findings it relies on")
        if d.get("outcome") == "open_decision" and not (d.get("organizer_question") or "").strip():
            errs.append(f"decision {e['id']} is open but has no organizer_question")
    for eid in emap:
        if eid not in seen:
            errs.append(f"escalation {eid} has no decision")
    for d in obj.get("doubtful") or []:
        if d.get("finding_id") not in fids:
            errs.append(f"doubtful cites unknown finding {d.get('finding_id')}")
    for r in obj.get("rechecks") or []:
        if r.get("unit_id") not in unit_fields:
            errs.append(f"recheck unit {r.get('unit_id')} is not a planned unit")
        else:
            bad = [x for x in r.get("fields") or [] if x not in unit_fields[r["unit_id"]]]
            if bad or not r.get("fields"):
                errs.append(f"recheck on {r['unit_id']} names fields {bad or '[]'} that this unit's job did not extract")
    if len(obj.get("rechecks") or []) > max_rechecks:
        obj["rechecks"] = obj["rechecks"][:max_rechecks]
        obj.setdefault("auto_repairs", []).append(f"rechecks truncated to {max_rechecks}")
    return errs, obj


def derive_rules(findings: list[dict]) -> dict:
    """Hard venue constraints from accepted findings (deterministic, used to validate the final schedule)."""
    def pick(field, fn):
        vals = [(f["value_norm"], f["id"]) for f in findings
                if f["field"] == field and f.get("status") in ("accepted", "rechecked", "confirmed") and f.get("value_norm")
                and norm_time(f["value_norm"]) and f.get("evidence", {}).get("status") in ("verified", "fuzzy")]
        return fn(vals) if vals else None
    rules = {}
    a = pick("venue_access_start", max)
    if a:
        rules["earliest_start"] = {"time": a[0], "finding": a[1]}
    t = pick("teardown_deadline", min)
    if t:
        rules["latest_end"] = {"time": t[0], "finding": t[1]}
    g = pick("guest_exit_deadline", min)
    if g:
        rules["guests_out_by"] = {"time": g[0], "finding": g[1]}
    return rules


def validate_final(obj: dict, findings: list[dict], units: dict, rules: dict, escalations: list[dict] | None = None,
                   missing: list[dict] | None = None, strip: bool = False):
    errs = []
    fmap = {f["id"]: f for f in findings}

    def check_cites(where, cites, need_one=True):
        good = [c for c in cites or [] if c in fmap and fmap[c]["unit_id"] in units]
        bad = [c for c in cites or [] if c not in good]
        if bad:
            errs.append(f"{where}: unknown or unopenable citations {bad}")
        if need_one and not good:
            errs.append(f"{where}: needs at least one valid citation")
        return good

    for i, s in enumerate(obj.get("schedule") or []):
        where = f"schedule[{i}] '{s.get('activity')}'"
        good = check_cites(where, s.get("citations"))
        st, en = norm_time(s.get("start")), norm_time(s.get("end")) if s.get("end") else None
        if not st:
            errs.append(f"{where}: start {s.get('start')!r} is not a time")
        if rules.get("earliest_start") and st and st < rules["earliest_start"]["time"]:
            errs.append(f"{where}: starts {st}, before venue access {rules['earliest_start']['time']} "
                        f"({rules['earliest_start']['finding']})")
        if rules.get("latest_end") and en and en > rules["latest_end"]["time"]:
            errs.append(f"{where}: ends {en}, after teardown deadline {rules['latest_end']['time']}")
        if strip:
            s["citations"] = good
    for i, c in enumerate(obj.get("conflicts") or []):
        sides = c.get("sides") or []
        if len(sides) < 2:
            errs.append(f"conflicts[{i}] '{c.get('topic')}': must show both sides")
        for k, sd in enumerate(sides):
            good = check_cites(f"conflicts[{i}].sides[{k}]", sd.get("citations"))
            if strip:
                sd["citations"] = good
    for i, q in enumerate(obj.get("questions") or []):
        good = check_cites(f"questions[{i}]", q.get("citations"), need_one=False)
        if strip:
            q["citations"] = good
    for i, k in enumerate(obj.get("key_facts") or []):
        good = check_cites(f"key_facts[{i}] '{k.get('fact')}'", k.get("citations"))
        if strip:
            k["citations"] = good
    # every open decision and every missing required item must reach the organizer, with its evidence
    cited = {x for cf in obj.get("conflicts") or [] for sd in cf.get("sides") or [] for x in sd.get("citations") or []}
    cited |= {c for q in obj.get("questions") or [] for c in q.get("citations") or []}
    for e in escalations or []:
        if (e.get("decision") or {}).get("outcome", "open_decision") == "open_decision" \
                and not set(e["finding_ids"]) & cited:
            errs.append(f"open decision {e['id']} ({e['topic']}) is not in conflicts or questions; cite one of {e['finding_ids']}")
    for m in missing or []:
        if m.get("finding_id") and m["finding_id"] not in cited:
            errs.append(f"missing {m['field']} in {m['unit_id']} is not raised as a question citing {m['finding_id']}")
    return errs, obj


def _finding_row(f: dict, brief: bool = False) -> dict:
    row = {"id": f["id"], "unit": f["unit_id"], "field": f["field"], "value": f.get("value"),
           "value_norm": f.get("value_norm"), "quote": f.get("quote")}
    if brief:
        return row
    return row | {"evidence": f.get("evidence", {}).get("status"), "value_in_quote": f.get("value_in_quote"),
                  "failed_checks": [c["detail"] for c in f.get("checks") or [] if c["ok"] is False],
                  "kind": f.get("kind"), "status": f.get("status")}


# ------------------------------------------------------------------ offline rules (test mode, NOT a cloud model)
def guess_schema(u) -> str:
    """Catalog schema from the unit's kind and file name (offline plans, and units a cloud plan skipped)."""
    uid = u["unit_id"].lower()
    if u["kind"] == "image":
        return "volunteer_form"
    if "#m" in uid:
        return "email_message"
    for key, sch in (("budget", "budget_page"), ("volunteer", "volunteer_signup"), ("signup", "volunteer_signup"),
                     ("notice", "event_notice"), ("flyer", "event_notice"), ("newsletter", "event_notice")):
        if key in uid:
            return sch
    return "venue_page"


def rules_plan(inventory):
    jobs = []
    for i, u in enumerate(inventory, start=1):
        sch = guess_schema(u)
        jobs.append({"id": f"j{i}", "unit_id": u["unit_id"], "task": f"Extract the {sch.replace('_', ' ')} fields.",
                     "capabilities": [CATALOG[sch]["capability"]],
                     "output_schema": {"name": sch, "fields": list(CATALOG[sch]["fields"].keys())}, "depends_on": []})
    return {"jobs": jobs, "review": {"depends_on": [j["id"] for j in jobs], "focus": "escalations"},
            "illustration_prompt": "A simple poster illustration of students at an evening club event.",
            "notes": "offline-rules plan (test mode)"}


def rules_review(escalations, candidates, max_rechecks):
    """TEST MODE ONLY (not a cloud model): every escalation stays open for the organizer."""
    decisions = [{"escalation_id": e["id"], "outcome": "open_decision",
                  "explanation": "offline-rules test mode: left for the organizer", "use_finding_ids": e["finding_ids"],
                  "organizer_question": f"Decide: {e['topic']} ({e['reason']})"} for e in escalations]
    rechecks = []
    for c in candidates:
        if len(rechecks) < max_rechecks and not any(r["unit_id"] == c["unit_id"] for r in rechecks):
            rechecks.append({"unit_id": c["unit_id"], "fields": [c["field"]], "reason": c["reason"],
                             "instruction": f"Re-read the {c['field'].replace('_', ' ')} carefully."})
    return {"decisions": decisions, "doubtful": [], "rechecks": rechecks, "notes": "offline-rules review (test mode)"}


def rules_final(findings, escalations, missing, rules):
    sched = []
    acc = [f for f in findings if f["field"] == "venue_access_start" and f.get("value_norm")]
    if acc and rules.get("earliest_start"):
        sched.append({"start": rules["earliest_start"]["time"], "end": None, "activity": "Setup (venue access)",
                      "owner": None, "citations": [rules["earliest_start"]["finding"]], "note": None})
    conflicts, questions = [], []
    for e in escalations:
        if len(e["units"]) >= 2:
            conflicts.append({"topic": e["topic"], "description": e["reason"],
                              "sides": [{"claim": x, "citations": [x]} for x in e["finding_ids"]],
                              "how_schedule_handles_it": "schedule follows the most restrictive venue rule"})
        else:
            questions.append({"question": f"Decide: {e['topic']}", "why": e["reason"], "citations": e["finding_ids"]})
    names = {f["unit_id"]: f["value"] for f in findings if f["field"] == "volunteer_name" and f.get("value")}
    for m in missing:
        who = names.get(m["unit_id"]) or m["unit_id"]
        questions.append({"question": f"Confirm {m['field'].replace('_', ' ')} for {who}", "why": m["description"],
                          "citations": [m["finding_id"]] if m.get("finding_id") else []})
    return {"summary": "offline-rules answer (test mode, not a cloud model)", "key_facts": [], "schedule": sched,
            "conflicts": conflicts, "questions": questions}
