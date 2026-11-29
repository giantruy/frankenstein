"""Deterministic code checks for routine facts, and the escalation policy.

Routine facts are checked by code, not by a model:
  calendar_date   the date exists (rejects February 30)          weekday     a stated weekday matches the date
  clock_time      a time field holds a real clock time            totals      line items add up to the stated total
  quote_in_source the supporting quote appears in the source      value_in_quote  the quote contains the value
  time_reused     one time from one quote is not given for several different activities

Only results that need judgment go to the cloud coordinator (escalations): sources that disagree, or a
document that fails a check (an impossible date, a wrong total). Weak evidence and blank required fields
become recheck candidates for a local worker instead. The policy is code, so it is identical in every run.
"""
from __future__ import annotations

import calendar
import re

from .common import norm_time

MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_abbr) if m}
MONTHS["sept"] = 9
WEEKDAYS = {d.lower()[:3]: i for i, d in enumerate(calendar.day_abbr)}
_MON = r"(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec)[a-z]*\.?"
_WD = r"(?:(?P<wd>mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
_DATE_RES = [
    re.compile(r"\b" + _WD + r"\b" + _MON + r"\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(?P<y>\d{4}))?\b", re.I),
    re.compile(r"\b" + _WD + r"(?P<d>\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"(?:,?\s+(?P<y>\d{4}))?\b", re.I),
    re.compile(r"\b(?P<y>\d{4})-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b"),
]
_MONEY = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?|(?<![\d.,$])(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})(?![\d])")

# A missing value the organizer must hear about: per unit (each sign-up needs times) or per batch (somebody must state it).
REQUIRED_PER_UNIT = {"availability_start", "availability_end"}
REQUIRED_PER_BATCH = {"venue_access_start", "event_date"}
EVIDENCE_OK = ("verified", "fuzzy", "image")


# ------------------------------------------------------------------ parsers
def find_dates(text: str) -> list[dict]:
    found = []
    for rx in _DATE_RES:
        for m in rx.finditer(text or ""):
            g = m.groupdict()
            month = MONTHS[g["mon"].lower()[:3]] if g.get("mon") else int(g["m"])
            found.append((m.start(), m.end(), _date(m.group(0), g.get("y"), month, int(g["d"]), g.get("wd"))))
    found.sort(key=lambda x: (x[0], -x[1]))
    out, last_end = [], -1
    for a, b, d in found:  # drop overlapping matches (keep the longest, earliest)
        if a >= last_end:
            out.append(d); last_end = b
    return out


def parse_date(s: str) -> dict | None:
    ds = find_dates(s)
    return ds[0] if ds else None


def _date(raw, y, month, day, wd) -> dict:
    year = int(y) if y else None
    iso = f"{year:04d}-{month:02d}-{day:02d}" if year else f"--{month:02d}-{day:02d}"
    d = {"raw": raw.strip(), "year": year, "month": month, "day": day, "weekday_stated": wd, "iso": iso}
    if not 1 <= month <= 12:
        d.update(valid=False, detail=f"month {month} does not exist")
        return d
    last = calendar.monthrange(year or 2000, month)[1]  # 2000 is a leap year: without a year, Feb 29 is allowed
    if not 1 <= day <= last:
        d.update(valid=False, detail=f"{calendar.month_name[month]} has {last} days{' in ' + str(year) if year else ''}; "
                                     f"{calendar.month_name[month]} {day} does not exist")
        return d
    d.update(valid=True, detail="real calendar date" + ("" if year else " (no year given)"))
    if wd and year:
        actual = calendar.weekday(year, month, day)
        d["weekday_actual"] = calendar.day_name[actual]
        d["weekday_ok"] = WEEKDAYS[wd.lower()[:3]] == actual
    return d


def parse_money(s: str) -> list[float]:
    out = []
    for m in _MONEY.finditer(s or ""):
        whole, cents = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        out.append(round(int(whole.replace(",", "")) + (int(cents.ljust(2, "0")) / 100 if cents else 0), 2))
    return out


