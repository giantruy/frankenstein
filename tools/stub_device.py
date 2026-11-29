"""SIMULATED device endpoint for tests on one machine (NOT a real device). Speaks the same authenticated HTTP API
as the real ones so the dispatcher, the n8n relay and the board can be exercised end to end.

  py tools/stub_device.py --port 8181 --key-file secrets/pi5.key --label pi5/qwen --mode ollama --ollama-model qwen2.5:1.5b-instruct
  py tools/stub_device.py --port 8182 --key-file secrets/pi5.key --label pi5/minilm --mode sim

Modes
  ollama  /v1/chat/completions is forwarded to this machine's Ollama (a REAL model, but served by Ollama, not by
          llama.cpp on the named device). Every response's "model" says "STAND-IN(...)".
  sim     deterministic fake answers: chat returns nulls / a canned summary / a canned function; /v1/embeddings
          returns hashed bag-of-words vectors (similar words -> similar vectors); /generate returns a gradient PNG.
GET /health is public; everything else needs Authorization: Bearer <key> (401 otherwise), like llama-server --api-key.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import os
import re
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from services.authhttp import load_key, serve  # noqa: E402


def hashed_vec(text: str, dim: int = 256) -> list[float]:
    v = [0.0] * dim
    for w in re.findall(r"[a-z0-9:]+", text.lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % dim] += 1.0 if (h >> 8) % 2 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--key-file", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--mode", choices=["ollama", "sim"], default="sim")
    ap.add_argument("--ollama", default="http://127.0.0.1:11434")
    ap.add_argument("--ollama-model", default="qwen2.5:1.5b-instruct")
    ap.add_argument("--delay", type=float, default=0.5, help="sim mode: seconds per request")
    a = ap.parse_args()
    key = load_key(a.key_file)

    def chat(body):
        if a.mode == "ollama":
            req = dict(body)
            req["model"] = a.ollama_model
            req.pop("cache_prompt", None)
            t0 = time.time()
            r = urllib.request.Request(a.ollama + "/v1/chat/completions", data=json.dumps(req).encode(),
                                       headers={"Content-Type": "application/json"})
            data = json.load(urllib.request.urlopen(r, timeout=900))
            u = data.get("usage") or {}
            ms = (time.time() - t0) * 1000
            data["timings"] = {"predicted_n": u.get("completion_tokens"), "predicted_ms": ms,
                               "predicted_per_second": (u.get("completion_tokens") or 0) / max(ms / 1000, 1e-6)}
            data["model"] = f"STAND-IN({a.ollama_model} via Ollama for {a.label})"
            return data
        time.sleep(a.delay)
        rf = body.get("response_format") or {}
        schema = ((rf.get("json_schema") or {}).get("schema")) or {}
        props = schema.get("properties") or {}
        if "summary" in props:
            content = json.dumps({"summary": "SIMULATED summary of the passage.", "quote": ""})
        elif props:
            content = json.dumps({k: {"value": None, "quote": None} for k in props})
        else:
            content = "def add(a, b):\n    return a + b\n"
        return {"model": f"SIMULATED({a.label})", "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10},
                "timings": {"predicted_n": 10, "predicted_ms": a.delay * 1000, "predicted_per_second": 10 / max(a.delay, 1e-3)}}

    def embeddings(body):
        time.sleep(min(a.delay, 0.2))
        texts = body.get("input") or []
        texts = [texts] if isinstance(texts, str) else texts
        return {"model": f"SIMULATED({a.label})", "data": [{"index": i, "embedding": hashed_vec(t)} for i, t in enumerate(texts)]}

    def generate(body):
        time.sleep(a.delay)
        from frankenstein.worker import write_png
        p = os.path.join(os.environ.get("TEMP", "/tmp"), f"stub_{a.port}.png")
        write_png(p, 64, 64, seed=len(body.get("prompt", "")))
        return {"image_b64": base64.b64encode(open(p, "rb").read()).decode(), "seconds": a.delay,
                "model": f"SIMULATED({a.label})", "simulated": True}

    serve(a.host, a.port, key, {"/v1/chat/completions": chat, "/v1/embeddings": embeddings, "/generate": generate},
          lambda: {"label": a.label, "mode": a.mode, "simulated": True}, f"STUB device {a.label} ({a.mode})",
          one_at_a_time=True)


if __name__ == "__main__":
    main()
