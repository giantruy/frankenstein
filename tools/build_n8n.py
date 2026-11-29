"""Generate the importable n8n workflows from the device config (no secrets in the output).

  py tools/build_n8n.py [--devices config/devices.json] [--dispatcher http://127.0.0.1:8700]

Writes ONE workflow, n8n/frankenstein.json ("Frankenstein"), with three webhook triggers side by side:
  device call  POST /webhook/frankenstein/device-call
  Gemma        POST /webhook/frankenstein/gemma
  run          POST /webhook/frankenstein/run
Import on the main laptop:  .\scripts\setup_main.ps1 -WorkflowsOnly   (imports and activates it)

Security model
- Every webhook requires the header X-Frankenstein-Key (credential "Frankenstein dispatcher webhook").
- Each device has its own n8n OpenAI credential "Frankenstein <device id> · OpenAI API" (its /v1 base URL + API key;
  n8n sends Authorization: Bearer <key>). The credential's Test button checks <base URL>/models with the key.
- Device base URLs are FIXED in the generated nodes (from the device config). The dispatcher only chooses the device,
  the service and a path from an allow-list, so the webhook cannot be used to send a key to another host.
- Workflow settings keep successful executions out of n8n's execution log (saveDataSuccessExecution: none);
  credential values are never part of execution data or of these exports.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from frankenstein.devices import base_url  # noqa: E402
ALLOWED = {"llama_chat": ["/v1/chat/completions"], "embed": ["/v1/embeddings"], "ppocr": ["/ocr"], "sd": ["/generate"],
           "web": ["/search"]}
SETTINGS = {"executionOrder": "v1", "saveDataSuccessExecution": "none", "saveManualExecutions": False,
            "saveDataErrorExecution": "all", "saveExecutionProgress": False, "callerPolicy": "workflowsFromSameOwner"}


def cred_id(name: str) -> str:
    return hashlib.sha256(f"frankenstein-{name}".encode()).hexdigest()[:16]


def nid(*parts) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "frankenstein/" + "/".join(map(str, parts))))


def cred(name: str) -> dict:
    """Webhook protection stays HTTP Header Auth; every model service uses an n8n *OpenAI* credential
    ("Frankenstein <device> · OpenAI API": the device's /v1 base URL + API key; n8n sends Authorization: Bearer <key>)."""
    if name == "webhook":
        return {"httpHeaderAuth": {"id": cred_id(name), "name": "Frankenstein dispatcher webhook"}}
    return {"openAiApi": {"id": oai_cred_id(name), "name": oai_cred_name(name)}}


def oai_cred_id(device: str) -> str:
    return cred_id("openai-" + device)


def oai_cred_name(device: str) -> str:
    return f"Frankenstein {device} · OpenAI API"


def webhook(wf, path, x=0, y=300):
    return {"parameters": {"httpMethod": "POST", "path": path, "authentication": "headerAuth",
                           "responseMode": "responseNode", "options": {}},
            "id": nid(wf, "webhook"), "name": "Webhook", "type": "n8n-nodes-base.webhook", "typeVersion": 2,
            "position": [x, y], "webhookId": nid(wf, "webhookId"), "credentials": cred("webhook")}


AUTH: dict = {}  # "device/service" -> {"type", "id", "name"}: n8n credential overrides from config/n8n_auth.json


def service_auth(d, s):
    """How a service's HTTP node authenticates: the override in config/n8n_auth.json if any (a generic
    httpHeaderAuth / httpBearerAuth credential already in n8n), else the device's OpenAI credential from make_keys.py."""
    ov = AUTH.get(f"{d['id']}/{s['name']}")
    if ov:
        return {"params": {"authentication": "genericCredentialType", "genericAuthType": ov["type"]},
                "credentials": {ov["type"]: {"id": ov["id"], "name": ov["name"]}}}
    return {"params": {"authentication": "predefinedCredentialType", "nodeCredentialType": "openAiApi"},
            "credentials": cred(d["id"])}


def http_node(wf, name, url, body_expr, auth, x, y, method="POST", timeout_expr="={{ $json.timeout_ms }}"):
    p = {"method": method, "url": url, "options": {"timeout": timeout_expr,
                                                   "response": {"response": {"fullResponse": True, "neverError": True}}}}
    if auth:
        p.update(auth["params"])
    if body_expr:
        p.update(sendBody=True, specifyBody="json", jsonBody=body_expr)
    n = {"parameters": p, "id": nid(wf, name), "name": name, "type": "n8n-nodes-base.httpRequest", "typeVersion": 4.2,
         "position": [x, y]}
    if auth:
        n["credentials"] = auth["credentials"]
    return n


def code_node(wf, name, js, x, y):
    return {"parameters": {"jsCode": js}, "id": nid(wf, name), "name": name, "type": "n8n-nodes-base.code",
            "typeVersion": 2, "position": [x, y]}


def respond(wf, name, body_expr, x, y, code=None):
    opts = {"responseCode": code} if code else {}
    return {"parameters": {"respondWith": "json", "responseBody": body_expr, "options": opts}, "id": nid(wf, name),
            "name": name, "type": "n8n-nodes-base.respondToWebhook", "typeVersion": 1.1, "position": [x, y]}


def link(conns, a, b, out=0):
    m = conns.setdefault(a, {"main": []})["main"]
    while len(m) <= out:
        m.append([])
    m[out].append({"node": b, "type": "main", "index": 0})


# ------------------------------------------------------------------ 1. device call
def device_call(cfg):
    wf = "device-call"
    routes, n_routes = {}, 0
    targets = []
    for d in cfg["devices"]:
        for s in d.get("services", []):
            if s["capability"] == "coordinate":
                continue
            routes[f"{d['id']}/{s['name']}"] = {"index": n_routes, "kind": s["kind"]}
            targets.append((d, s))
            n_routes += 1
    js = (f"const ROUTES = {json.dumps(routes)};\nconst ALLOWED = {json.dumps(ALLOWED)};\n"
          "const b = $json.body || {};\nconst r = ROUTES[`${b.device}/${b.service}`];\n"
          "if (!r) return [{ json: { route: -1, error: `unknown device/service ${b.device}/${b.service}` } }];\n"
          "if (!(ALLOWED[r.kind] || []).includes(b.path)) return [{ json: { route: -1, error: `path ${b.path} not allowed` } }];\n"
          "return [{ json: { route: r.index, path: b.path, body: b.body || {}, "
          "timeout_ms: Math.min(Number(b.timeout_ms) || 300000, 900000) } }];")
    nodes = [webhook(wf, "frankenstein/device-call"), code_node(wf, "Route (allow-list)", js, 220, 300),
             {"parameters": {"mode": "expression", "numberOutputs": n_routes + 1,
                             "output": f"={{{{ $json.route < 0 ? {n_routes} : $json.route }}}}", "options": {}},
              "id": nid(wf, "switch"), "name": "Pick device", "type": "n8n-nodes-base.switch", "typeVersion": 3.2,
              "position": [440, 300]}]
    conns = {}
    link(conns, "Webhook", "Route (allow-list)")
    link(conns, "Route (allow-list)", "Pick device")
    for i, (d, s) in enumerate(targets):
        name = f"Call {d['id']} / {s['name']}"
        url = f"={base_url(d, s)}{{{{ $json.path }}}}"
        nodes.append(http_node(wf, name, url, "={{ JSON.stringify($json.body) }}", service_auth(d, s), 700, 80 + i * 110))
        link(conns, "Pick device", name, out=i)
        link(conns, name, "Respond")
    nodes.append(respond(wf, "Respond", "={{ JSON.stringify({ status: $json.statusCode, body: $json.body }) }}", 980, 300))
    nodes.append(respond(wf, "Reject", "={{ JSON.stringify({ status: 400, body: { error: $json.error } }) }}", 700,
                         80 + n_routes * 110, code=400))
    link(conns, "Pick device", "Reject", out=n_routes)
    return {"name": "Frankenstein · device call", "nodes": nodes, "connections": conns, "settings": SETTINGS,
            "active": False, "pinData": {}, "meta": {"generatedBy": "tools/build_n8n.py"}}


# ------------------------------------------------------------------ 2. Gemma
def gemma(cfg):
    wf = "gemma"
    main = next(d for d in cfg["devices"] if any(s["capability"] == "coordinate" for s in d.get("services", [])))
    svc = next(s for s in main["services"] if s["capability"] == "coordinate")
    plan_js = open(os.path.join(ROOT, "n8n", "plan_check.js"), encoding="utf-8").read().split("if (typeof module")[0]
    js = (plan_js + "\nconst req = $('Webhook').first().json.body || {};\nconst res = $json;\nlet validation = null;\n"
          "if ((req.stage === 'plan' || req.stage === 'plan_general') && res.statusCode === 200) {\n"
          "  let plan = null;\n  try { plan = JSON.parse(res.body.choices[0].message.content); }\n"
          "  catch (e) { validation = { ok: false, errors: ['Gemma did not return valid JSON: ' + e.message] }; }\n"
          "  if (plan) { const errors = (req.stage === 'plan_general' ? checkGeneralPlan : checkPlan)(plan, req.context || {}); "
          "validation = { ok: errors.length === 0, errors, "
          "checked_by: 'n8n Code node' }; }\n}\n"
          "return [{ json: { status: res.statusCode, body: res.body, validation } }];")
    url = f"={base_url(main, svc)}/v1/chat/completions"
    nodes = [webhook(wf, "frankenstein/gemma"),
             http_node(wf, "Gemma (llama-server)", url, "={{ JSON.stringify($json.body.request) }}", service_auth(main, svc),
                       240, 300,
                       timeout_expr="={{ Math.min(Number($json.body.timeout_ms) || 300000, 900000) }}"),
             code_node(wf, "Check plan structure", js, 480, 300),
             respond(wf, "Respond", "={{ JSON.stringify($json) }}", 720, 300)]
    conns = {}
    link(conns, "Webhook", "Gemma (llama-server)")
    link(conns, "Gemma (llama-server)", "Check plan structure")
    link(conns, "Check plan structure", "Respond")
    return {"name": "Frankenstein · Gemma", "nodes": nodes, "connections": conns, "settings": SETTINGS,
            "active": False, "pinData": {}, "meta": {"generatedBy": "tools/build_n8n.py"}}


# ------------------------------------------------------------------ 3. run an event packet (and track it)
def run_wf(cfg, dispatcher):
    wf = "run"
    track_js = ("const s = $json.body || {};\nconst run = s.run || {};\nconst prev = $('Track').isExecuted ? "
                "$('Track').last().json : { polls: 0 };\nconst polls = (prev.polls || 0) + 1;\n"
                "const jobs = run.jobs || [];\nconst count = (st) => jobs.filter(j => j.state === st).length;\n"
                "return [{ json: { run_id: run.id, status: run.status, polls, done: ['done', 'error'].includes(run.status) "
                "|| polls > 720, jobs_done: count('done'), jobs_running: count('leased'), jobs_waiting: count('ready') + "
                "count('blocked'), jobs_failed: count('failed'), overlap: run.overlap } }];")
    result_js = ("const s = $('Run status').last().json.body.run || {};\nconst f = s.final || {};\n"
                 "return [{ json: { run_id: s.id, status: s.status, error: s.error, end_to_end_s: s.timing && s.timing.done ? "
                 "Math.round((s.timing.done - s.timing.submitted) * 10) / 10 : null, schedule_items: (f.schedule || []).length, "
                 "open_decisions: (f.conflicts || []).length + (f.questions || []).length, validation_warnings: s.final_errors, "
                 "physical_overlap_s: (s.overlap || {}).physical_overlap_s, machines: (s.overlap || {}).machines } }];")
    body = ("={{ JSON.stringify({ question: $json.body.question, packet: $json.body.packet, files: $json.body.files, "
            "options: $json.body.options || {} }) }}")
    # the dispatcher's API needs its key (X-Frankenstein-Key) once the web UI has a login: same credential as the webhooks
    disp_auth = {"params": {"authentication": "genericCredentialType", "genericAuthType": "httpHeaderAuth"},
                 "credentials": cred("webhook")}
    nodes = [webhook(wf, "frankenstein/run"),
             http_node(wf, "Start run", f"{dispatcher}/api/runs", body, disp_auth, 220, 300, timeout_expr=60000),
             respond(wf, "Accepted", "={{ JSON.stringify({ run_id: $json.body.run_id, board: '"
                     + dispatcher + "/?run=' + $json.body.run_id }) }}", 440, 160),
             {"parameters": {"amount": 5, "unit": "seconds"}, "id": nid(wf, "wait"), "name": "Wait 5 s",
              "type": "n8n-nodes-base.wait", "typeVersion": 1.1, "position": [440, 400], "webhookId": nid(wf, "waitId")},
             http_node(wf, "Run status", f"={dispatcher}/api/state?run={{{{ $('Start run').first().json.body.run_id }}}}",
                       None, disp_auth, 660, 400, method="GET", timeout_expr=30000),
             code_node(wf, "Track", track_js, 880, 400),
             {"parameters": {"conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose"},
                                            "conditions": [{"id": nid(wf, "cond"), "leftValue": "={{ $json.done }}",
                                                            "rightValue": "", "operator": {"type": "boolean",
                                                                                           "operation": "true",
                                                                                           "singleValue": True}}],
                                            "combinator": "and"}, "options": {}},
              "id": nid(wf, "if"), "name": "Finished?", "type": "n8n-nodes-base.if", "typeVersion": 2,
              "position": [1100, 400]},
             code_node(wf, "Result", result_js, 1320, 300)]
    conns = {}
    link(conns, "Webhook", "Start run")
    link(conns, "Start run", "Accepted")
    link(conns, "Accepted", "Wait 5 s")
    link(conns, "Wait 5 s", "Run status")
    link(conns, "Run status", "Track")
    link(conns, "Track", "Finished?")
    link(conns, "Finished?", "Result", out=0)
    link(conns, "Finished?", "Wait 5 s", out=1)
    return {"name": "Frankenstein · run event packet", "nodes": nodes, "connections": conns, "settings": SETTINGS,
            "active": False, "pinData": {}, "meta": {"generatedBy": "tools/build_n8n.py"}}