# ------------------------------------------------------------------ per-finding checks
def finding_checks(f: dict) -> list[dict]:
    """Checks on one finding. Each: {check, ok, detail}. ok=None means not applicable."""
    out = []
    v, vn, t = f.get("value"), f.get("value_norm"), f.get("type")
    ev = (f.get("evidence") or {}).get("status")
    if vn is None:
        return out
    if ev not in ("image",):
        out.append({"check": "quote_in_source", "ok": ev in ("verified", "fuzzy"),
                    "detail": f"quote {ev} in the source text"})
        if f.get("value_in_quote") is not None and t != "text":  # lists (line items) are checked item by item instead
            out.append({"check": "value_in_quote", "ok": bool(f["value_in_quote"]),
                        "detail": "the quote contains the value" if f["value_in_quote"] else "the quote does not contain the value"})
    if t == "time":
        ok = norm_time(v) is not None
        out.append({"check": "clock_time", "ok": ok, "detail": f"{v!r} is {'a' if ok else 'not a'} clock time"})
    elif t == "date":
        d = parse_date(str(v))
        if not d:
            out.append({"check": "calendar_date", "ok": False, "detail": f"{v!r} is not a recognisable date"})
        else:
            out.append({"check": "calendar_date", "ok": d["valid"], "detail": f"{d['raw']}: {d['detail']}"})
            if d.get("weekday_ok") is not None:
                out.append({"check": "weekday", "ok": d["weekday_ok"],
                            "detail": f"{calendar.month_name[d['month']]} {d['day']}, {d['year']} is a {d['weekday_actual']}"})
    elif t == "integer":
        ok = bool(re.fullmatch(r"\d+", str(vn)))
        out.append({"check": "integer", "ok": ok, "detail": f"{v!r} is {'a' if ok else 'not a'} whole number"})
    elif t == "money":
        ok = bool(parse_money(str(v)) or re.fullmatch(r"\d+(\.\d+)?", str(vn)))
        out.append({"check": "money", "ok": ok, "detail": f"{v!r} is {'an' if ok else 'not an'} amount"})
    return out


def unit_checks(fs: dict[str, dict], unit_text: str | None) -> dict[str, list[dict]]:
    """Checks across the fields of one job (calculator). Returns {field: [checks]} to attach."""
    out: dict[str, list[dict]] = {}
    # one clock time from one quote assigned to several different activities: a small-model copy error
    by_val: dict[tuple, list[str]] = {}
    for name, f in fs.items():
        if f.get("type") == "time" and f.get("value_norm") and f.get("quote"):
            by_val.setdefault((f["value_norm"], f["quote"].strip().lower()), []).append(name)
    for (val, _), names in by_val.items():
        if len(names) >= 2:
            for n in names:
                out.setdefault(n, []).append({"check": "time_reused", "ok": False,
                                              "detail": f"the same time {val} from the same quote was given for {', '.join(names)}"})
    items, total = fs.get("line_item_amounts"), fs.get("stated_total")
    if items and total and items.get("value") and total.get("value_norm") is not None:
        amounts = parse_money(str(items["value"]))
        try:
            stated = float(total["value_norm"])
        except ValueError:
            stated = None
        if amounts and stated is not None:
            s = round(sum(amounts), 2)
            missing = [a for a in amounts if unit_text is not None and f"{a:,.2f}" not in unit_text and f"{a:.2f}" not in unit_text]
            ok = abs(s - stated) < 0.005
            detail = (f"line items {' + '.join(f'{a:.2f}' for a in amounts)} = {s:.2f}; stated total {stated:.2f}"
                      + ("" if ok else f" (off by {s - stated:+.2f})"))
            out["stated_total"] = [{"check": "totals", "ok": ok, "detail": detail, "items_sum": s}]
            if missing:
                out["line_item_amounts"] = [{"check": "items_in_source", "ok": False,
                                             "detail": f"amounts not found on the page: {missing}"}]
    return out


def failed(f: dict, names=None) -> list[dict]:
    return [c for c in f.get("checks") or [] if c["ok"] is False and (names is None or c["check"] in names)]


# ------------------------------------------------------------------ escalation policy
DOC_CHECKS = ("calendar_date", "weekday", "totals")          # the document itself may be wrong -> judgment
WORKER_CHECKS = ("quote_in_source", "value_in_quote", "clock_time", "integer", "money", "items_in_source", "time_reused")  # re-read

COMPARE_ACROSS_SOURCES = {  # field -> label; values from different units must agree
    "venue_access_start": "venue access time", "guest_exit_deadline": "guest exit deadline",
    "teardown_deadline": "teardown deadline", "amplified_sound_end": "amplified sound end",
    "max_occupancy": "maximum occupancy", "event_date": "event date",
}
THREAD_FIELDS = {"setup_start_time": "setup time", "doors_open_time": "doors-open time",
                 "catering_arrival_time": "catering arrival", "event_end_time": "event end time"}


def current_findings(findings) -> dict[tuple, dict]:
    """One live finding per (unit, field): rechecks replace superseded originals; doubtful values are left out."""
    cur: dict[tuple, dict] = {}
    for f in findings:
        if f.get("status") in ("superseded", "doubtful"):
            continue
        k = (f["unit_id"], f["field"])
        if k not in cur or f.get("kind") == "recheck":
            cur[k] = f
    return cur


