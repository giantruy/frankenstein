"""Score a finished run against an answer key (scoring only; the live workflow never reads answer_keys/).

  py tools/score_run.py runs/<run_id>/run.json answer_keys/demo.json

A page (unit) is CORRECT when every scored field for that unit is correct:
  - expected null  -> the worker returned an explicit null
  - expected value -> normalised value matches (times as HH:MM, names/roles case-insensitive, integers exact)
                      AND the source reference holds: a supporting quote exists; for text units the dispatcher
                      verified the quote in the source and the quote contains the value.
Pages whose job failed, or whose plan omitted a scored field, count as incorrect.
"""
from __future__ import annotations

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from frankenstein.common import all_times, norm_time  # noqa: E402


def canon(s):
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def field_ok(f: dict | None, exp, kind: str) -> tuple[bool, str]:
    if f is None:
        return False, "no finding (job failed or field not planned)"
    got = f.get("value_norm")
    if exp is None:
        return (got is None, "ok" if got is None else f"expected null, got {got!r}")
    if got is None:
        return False, f"expected {exp!r}, got null"
    t = f.get("type")
    if t == "time":
        good = norm_time(got) == exp
    elif t == "integer":
        good = str(got) == str(exp)
    else:
        g, e = canon(got), canon(exp)
        good = g == e or (e in g and len(g) <= len(e) + 25)
    if not good:
        return False, f"expected {exp!r}, got {got!r}"
    if not f.get("quote"):
        return False, "value right but no supporting quote"
    if kind == "text" or f.get("evidence", {}).get("against") == "ocr":
        if f.get("evidence", {}).get("status") not in ("verified", "fuzzy"):
            return False, f"quote not found in source ({f.get('evidence', {}).get('status')})"
        if f.get("value_in_quote") is False:
            return False, "quote does not contain the value"
    return True, "ok"


def score_pages(run: dict, key: dict, use_rechecks: bool = False, only_units: list | None = None) -> dict:
    findings = run["findings"]
    jobs = {j["unit_id"]: j for j in run["jobs"] if j["kind"] == "extract"}
    rechecks = [j for j in run["jobs"] if j["kind"] == "recheck"]
    pages, fields_total, fields_ok, nulls_total, nulls_ok = [], 0, 0, 0, 0
    for unit_id, spec in key["units"].items():
        if only_units is not None and unit_id not in only_units:
            continue
        j = jobs.get(unit_id)
        kind = run["units"].get(unit_id, {}).get("kind", "text")
        scored = key["scored_fields"][spec["schema"]]
        detail = {}
        for fname in scored:
            exp = spec["fields"][fname]
            f = findings.get(f"{j['short']}.{fname}") if j else None
            if use_rechecks:
                for r in rechecks:
                    if r["unit_id"] == unit_id and f"{r['short']}.{fname}" in findings:
                        f = findings[f"{r['short']}.{fname}"]
            ok, why = field_ok(f, exp, kind)
            detail[fname] = why
            fields_total += 1; fields_ok += ok
            if exp is None:
                nulls_total += 1; nulls_ok += ok
        correct = all(v == "ok" for v in detail.values())
        pages.append({"unit": unit_id, "correct": correct, "fields": detail,
                      "worker": (j or {}).get("worker"), "job_state": (j or {}).get("state")})
    n_ok = sum(p["correct"] for p in pages)
    return {"pages_correct": n_ok, "pages_total": len(pages), "page_accuracy": round(n_ok / len(pages), 4),
            "fields_correct": fields_ok, "fields_total": fields_total,
            "explicit_nulls_correct": nulls_ok, "explicit_nulls_total": nulls_total, "pages": pages}


