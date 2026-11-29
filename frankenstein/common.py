"""Shared helpers: config, field catalog, normalisation, evidence checks."""
from __future__ import annotations

import difflib
import json
import os
import re
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def dispatcher_headers() -> dict:
    """Headers for machine clients of the dispatcher API (workers, bench, submit). Once the web UI has a login, the API
    needs the dispatcher key: FRANK_DISPATCHER_KEY / FRANK_N8N_WEBHOOK_KEY, or secrets/dispatcher-webhook.key here."""
    key = os.environ.get("FRANK_DISPATCHER_KEY") or os.environ.get("FRANK_N8N_WEBHOOK_KEY") or ""
    p = os.path.join(ROOT, "secrets", "dispatcher-webhook.key")
    if not key and os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            key = f.read().strip()
    return {"Content-Type": "application/json", **({"X-Frankenstein-Key": key} if key else {})}

DEFAULT_CONFIG = {
    "dispatcher": {"host": "0.0.0.0", "port": 8700, "heartbeat_timeout_s": 20, "max_attempts": 3,
                   "job_timeout_s": 900, "recheck_prefers_other_worker_s": 6,
                   # one active inference job per physical laptop (4 GB machines cannot run two at once);
                   # 0 = no limit (only for experiments, never for the benchmark)
                   "max_active_jobs_per_machine": 1,
                   # per-kind lease deadlines (s): a job still running past its deadline is re-queued (or failed)
                   "deadlines_s": {"extract": 180, "recheck": 300, "ocr": 60, "summarize": 120, "embed": 60,
                                   "illustrate": 300, "code": 240, "tokbench": 300, "reset_warmup": 600,
                                   "task": 420}},
    "models": {"text": "qwen2.5:1.5b-instruct", "image": "qwen3-vl:2b-instruct"},
    "generation": {"temperature": 0, "seed": 42, "num_ctx": 2048, "num_predict": 1024, "keep_alive": "24h"},
    # per-capability overrides: scanned images cost ~1,300-1,500 prompt tokens, so vision jobs need a bigger window
    "generation_by_capability": {"image": {"num_ctx": 4096}},
    "coordinator": {"provider": "claude-cli", "model": "sonnet", "timeout_s": 300,
                    "max_rechecks": 3, "max_recheck_rounds": 1},
    # optional illustration job: never blocks the document batch
    "illustration": {"enabled": True},
    # scanned pages: OCR first (PP-OCRv6 tiny on ONNX Runtime, on the laptop(s) that pass the OCR preflight),
    # then the text model reads the OCR text. Replaces the 2B vision model.
    "ocr": {"det": "PP-OCRv6_tiny_det", "rec": "PP-OCRv6_tiny_rec", "label": "PP-OCRv6_tiny (ONNX Runtime)"},
    # scanned pages: OCR first (PP-OCRv6 tiny on ONNX Runtime, on the laptop(s) that pass the OCR preflight),
    # then the text model reads the OCR text. Replaces the 2B vision model.
    "ocr": {"det": "PP-OCRv6_tiny_det", "rec": "PP-OCRv6_tiny_rec", "label": "PP-OCRv6_tiny (ONNX Runtime)"},
}


def load_config(path: str | None = None) -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    path = path or os.environ.get("FRANK_CONFIG") or os.path.join(ROOT, "frankenstein.config.json")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            user = json.load(f)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    env = os.environ
    if env.get("FRANK_COORD_PROVIDER"):
        cfg["coordinator"]["provider"] = env["FRANK_COORD_PROVIDER"]
    if env.get("FRANK_COORD_MODEL"):
        cfg["coordinator"]["model"] = env["FRANK_COORD_MODEL"]
    if env.get("FRANK_TEXT_MODEL"):
        cfg["models"]["text"] = env["FRANK_TEXT_MODEL"]
    if env.get("FRANK_IMAGE_MODEL"):
        cfg["models"]["image"] = env["FRANK_IMAGE_MODEL"]
    return cfg


def now() -> float:
    return time.time()


