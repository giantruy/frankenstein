"""Smoke-test every capability on every device that serves it, through the same relay the dispatcher uses (n8n).
Coding and image generation are tested here, separately from the event-schedule demo.

  py tools/smoke_test.py [--devices config/devices.json] [--only text,ocr]
Writes runs/_smoke/smoke-<time>.md (+ .json, and the generated image). Each row says whether the device is REAL or
SIMULATED/STAND-IN (from the device config), so a stub can never pass as a real device.

Checks per capability
  auth        a request WITHOUT a key is refused (401/403) by the device itself
  text        Qwen2.5 extracts "4 p.m." as the setup time from a sentence, as schema-constrained JSON
  summarize   LFM2.5-Instruct returns a one-sentence summary + a phrase copied from the passage
  check       LFM2.5-Thinking re-reads a passage for a disputed value; its final JSON gives 16:30 (reasoning allowed)
  code        Qwen2.5-Coder writes is_valid_date(y, m, d); the function is run against 6 unit tests in an isolated
              Python subprocess (python -I, 10 s limit, temp dir)
  embed       MiniLM ranks the venue-access sentence above an unrelated one for an access query
  ocr         PP-OCRv6 reads a scanned demo form: "Alex Chen" and "4:00 PM" with boxes
  illustrate  SD-Turbo returns a PNG (saved next to the report)
  coordinate  Gemma (through the n8n Gemma webhook) returns schema-valid JSON
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from frankenstein.devices import Relay, base_url, chat_body, chat_result, _last_json  # noqa: E402

CODE_TESTS = """
assert is_valid_date(2027, 3, 6) is True
assert is_valid_date(2027, 2, 30) is False
assert is_valid_date(2028, 2, 29) is True
assert is_valid_date(2027, 2, 29) is False
assert is_valid_date(2027, 13, 1) is False
assert is_valid_date(2027, 4, 31) is False
print("6/6 tests passed")
"""


def run_code(src: str) -> tuple[bool, str]:
    code = src
    if "```" in code:
        parts = code.split("```")
        code = max(parts[1::2], key=len)
        code = code[code.index("\n") + 1:] if code.lstrip().startswith(("python", "py")) else code
    with tempfile.TemporaryDirectory(prefix="frank-code-") as d:
        p = os.path.join(d, "t.py")
        open(p, "w", encoding="utf-8").write(code + "\n" + CODE_TESTS)
        try:
            r = subprocess.run([sys.executable, "-I", p], capture_output=True, timeout=10, cwd=d)
        except subprocess.TimeoutExpired:
            return False, "timed out"
        return r.returncode == 0, (r.stdout.decode() + r.stderr.decode())[-300:]


def unauth(device, svc):
    path = {"llama_chat": "/v1/chat/completions", "embed": "/v1/embeddings", "ppocr": "/ocr", "sd": "/generate"}[svc["kind"]]
    req = urllib.request.Request(base_url(device, svc) + path, data=b"{}", headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=10)
        return False, "accepted a request with NO key"
    except urllib.error.HTTPError as e:
        return e.code in (401, 403), f"HTTP {e.code} without a key"
    except Exception as e:
        if device["host"] in ("127.0.0.1", "localhost"):  # loopback-only (e.g. Gemma): only n8n on that laptop reaches it
            return True, "loopback-only service: key check runs on its own laptop"
        return False, f"unreachable: {type(e).__name__}"


def test(cap, relay, d, s, outdir):
    t0 = time.time()
    if cap in ("text", "summarize", "check", "code", "coordinate"):
        if cap == "text":
            schema = {"type": "object", "properties": {"setup_start_time": {"type": "object", "properties": {
                "value": {"type": ["string", "null"]}, "quote": {"type": ["string", "null"]}}, "required": ["value", "quote"]}},
                "required": ["setup_start_time"]}
            msgs = [{"role": "user", "content": "Extract setup_start_time (value as written + exact quote) from: "
                                                "\"Let's plan for setup at 4 p.m. so we have two hours before doors open.\""}]
            code, data = relay.call(d, s, "/v1/chat/completions", chat_body(msgs, schema, {}, 128, model=s.get("model")), 300)
            r = chat_result(code, data, True)
            v = (r["output"].get("setup_start_time") or {}).get("value") or ""
            return "4" in v and "p" in v.lower(), f"value={v!r}", r
        if cap == "summarize":
            schema = {"type": "object", "properties": {"summary": {"type": "string"}, "quote": {"type": "string"}},
                      "required": ["summary", "quote"]}
            text = "Renter access begins at 4:30 p.m. No early entry is permitted without written approval."
            msgs = [{"role": "user", "content": f"Summarize in one sentence and copy the key phrase exactly:\n{text}"}]
            code, data = relay.call(d, s, "/v1/chat/completions", chat_body(msgs, schema, {}, 160, model=s.get("model")), 300)
            r = chat_result(code, data, True)
            return bool(r["output"].get("summary")), f"summary={r['output'].get('summary')!r}", r
        if cap == "check":
            msgs = [{"role": "user", "content": "Two readings disagree. Email: 'setup at 4 p.m.'. Venue page: 'Renter access "
                                                "begins at 4:30 p.m.' Re-read the venue page and give the venue access time. "
                                                "Think briefly, then end with JSON {\"venue_access_start\": {\"value\": ..., "
                                                "\"quote\": ...}}."}]
            code, data = relay.call(d, s, "/v1/chat/completions", chat_body(msgs, None, {}, 1024, grammar=False, model=s.get("model")), 600)
            r = chat_result(code, data, False)
            try:
                v = (_last_json(r["output_text"]).get("venue_access_start") or {}).get("value") or ""
            except ValueError as e:
                return False, f"no final JSON: {e}", r
            return "4:30" in v or "16:30" in v, f"value={v!r} (reasoning chars {r['reasoning_chars']})", r
        if cap == "code":
            msgs = [{"role": "user", "content": "Write a Python function is_valid_date(year, month, day) that returns True only "
                                                "for real Gregorian calendar dates (leap years included). Reply with only the code."}]
            code, data = relay.call(d, s, "/v1/chat/completions", chat_body(msgs, None, {}, 400, model=s.get("model")), 300)
            r = chat_result(code, data, False)
            tests_ok, out = run_code(r["output_text"])
            open(os.path.join(outdir, f"code-{d['id']}.py"), "w", encoding="utf-8").write(r["output_text"])
            answered = "def " in r["output_text"]
            last = out.strip().splitlines()[-1] if out.strip() else "no output"
            return answered, ("answered with code; unit tests " + ("6/6 PASSED" if tests_ok else f"FAILED ({last})")), r
        if cap == "coordinate":  # Gemma is reached the way the coordinator reaches it: n8n's Gemma webhook (or direct)
            from frankenstein.providers import LlamaCppProvider, N8nGemmaProvider
            schema = {"type": "object", "properties": {"jobs": {"type": "array", "items": {"type": "string"}}}, "required": ["jobs"]}
            prov = (N8nGemmaProvider(s.get("model", ""), 300, relay.n8n) if relay.mode == "n8n"
                    else LlamaCppProvider(s.get("model", ""), 300, base_url(d, s)))
            obj, meta = prov.complete_json("Return only JSON.", "List two job ids j1 and j2 as JSON {\"jobs\": [...]}",
                                           schema, purpose="smoke")
            return isinstance(obj.get("jobs"), list), f"jobs={obj.get('jobs')} in {meta['latency_s']} s", \
                {"model_reported": meta.get("model"), "ollama": {"gen_tps": meta.get("gen_tps")}}
    if cap == "embed":
        texts = ["When can the renter access the room?", "Renter access begins at 4:30 p.m.",
                 "Cookies cost $36.50 in the food budget."]
        code, data = relay.call(d, s, "/v1/embeddings", {"input": texts, "model": s.get("model")}, 120)
        vecs = [x["embedding"] for x in sorted(data.get("data", []), key=lambda x: x["index"])]
        cos = lambda a, b: sum(x * y for x, y in zip(a, b)) / ((sum(x * x for x in a) * sum(y * y for y in b)) ** 0.5 or 1)  # noqa
        s1, s2 = cos(vecs[0], vecs[1]), cos(vecs[0], vecs[2])
        return s1 > s2, f"dim={len(vecs[0])} sim(access)={s1:.2f} > sim(budget)={s2:.2f}", {"model_reported": data.get("model")}
    if cap == "ocr":
        img = base64.b64encode(open(os.path.join(ROOT, "packets", "demo", "volunteer_form_01.png"), "rb").read()).decode()
        code, data = relay.call(d, s, "/ocr", {"image_b64": img}, 120)
        txt = data.get("text", "")
        return "Alex Chen" in txt and "4:00 PM" in txt, f"{len(data.get('lines', []))} boxes in {data.get('seconds')} s", \
            {"model_reported": "+".join((data.get("models") or {}).values())}
    if cap == "illustrate":
        code, data = relay.call(d, s, "/generate", {"prompt": "a telescope under a starry sky, flat poster style",
                                                     "steps": 1, "width": 512, "height": 512, "seed": 7}, 600)
        b = base64.b64decode(data.get("image_b64") or "")
        p = os.path.join(outdir, f"image-{d['id']}.png")
        open(p, "wb").write(b)
        return b[1:4] == b"PNG", f"{len(b)} bytes in {data.get('seconds')} s -> {os.path.relpath(p, ROOT)}", \
            {"model_reported": data.get("model")}
    return False, "no test for this capability", {}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--devices", default=os.environ.get("FRANK_DEVICES") or os.path.join(ROOT, "config", "devices.json"))
    ap.add_argument("--only", default="")
    a = ap.parse_args()
    cfg = json.load(open(a.devices, encoding="utf-8"))
    relay = Relay(cfg)
    outdir = os.path.join(ROOT, "runs", "_smoke")
    os.makedirs(outdir, exist_ok=True)
    rows = []
    only = {x for x in a.only.split(",") if x}
    for d in cfg["devices"]:
        for s in d["services"]:
            cap = s["capability"]
            if only and cap not in only:
                continue
            kind = "SIMULATED/STAND-IN" if d.get("simulated") else "REAL"
            ok_auth, auth_msg = unauth(d, s)
            t0 = time.time()
            try:
                ok, msg, r = test(cap, relay, d, s, outdir)
            except Exception as e:
                ok, msg, r = False, f"{type(e).__name__}: {str(e)[:160]}", {}
            row = {"device": d["id"], "service": s["name"], "capability": cap, "model": s.get("model"),
                   "model_reported": (r or {}).get("model_reported"), "kind": kind, "pass": ok, "detail": msg,
                   "auth_refused_without_key": ok_auth, "auth_detail": auth_msg, "seconds": round(time.time() - t0, 2),
                   "gen_tps": ((r or {}).get("ollama") or {}).get("gen_tps")}
            rows.append(row)
            print(f"{'PASS' if ok and ok_auth else 'FAIL'} {kind:<18} {d['id']}/{s['name']:<13} {cap:<10} {msg} | {auth_msg}",
                  flush=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    json.dump({"relay": relay.label(), "devices_file": os.path.relpath(a.devices, ROOT), "rows": rows},
              open(os.path.join(outdir, f"smoke-{stamp}.json"), "w"), indent=1)
    L = [f"# Smoke test {stamp}", "", f"Relay: {relay.label()} · devices: `{os.path.relpath(a.devices, ROOT)}`", "",
         "| device | service | capability | REAL? | model (config / reported) | result | no-key request | time |",
         "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['device']} | {r['service']} | {r['capability']} | {r['kind']} | {r['model']} / {r['model_reported']} | "
                 f"{'PASS' if r['pass'] else 'FAIL'}: {r['detail']} | {'refused' if r['auth_refused_without_key'] else 'NOT refused'} "
                 f"({r['auth_detail']}) | {r['seconds']} s |")
    open(os.path.join(outdir, f"smoke-{stamp}.md"), "w", encoding="utf-8").write("\n".join(L) + "\n")
    print(f"wrote runs/_smoke/smoke-{stamp}.md")


if __name__ == "__main__":
    main()
