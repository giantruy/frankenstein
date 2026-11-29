"""Generate one bearer key per device (plus the dispatcher->n8n webhook key) WITHOUT printing them.

  py tools/make_keys.py [--devices config/devices.json]

Writes (all under secrets/, which is git-ignored and never published):
  secrets/<device>.key                 one line; copy to that device and pass to llama-server --api-key-file / the
                                       service's --key-file
  secrets/dispatcher-webhook.key       the dispatcher sends it to n8n's webhooks (env FRANK_N8N_WEBHOOK_KEY)
  secrets/n8n-credentials.json         n8n OpenAI credentials (base URL + API key per device) + the webhook
                                       credential; import ONCE into n8n, then delete:
                                       n8n import:credentials --input=secrets/n8n-credentials.json
n8n stores the keys encrypted in its credential store; exported workflows reference credentials by id/name only.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools.build_n8n import cred_id, oai_cred_id, oai_cred_name  # noqa: E402
from frankenstein.devices import base_url  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--devices", default=os.path.join(ROOT, "config", "devices.json"))
    ap.add_argument("--rotate", action="store_true", help="replace existing keys")
    a = ap.parse_args()
    if not os.path.exists(a.devices):
        a.devices = os.path.join(ROOT, "config", "devices.example.json")
    cfg = json.load(open(a.devices, encoding="utf-8"))
    sdir = os.path.join(ROOT, "secrets")
    os.makedirs(sdir, exist_ok=True)

    def key_for(name):
        p = os.path.join(sdir, f"{name}.key")
        if a.rotate or not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as f:
                f.write(secrets.token_urlsafe(32))
        return open(p, encoding="utf-8").read().strip()
    creds = []
    for d in cfg["devices"]:
        k = key_for(d["id"])
        svc = d["services"][0]  # the credential's base URL: the device's first service (shown in n8n, used by its Test)
        creds.append({"id": oai_cred_id(d["id"]), "name": oai_cred_name(d["id"]), "type": "openAiApi",
                      "data": {"apiKey": k, "url": base_url(d, svc) + "/v1"}})
    wk = key_for("dispatcher-webhook")
    creds.append({"id": cred_id("webhook"), "name": "Frankenstein dispatcher webhook", "type": "httpHeaderAuth",
                  "data": {"name": "X-Frankenstein-Key", "value": wk}})
    with open(os.path.join(sdir, "n8n-credentials.json"), "w", encoding="utf-8") as f:
        json.dump(creds, f, indent=1)
    print(f"wrote {len(cfg['devices'])} device keys + the webhook key under secrets/ (values not shown)")
    print("next: n8n import:credentials --input=secrets/n8n-credentials.json   (then delete that file)")


if __name__ == "__main__":
    main()