# ------------------------------------------------------------------ field catalog
# Workers copy values *as written*; the dispatcher normalises them (times -> HH:MM 24h).
CATALOG: dict[str, dict] = {
    "email_message": {
        "capability": "text",
        "description": "One message from an email thread",
        "fields": {
            "sender": ("string", "Name of the person who wrote this message (from its From: line)."),
            "setup_start_time": ("time", "Time THIS message proposes for setup / load-in to start."),
            "doors_open_time": ("time", "Time THIS message says doors open for guests."),
            "catering_arrival_time": ("time", "Time THIS message says catering or food arrives."),
            "event_end_time": ("time", "Time THIS message says the event or program ends or wraps."),
            "program_items": ("text", "Other activities this message schedules, each with its time as written in the message."),
            "open_issue": ("text", "Anything this message says is uncertain, unconfirmed or still needed."),
        },
    },
    "venue_page": {
        "capability": "text",
        "description": "One page of a venue rental agreement or rules document",
        "fields": {
            "venue_access_start": ("time", "Earliest time the renter may enter / access the room."),
            "guest_exit_deadline": ("time", "Time by which all guests must leave."),
            "teardown_deadline": ("time", "Time by which renter teardown / cleanup must be complete."),
            "amplified_sound_end": ("time", "Time amplified sound must end."),
            "max_occupancy": ("integer", "Maximum number of people allowed in the room."),
            "other_rules": ("text", "Other rules on this page that affect scheduling or staffing (short)."),
        },
    },
    "volunteer_form": {
        "capability": "text",
        "description": "One scanned, handwritten volunteer availability form (read through OCR first)",
        "fields": {
            "volunteer_name": ("string", "The handwritten name on the Name line."),
            "volunteer_role": ("string", "The handwritten preferred role."),
            "availability_start": ("time", "The handwritten 'Available from' time. null if that line is blank."),
            "availability_end": ("time", "The handwritten 'Available until' time. null if that line is blank."),
        },
    },
}
CATALOG.update({
    "event_notice": {
        "capability": "text",
        "description": "One event announcement, poster draft or newsletter item",
        "fields": {
            "event_name": ("string", "Name of the event this notice announces."),
            "event_date": ("date", "Date of the event exactly as written (weekday, month, day, year)."),
            "doors_open_time": ("time", "Time this notice says doors open or the event starts."),
            "room": ("string", "Room or location this notice gives for the event."),
        },
    },
    "budget_page": {
        "capability": "text",
        "description": "One page of a club budget or expense list",
        "fields": {
            "line_item_amounts": ("text", "Every line-item dollar amount on this page, as written, separated by semicolons. "
                                          "Do not include the total."),
            "stated_total": ("money", "The total this page states."),
        },
    },
    "volunteer_signup": {
        "capability": "text",
        "description": "One typed volunteer sign-up entry",
        "fields": {
            "volunteer_name": ("string", "The volunteer's name."),
            "volunteer_role": ("string", "The role the volunteer signed up for."),
            "availability_start": ("time", "The 'Available from' time. null if it is blank."),
            "availability_end": ("time", "The 'Available until' time. null if it is blank."),
        },
    },
})
FIELD_TYPES = {"string", "time", "integer", "text", "date", "money"}


def catalog_for_prompt() -> str:
    lines = []
    for name, sch in CATALOG.items():
        lines.append(f"- {name} (capability: {sch['capability']}; {sch['description']}):")
        for f, (t, d) in sch["fields"].items():
            lines.append(f"    {f} [{t}]: {d}")
    return "\n".join(lines)


def resolve_schema(output_schema: dict) -> dict:
    """Turn a plan's output_schema ({name, fields:[names], custom_fields:[...]}) into concrete fields."""
    name = output_schema.get("name", "custom")
    base = CATALOG.get(name, {"fields": {}})
    fields = []
    for fname in output_schema.get("fields") or list(base["fields"].keys()):
        if fname in base["fields"]:
            t, d = base["fields"][fname]
            fields.append({"name": fname, "type": t, "description": d})
    for cf in output_schema.get("custom_fields") or []:
        fields.append({"name": cf["name"], "type": cf.get("type", "text"), "description": cf.get("description", "")})
    return {"name": name, "fields": fields}


# ------------------------------------------------------------------ normalisation
NULLISH = {"", "null", "none", "n/a", "na", "not specified", "not stated", "not provided", "unknown",
           "blank", "empty", "not mentioned", "not given", "-", "--", "nil", "not available", "(blank)"}

_TIME_RE = re.compile(r"(?<![\d:])(\d{1,2})(?::(\d{2}))?\s*(a\.?\s?m\.?|p\.?\s?m\.?|am|pm)?(?![\d])", re.I)


def is_nullish(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip().lower().strip(".") in NULLISH)


def norm_time(v) -> str | None:
    """'4 p.m.' -> '16:00', '16:30' -> '16:30'. Returns None if no time found."""
    if is_nullish(v):
        return None
    s = str(v).strip().lower()
    for m in _TIME_RE.finditer(s):
        h = int(m.group(1)); mi = int(m.group(2) or 0); ap = (m.group(3) or "").replace(".", "").replace(" ", "")
        if not m.group(2) and not ap:
            continue  # a bare number is not a time
        if h > 23 or mi > 59:
            continue
        if ap.startswith("p") and h != 12:
            h += 12
        elif ap.startswith("a") and h == 12:
            h = 0
        return f"{h:02d}:{mi:02d}"
    return None


def all_times(text: str) -> list[str]:
    out = []
    for m in _TIME_RE.finditer(text or ""):
        if not m.group(2) and not m.group(3):
            continue
        t = norm_time(m.group(0))
        if t:
            out.append(t)
    return out


