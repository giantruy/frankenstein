"""Provider-independent cloud coordinator interface.

Every provider implements complete_json(system, prompt, schema) -> (obj, meta).
Select with frankenstein.config.json -> coordinator.provider / coordinator.model
or env FRANK_COORD_PROVIDER / FRANK_COORD_MODEL. Workers never import this module.

  claude-cli     Claude Code CLI in headless print mode (uses the signed-in Claude account). Tested.
  anthropic      Anthropic Messages API, needs ANTHROPIC_API_KEY. Not tested here (no key).
  openai-compat  Any OpenAI-compatible /chat/completions endpoint (OpenAI, Groq, OpenRouter,
                 Gemini's OpenAI endpoint), needs OPENAI_API_KEY and optional OPENAI_BASE_URL. Not tested here.
  n8n-gemma      LOCAL Gemma 4 on the main laptop's llama-server, called THROUGH n8n: the "Frankenstein Gemma"
                 workflow holds the bearer key as an n8n credential and validates the plan structure itself.
  llamacpp       LOCAL llama-server called directly (OpenAI-compatible, JSON-schema grammar); key from env
                 FRANK_GEMMA_KEY, URL from coordinator.url. For tests and when n8n is not running.
  offline-rules  Deterministic local rules. NOT a model; for tests only and labelled as such.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request


class ProviderError(RuntimeError):
    pass


class Provider:
    name = "base"
    offline = False

    def __init__(self, model: str, timeout_s: int = 300):
        self.model = model
        self.timeout_s = timeout_s

    def label(self) -> str:
        return f"{self.name}:{self.model}"

    def complete_json(self, system: str, prompt: str, schema: dict) -> tuple[dict, dict]:
        raise NotImplementedError


class ClaudeCLIProvider(Provider):
    name = "claude-cli"

    def complete_json(self, system, prompt, schema):
        exe = shutil.which("claude") or shutil.which("claude.exe")
        if not exe:
            raise ProviderError("claude CLI not found on PATH")
        cmd = [exe, "-p", "--output-format", "json", "--json-schema", json.dumps(schema, separators=(",", ":")),
               "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
               "--model", self.model, "--system-prompt", system]
        env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE_CODE_SSE") and k != "CLAUDECODE"}
        t0 = time.time()
        with tempfile.TemporaryDirectory(prefix="frank-coord-") as cwd:  # empty cwd: no project context leaks in
            p = subprocess.run(cmd, input=prompt.encode("utf-8"), capture_output=True, cwd=cwd, env=env,
                               timeout=self.timeout_s)
        out = p.stdout.decode("utf-8", "replace").strip()
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            raise ProviderError(f"claude CLI returned non-JSON (exit {p.returncode}): {out[:300]} {p.stderr.decode(errors='replace')[:300]}")
        if data.get("is_error") or data.get("subtype") != "success":
            raise ProviderError(f"claude CLI error: {str(data.get('result'))[:300]}")
        obj = data.get("structured_output")
        if obj is None:
            obj = json.loads(data.get("result") or "{}")
        models = list((data.get("modelUsage") or {}).keys())
        u = data.get("usage") or {}
        return obj, {"provider": self.name, "model": models[0] if models else self.model,
                     "latency_s": round(time.time() - t0, 2), "api_ms": data.get("duration_api_ms"),
                     "input_tokens": (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
                     + (u.get("cache_creation_input_tokens") or 0),
                     "output_tokens": u.get("output_tokens"), "cost_usd": data.get("total_cost_usd")}


class AnthropicProvider(Provider):
    name = "anthropic"

    def complete_json(self, system, prompt, schema):
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise ProviderError("ANTHROPIC_API_KEY not set")
        body = {"model": self.model, "max_tokens": 8000, "system": system,
                "messages": [{"role": "user", "content": prompt}],
                "tools": [{"name": "emit", "description": "Return the result.", "input_schema": schema}],
                "tool_choice": {"type": "tool", "name": "emit"}}
        t0 = time.time()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                     headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                              "content-type": "application/json"})
        data = json.load(urllib.request.urlopen(req, timeout=self.timeout_s))
        obj = next((b["input"] for b in data.get("content", []) if b.get("type") == "tool_use"), None)
        if obj is None:
            raise ProviderError("no tool_use block in response")
        u = data.get("usage") or {}
        return obj, {"provider": self.name, "model": data.get("model", self.model), "latency_s": round(time.time() - t0, 2),
                     "input_tokens": u.get("input_tokens"), "output_tokens": u.get("output_tokens")}


class OpenAICompatProvider(Provider):
    name = "openai-compat"

    def complete_json(self, system, prompt, schema):
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("OPENAI_API_KEY not set")
        base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        body = {"model": self.model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}}}
        t0 = time.time()
        req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        data = json.load(urllib.request.urlopen(req, timeout=self.timeout_s))
        obj = json.loads(data["choices"][0]["message"]["content"])
        u = data.get("usage") or {}
        return obj, {"provider": self.name, "model": data.get("model", self.model), "latency_s": round(time.time() - t0, 2),
                     "input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens")}


def _llama_body(system, prompt, schema, max_tokens, model=None):
    return {**({"model": model} if model else {}),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
            "temperature": 0, "seed": 42, "max_tokens": max_tokens, "stream": False,
            # Gemma 4 "thinks" by default: its tokens go to reasoning_content and the JSON answer comes back empty.
            # The coordinator needs the answer itself, so thinking is switched off in the chat template.
            "chat_template_kwargs": {"enable_thinking": False}}


def _llama_meta(name, model, data, t0):
    u, t = data.get("usage") or {}, data.get("timings") or {}
    return {"provider": name, "model": data.get("model", model), "latency_s": round(time.time() - t0, 2),
            "input_tokens": u.get("prompt_tokens"), "output_tokens": u.get("completion_tokens"),
            "gen_tps": t.get("predicted_per_second"), "prompt_tps": t.get("prompt_per_second")}


class LlamaCppProvider(Provider):
    """Gemma (or any model) on a local llama-server, called directly. Key: env FRANK_GEMMA_KEY (never logged)."""
    name = "llamacpp"

    def __init__(self, model, timeout_s=300, url="http://127.0.0.1:8090", max_tokens=3072):
        super().__init__(model, timeout_s)
        self.url, self.max_tokens = url.rstrip("/"), max_tokens

    def complete_json(self, system, prompt, schema, purpose=None, context=None):
        headers = {"Content-Type": "application/json"}
        if os.environ.get("FRANK_GEMMA_KEY"):
            headers["Authorization"] = "Bearer " + os.environ["FRANK_GEMMA_KEY"]
        t0 = time.time()
        req = urllib.request.Request(self.url + "/v1/chat/completions",
                                     data=json.dumps(_llama_body(system, prompt, schema, self.max_tokens, self.model)).encode(),
                                     headers=headers)
        try:
            data = json.load(urllib.request.urlopen(req, timeout=self.timeout_s))
        except urllib.error.HTTPError as e:
            raise ProviderError(f"llama-server HTTP {e.code}" + (" (bad or missing key)" if e.code in (401, 403) else ""))
        content = data["choices"][0]["message"]["content"]
        return json.loads(content), _llama_meta(self.name, self.model, data, t0)


class N8nGemmaProvider(Provider):
    """Gemma on the main laptop, reached through the n8n "Frankenstein Gemma" webhook. n8n adds the bearer key from
    its credential store, calls llama-server, and (for plans) checks the plan structure in a Code node."""
    name = "n8n-gemma"

    def __init__(self, model, timeout_s=300, n8n_url="http://127.0.0.1:5678", path="/webhook/frankenstein/gemma",
                 max_tokens=3072):
        super().__init__(model, timeout_s)
        self.n8n = (os.environ.get("FRANK_N8N_URL") or n8n_url).rstrip("/")
        self.path, self.max_tokens = path, max_tokens

    def label(self):
        return f"n8n-gemma:{self.model} (local llama-server via n8n)"

    def complete_json(self, system, prompt, schema, purpose=None, context=None):
        body = {"stage": purpose or "call", "request": _llama_body(system, prompt, schema, self.max_tokens, self.model),
                "context": context or {}, "timeout_ms": self.timeout_s * 1000}
        headers = {"Content-Type": "application/json"}
        if os.environ.get("FRANK_N8N_WEBHOOK_KEY"):
            headers["X-Frankenstein-Key"] = os.environ["FRANK_N8N_WEBHOOK_KEY"]
        t0 = time.time()
        req = urllib.request.Request(self.n8n + self.path, data=json.dumps(body).encode(), headers=headers)
        try:
            data = json.load(urllib.request.urlopen(req, timeout=self.timeout_s + 15))
        except urllib.error.HTTPError as e:
            raise ProviderError(f"n8n Gemma webhook HTTP {e.code}: {e.read()[:200]!r}")
        if int(data.get("status") or 0) != 200:
            raise ProviderError(f"Gemma via n8n: llama-server HTTP {data.get('status')}: {str(data.get('body'))[:200]}")
        resp = data["body"] if isinstance(data.get("body"), dict) else json.loads(data["body"])
        obj = json.loads(resp["choices"][0]["message"]["content"])
        meta = _llama_meta(self.name, self.model, resp, t0)
        meta["n8n_validation"] = data.get("validation")
        return obj, meta


class OfflineRulesProvider(Provider):
    """Not a model. The coordinator calls rule-based functions instead (see coordinator.py)."""
    name = "offline-rules"
    offline = True

    def label(self):
        return "offline-rules (NOT a cloud model - test mode)"


def make_provider(cfg: dict) -> Provider:
    c = cfg["coordinator"]
    kinds = {"claude-cli": ClaudeCLIProvider, "anthropic": AnthropicProvider, "openai-compat": OpenAICompatProvider,
             "llamacpp": LlamaCppProvider, "n8n-gemma": N8nGemmaProvider, "offline-rules": OfflineRulesProvider}
    if c["provider"] not in kinds:
        raise ValueError(f"unknown coordinator provider {c['provider']!r}; choose one of {sorted(kinds)}")
    if c["provider"] == "llamacpp":
        return LlamaCppProvider(c.get("model", ""), int(c.get("timeout_s", 300)), c.get("url", "http://127.0.0.1:8090"),
                                int(c.get("max_tokens", 3072)))
    if c["provider"] == "n8n-gemma":
        return N8nGemmaProvider(c.get("model", ""), int(c.get("timeout_s", 300)), c.get("n8n_url", "http://127.0.0.1:5678"),
                                c.get("path", "/webhook/frankenstein/gemma"), int(c.get("max_tokens", 3072)))
    return kinds[c["provider"]](c.get("model", ""), int(c.get("timeout_s", 300)))