def score_final(run: dict, key: dict) -> dict:
    fin = run.get("final") or {}
    fx = key.get("final_expectations") or {}
    findings = run["findings"]
    unit_of = lambda fid: (findings.get(fid) or {}).get("unit_id")  # noqa: E731
    checks = []
    for c in fx.get("conflicts", []):
        hit = False
        for got in fin.get("conflicts", []):
            units = {unit_of(x) for sd in got.get("sides", []) for x in sd.get("citations", [])}
            text = " ".join([got.get("description", "")] + [sd.get("claim", "") for sd in got.get("sides", [])])
            times = set(all_times(text))
            if all(u in units for u in c["must_cite_units"]) and all(t in times for t in c["must_mention_times"]):
                hit = True
        checks.append({"check": f"conflict:{c['id']}", "pass": hit, "description": c["description"]})
    for r in fx.get("schedule_rules", []):
        if "earliest_start" in r:
            bad = [s for s in fin.get("schedule", []) if (norm_time(s.get("start")) or "99") < r["earliest_start"]]
            checks.append({"check": f"schedule:{r['id']}", "pass": not bad and bool(fin.get("schedule")),
                           "description": r["description"], "violations": [s.get("activity") for s in bad]})
    for q in fx.get("questions", []):
        hit = False
        for got in fin.get("questions", []):
            text = (got.get("question", "") + " " + got.get("why", "")).lower()
            units = {unit_of(x) for x in got.get("citations", [])}
            ok = all(w.lower() in text for w in q.get("must_mention", []))
            if q.get("must_mention_any"):
                ok = ok and any(w.lower() in text for w in q["must_mention_any"])
            if q.get("must_cite_units"):
                ok = ok and all(u in units for u in q["must_cite_units"])
            hit = hit or ok
        checks.append({"check": f"question:{q['id']}", "pass": hit, "description": q["description"]})
    # flags: an open decision raised anywhere in the brief (conflicts or questions), citing the right source
    raised = [(" ".join([c.get("topic", ""), c.get("description", "")] + [sd.get("claim", "") for sd in c.get("sides", [])]),
               {x for sd in c.get("sides", []) for x in sd.get("citations", [])}) for c in fin.get("conflicts", [])]
    raised += [(q.get("question", "") + " " + q.get("why", ""), set(q.get("citations", []))) for q in fin.get("questions", [])]
    for fl in fx.get("flags", []):
        hit = any(any(w.lower() in text.lower() for w in fl["must_mention_any"])
                  and all(u in {unit_of(x) for x in cites} for u in fl.get("must_cite_units", []))
                  for text, cites in raised)
        checks.append({"check": f"flag:{fl['id']}", "pass": hit, "description": fl["description"]})
    all_cites = [x for s in fin.get("schedule", []) for x in s.get("citations", [])]
    checks.append({"check": "schedule:every_item_cited", "pass": all(s.get("citations") for s in fin.get("schedule", []))
                   and bool(fin.get("schedule"))})
    checks.append({"check": "citations:all_resolve", "pass": all(x in findings for x in all_cites)})
    return {"passed": sum(c["pass"] for c in checks), "total": len(checks), "checks": checks}


def main():
    run = json.load(open(sys.argv[1], encoding="utf-8"))
    key = json.load(open(sys.argv[2], encoding="utf-8"))
    first = score_pages(run, key)
    after = score_pages(run, key, use_rechecks=True)
    print(f"first-pass pages correct: {first['pages_correct']}/{first['pages_total']} "
          f"({first['page_accuracy']:.0%}); fields {first['fields_correct']}/{first['fields_total']}; "
          f"explicit nulls {first['explicit_nulls_correct']}/{first['explicit_nulls_total']}")
    print(f"after rechecks:           {after['pages_correct']}/{after['pages_total']} ({after['page_accuracy']:.0%})")
    for p in first["pages"]:
        if not p["correct"]:
            print("  x", p["unit"], {k: v for k, v in p["fields"].items() if v != "ok"})
    if run.get("final"):
        fs = score_final(run, key)
        print(f"final answer checks: {fs['passed']}/{fs['total']}")
        for c in fs["checks"]:
            print("  ", "PASS" if c["pass"] else "FAIL", c["check"], c.get("violations") or "")


if __name__ == "__main__":
    main()