def norm_value(v, ftype: str):
    if is_nullish(v):
        return None
    if ftype == "time":
        return norm_time(v) or str(v).strip()
    if ftype == "date":
        from .checks import parse_date
        d = parse_date(str(v))
        return d["iso"] if d else str(v).strip()
    if ftype == "money":
        from .checks import parse_money
        amts = parse_money(str(v))
        return f"{amts[0]:.2f}" if amts else str(v).strip()
    if ftype == "integer":
        m = re.search(r"\d+", str(v))
        return m.group(0) if m else str(v).strip()
    return re.sub(r"\s+", " ", str(v)).strip()


def _canon(s: str) -> str:
    s = (s or "").lower().replace("’", "'").replace("–", "-").replace("—", "-")
    s = re.sub(r"[^a-z0-9:@.'\- ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def verify_quote(quote: str | None, source_text: str) -> dict:
    """Is the supporting quote really in the source? Exact (normalised) or fuzzy window match."""
    if not quote or not source_text:
        return {"status": "missing" if not quote else "no_source_text", "score": 0.0}
    q, src = _canon(quote), _canon(source_text)
    if not q:
        return {"status": "missing", "score": 0.0}
    if q in src:
        i = src.index(q)
        return {"status": "verified", "score": 1.0, "match": source_text and _locate(quote, source_text)}
    best, best_i = 0.0, 0
    n = len(q)
    step = max(1, n // 8)
    for i in range(0, max(1, len(src) - n + 1), step):
        r = difflib.SequenceMatcher(None, q, src[i:i + n]).ratio()
        if r > best:
            best, best_i = r, i
    status = "verified" if best >= 0.9 else ("fuzzy" if best >= 0.75 else "not_found")
    if status != "not_found":
        # A near-match must not hide a changed number ("4:00" quoted where the source says "5:00").
        window = src[max(0, best_i - 8):best_i + n + 8]
        if not set(re.findall(r"\d+", q)) <= set(re.findall(r"\d+", window)):
            return {"status": "altered", "score": round(best, 3), "match": None,
                    "detail": "the quote's numbers differ from the source"}
    return {"status": status, "score": round(best, 3), "match": _locate(quote, source_text) if status != "not_found" else None}


def _locate(quote: str, text: str):
    """Return [start, end] char offsets of the best match of quote in text (for highlighting)."""
    ql = quote.strip().lower()
    tl = text.lower()
    i = tl.find(ql)
    if i >= 0:
        return [i, i + len(ql)]
    sm = difflib.SequenceMatcher(None, tl, ql, autojunk=False)
    m = sm.find_longest_match(0, len(tl), 0, len(ql))
    if m.size >= 6:
        start = max(0, m.a - m.b)
        return [start, min(len(text), start + len(ql))]
    return None


def value_supported(value_norm, ftype: str, quote: str | None) -> bool | None:
    """Does the quote actually contain the extracted value?"""
    if value_norm is None or not quote:
        return None
    if ftype == "time":
        return value_norm in all_times(quote)
    if ftype == "integer":
        return str(value_norm) in re.findall(r"\d+", quote)
    if ftype == "date":
        from .checks import find_dates
        return value_norm in [d["iso"] for d in find_dates(quote)]
    if ftype == "money":
        from .checks import parse_money
        return value_norm in [f"{a:.2f}" for a in parse_money(quote)]
    toks = [t for t in _canon(str(value_norm)).split() if len(t) > 2]
    qc = _canon(quote)
    return all(t in qc for t in toks) if toks else None


def ocr_locate(ocr: dict, value, quote) -> list | None:
    """The OCR box (0-1000 scale) that holds a value: a box containing the value, else the best match to the quote."""
    lines = (ocr or {}).get("lines") or []
    if not lines or value is None:
        return None
    v = _canon(str(value))
    hits = [ln for ln in lines if v and v in _canon(ln["text"])]
    if hits:
        return min(hits, key=lambda ln: len(ln["text"]))["bbox"]
    q = _canon(quote or str(value))
    best = max(lines, key=lambda ln: difflib.SequenceMatcher(None, q, _canon(ln["text"])).ratio())
    return best["bbox"] if difflib.SequenceMatcher(None, q, _canon(best["text"])).ratio() >= 0.5 else None


def ocr_locate(ocr: dict, value, quote) -> list | None:
    """The OCR box (0-1000 scale) that holds a value: a box containing the value, else the best match to the quote."""
    lines = (ocr or {}).get("lines") or []
    if not lines or value is None:
        return None
    v = _canon(str(value))
    hits = [ln for ln in lines if v and v in _canon(ln["text"])]
    if hits:
        return min(hits, key=lambda ln: len(ln["text"]))["bbox"]
    q = _canon(quote or str(value))
    best = max(lines, key=lambda ln: difflib.SequenceMatcher(None, q, _canon(ln["text"])).ratio())
    return best["bbox"] if difflib.SequenceMatcher(None, q, _canon(best["text"])).ratio() >= 0.5 else None


def safe_id(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")