# ------------------------------------------------------------------ one workflow holding all three
def combine(sections):
    """Merge the three flows into one workflow. Each flow keeps its own trigger; the node names they share
    ("Webhook", "Respond") get a section suffix, and Code-node references to them are renamed to match."""
    nodes, conns, y0 = [], {}, 0
    for label, wf in sections:
        names = {n["name"] for n in wf["nodes"]}
        ren = {k: f"{k} · {label}" for k in ("Webhook", "Respond") if k in names}
        r = lambda name: ren.get(name, name)  # noqa: E731
        ys = [n["position"][1] for n in wf["nodes"]]
        shift = y0 - min(ys)
        for n in wf["nodes"]:
            n = json.loads(json.dumps(n))
            n["name"] = r(n["name"])
            n["position"] = [n["position"][0], n["position"][1] + shift]
            js = n["parameters"].get("jsCode")
            if js:
                for old, new in ren.items():
                    js = js.replace(f"$('{old}')", f"$('{new}')")
                n["parameters"]["jsCode"] = js
            nodes.append(n)
        for src, outs in wf["connections"].items():
            conns[r(src)] = {"main": [[dict(c, node=r(c["node"])) for c in out] for out in outs["main"]]}
        y0 += max(ys) - min(ys) + 260
    clash = len(nodes) - len({n["name"] for n in nodes})
    if clash:
        raise SystemExit(f"combined workflow has {clash} duplicate node name(s)")
    return {"name": "Frankenstein", "nodes": nodes, "connections": conns, "settings": SETTINGS,
            "active": False, "pinData": {}, "meta": {"generatedBy": "tools/build_n8n.py"}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--devices", default=os.path.join(ROOT, "config", "devices.json"))
    ap.add_argument("--dispatcher", default="http://127.0.0.1:8700")
    ap.add_argument("--auth", default=os.path.join(ROOT, "config", "n8n_auth.json"),
                    help="optional per-service n8n credential map (no secrets)")
    a = ap.parse_args()
    if not os.path.exists(a.devices):
        a.devices = os.path.join(ROOT, "config", "devices.example.json")
    cfg = json.load(open(a.devices, encoding="utf-8"))
    if os.path.exists(a.auth):
        AUTH.update({k: v for k, v in json.load(open(a.auth, encoding="utf-8")).items() if not k.startswith("_")})
        print(f"credentials: {len(AUTH)} service(s) from {os.path.relpath(a.auth, ROOT)}, others use the OpenAI credentials")
    os.makedirs(os.path.join(ROOT, "n8n"), exist_ok=True)
    wf = combine([("device call", device_call(cfg)), ("Gemma", gemma(cfg)), ("run", run_wf(cfg, a.dispatcher))])
    fname = "frankenstein.json"
    wf["id"] = cred_id("wf-" + fname)
    with open(os.path.join(ROOT, "n8n", fname), "w", encoding="utf-8") as f:
        json.dump(wf, f, indent=1)
    print(f"wrote n8n/{fname} ({len(wf['nodes'])} nodes, 3 webhooks)")
    for old in ("frankenstein-device-call.json", "frankenstein-gemma.json", "frankenstein-run.json"):
        p = os.path.join(ROOT, "n8n", old)
        if os.path.exists(p):  # superseded by the single workflow; setup_main.ps1 must not import them too
            os.remove(p)
            print(f"removed old n8n/{old}")
    print(f"from {os.path.relpath(a.devices, ROOT)}")


if __name__ == "__main__":
    main()