def _usable(f):
    return f.get("value_norm") is not None and (f.get("evidence") or {}).get("status") in EVIDENCE_OK \
        and not failed(f, WORKER_CHECKS)


def _order(u: str):
    m = re.search(r"#[a-z](\d+)$", u or "")
    return (re.sub(r"#.*", "", u or ""), int(m.group(1)) if m else 0)


def find_escalations(findings) -> list[dict]:
    cur = [f for f in current_findings(findings).values()]
    cur.sort(key=lambda f: (_order(f["unit_id"]), f["field"]))
    esc: list[dict] = []

    def add(kind, topic, reason, fs):
        esc.append({"id": f"e{len(esc) + 1}", "type": kind, "topic": topic, "reason": reason,
                    "finding_ids": [f["id"] for f in fs], "units": sorted({f["unit_id"] for f in fs}, key=_order)})

    # 1. a document fails a code check (impossible date, wrong weekday, wrong total)
    for f in cur:
        if f.get("value_norm") is None or not (f.get("evidence") or {}).get("status") in EVIDENCE_OK:
            continue
        for c in failed(f, DOC_CHECKS):
            add("check_failed", f"{c['check'].replace('_', ' ')} check failed", f"{f['unit_id']} {f['field']}: {c['detail']}", [f])
    # 2. different sources state different values for the same fact
    for field, label in COMPARE_ACROSS_SOURCES.items():
        fs = [f for f in cur if f["field"] == field and _usable(f) and not failed(f, ("calendar_date",))]
        vals = {}
        for f in fs:
            vals.setdefault(f["value_norm"], []).append(f)
        if len(vals) >= 2:
            parts = "; ".join(f"{', '.join(x['unit_id'] for x in v)} say {k}" for k, v in vals.items())
            add("sources_disagree", f"sources disagree on the {label}", f"{parts}", [x for v in vals.values() for x in v])
    # 3. an email proposes something the venue does not allow
    access = [f for f in cur if f["field"] == "venue_access_start" and _usable(f) and norm_time(f["value_norm"])]
    for field, label in (("setup_start_time", "setup"), ("catering_arrival_time", "catering arrival")):
        for f in cur:
            if f["field"] != field or not _usable(f) or not norm_time(f["value_norm"]):
                continue
            later = [a for a in access if f["value_norm"] < a["value_norm"]]
            if later:
                add("venue_rule", f"{label} before venue access",
                    f"{f['unit_id']} has {label} at {f['value_norm']}, but "
                    + "; ".join(f"{a['unit_id']} says access begins {a['value_norm']}" for a in later), [f] + later)
    # 4. the email thread changed its mind (which message is the decision?)
    for field, label in THREAD_FIELDS.items():
        fs = [f for f in cur if f["field"] == field and _usable(f) and "#m" in f["unit_id"]]
        if len({f["value_norm"] for f in fs}) >= 2:
            add("sources_disagree", f"emails disagree on the {label}",
                "; ".join(f"{f['unit_id']} says {f['value_norm']}" for f in fs), fs)
    return esc


def recheck_candidates(findings) -> list[dict]:
    """Findings a local re-read could fix: weak evidence, or a blank required field to confirm."""
    out = []
    for f in current_findings(findings).values():
        bad = failed(f, WORKER_CHECKS)
        if f.get("value_norm") is not None and bad:
            out.append({"finding_id": f["id"], "unit_id": f["unit_id"], "field": f["field"],
                        "reason": "; ".join(c["detail"] for c in bad)})
        elif f.get("value_norm") is None and f["field"] in REQUIRED_PER_UNIT:
            out.append({"finding_id": f["id"], "unit_id": f["unit_id"], "field": f["field"],
                        "reason": "required field is blank: confirm it really is blank"})
    out.sort(key=lambda c: (_order(c["unit_id"]), c["field"]))
    return out


def missing_required(findings, planned_fields: dict[str, list[str]]) -> list[dict]:
    cur = current_findings(findings)
    out = []
    for (unit, field), f in sorted(cur.items(), key=lambda kv: (_order(kv[0][0]), kv[0][1])):
        if field in REQUIRED_PER_UNIT and f.get("value_norm") is None:
            out.append({"unit_id": unit, "field": field, "finding_id": f["id"], "description": f"{field} is blank in {unit}"})
    for field in REQUIRED_PER_BATCH:
        units = [u for u, fs in planned_fields.items() if field in fs]
        if units and not any(f["field"] == field and f.get("value_norm") is not None for f in cur.values()):
            out.append({"unit_id": None, "field": field, "finding_id": None,
                        "description": f"no document in the batch states the {field.replace('_', ' ')}"})
    return out
