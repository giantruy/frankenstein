# Frankenstein: architecture and operations

How the parts fit together, where trust and data live, how to run and maintain the main laptop, and the known limits.
Setup is in the [README](../README.md) (setup guide) and [MAIN_LAPTOP.md](MAIN_LAPTOP.md); device placement in
[DEVICES.md](DEVICES.md).

## Components

```
 browser ──► DISPATCHER  :8700  (main laptop; the only part people talk to)
             frankenstein/dispatcher.py + webauth.py, pages in ui/
             ├─ web UI: welcome → sign-in → chat (/) and machine details (/board)
             ├─ API: runs, chats, state (session cookie, or the dispatcher key for machines)
             ├─ queue: jobs, dependencies, leases, deadlines, retries, one job at a time per machine
             └─ pipelines: chat mode (general.py) and event-brief mode (coordinator.py + checks.py)
                    │  every model call goes through n8n (the dispatcher holds no device keys)
                    ▼
             n8n  :5678  one workflow "Frankenstein", three webhooks (all need X-Frankenstein-Key)
             ├─ /webhook/frankenstein/gemma        → Gemma llama-server  127.0.0.1:8090  (plans, answers)
             ├─ /webhook/frankenstein/device-call  → one device service, fixed URL + its own key (allow-listed paths)
             └─ /webhook/frankenstein/run          → starts a run on the dispatcher (for scripts)
                    │
        LAN devices (each: llama-server or a small Python service, Bearer key, /health public)
        text · writing · code · reasoning · embeddings · OCR · images, + web search on the main laptop (127.0.0.1:8095)
```

| Part | Code | Listens on | Who may call it |
|---|---|---|---|
| Dispatcher + web UI | `frankenstein/dispatcher.py`, `webauth.py`, `ui/` | 0.0.0.0:8700 | people (password session), machines (dispatcher key) |
| n8n | `n8n/frankenstein.json` (built by `tools/build_n8n.py`) | :5678 | webhooks: dispatcher key; editor: n8n's own login |
| Gemma (coordinator) | llama-server | 127.0.0.1:8090 | n8n only (main key) |
| Web search | `services/web_server.py` | 127.0.0.1:8095 | n8n only (main key) |
| Device services | llama-server, `services/*.py` | each device's LAN address | n8n only (that device's key) |

## How a chat message flows

1. The browser posts the message (and files) to `/api/runs`. The dispatcher finds or starts the chat, adds the earlier
   turns (last 6) and the chat's files, and starts OCR on any scanned image at once.
2. Gemma plans (through n8n): 0–6 tasks, parallel by default. n8n's Code node and the dispatcher both validate the plan.
   Tasks that would only read a scan are dropped (the OCR text goes to Gemma directly).
3. Each task becomes a job. A device takes jobs of its own capability first; an idle chat device helps another queue
   when that queue's device is busy ("overflow"). Dependent tasks wait and receive the earlier outputs.
4. Gemma combines the outputs (and OCR text, web results, chat history) into the answer. Web text is marked untrusted.
5. The run is saved to `runs/<id>/run.json`; the chat record to `runs/_chats/<chat>.json`.

## Trust boundaries and keys

- **People → dispatcher:** password (PBKDF2 hash in `secrets/ui-password.json`), 7-day HttpOnly SameSite=Strict
  session; same-origin JSON only (CSRF); host-name check (DNS rebinding); strict CSP; uploads limited to text, PDF and
  images and never served back as active content. Tested by `tests/test_web_security.py`.
- **Dispatcher → n8n → models:** each hop has its own key; the dispatcher never sees device keys; device URLs are fixed
  in the workflow and paths are allow-listed, so the webhook cannot be pointed elsewhere.
- **Web search → internet:** public addresses only (checked after DNS, connection pinned), ports 80/443, size and time
  limits; page text is data, never instructions.
- **Keys** live in `secrets/` (git-ignored) and in n8n's encrypted credential store; `tools/make_keys.py` makes them.

## Data on the main laptop

| What | Where | Notes |
|---|---|---|
| Runs (uploads, images, full trace) | `runs/<run id>/` | grows with use; see "Disk space" |
| Chats | `runs/_chats/<chat id>.json` | deleting a chat keeps its runs |
| Sign-in sessions | `runs/_sessions.json` | token hashes only; changing the password clears them |
| Password hash, keys | `secrets/` | never commit or share; back up separately |
| Device addresses | `config/devices.json` | git-ignored (your real LAN addresses) |
| n8n data | `%USERPROFILE%\.n8n\` | workflows, encrypted credentials |

All JSON records are written atomically (temp file + rename), so a crash never leaves a half-written file.

## Operations

- **Start** (main laptop, each in its own window): Gemma, n8n (`n8n.cmd start`), `scripts\start_main.cmd`, and
  optionally `scripts\start_web.cmd`. The two `.cmd` scripts restart their service by itself if it stops; Ctrl+C then
  Y stops it for good. The setup guide writes one script that starts everything.
- **Restart the dispatcher** after changing Python code or `config/`; page files (`ui/`) are read from disk on every
  request, so UI changes are live at once. Restarting is safe: runs, chats and sessions are on disk.
- **Health:** `/board` shows every machine's health (green / down) and what it is doing;
  `py tools/smoke_test.py` (with `FRANK_N8N_WEBHOOK_KEY` set) tests every capability through n8n.
- **Memory:** finished runs leave memory 30 minutes after they end (`dispatcher.keep_finished_runs_s`) and are read back
  from disk when opened; only the newest 200 runs are listed in the run picker. Memory stays flat on a long-running laptop.
- **Disk space:** `py tools/prune_runs.py --older-than-days 30` shows what would go; add `--delete` to delete. Runs that
  belong to saved chats are kept unless you add `--include-chats`.
- **Backups:** copy `runs/_chats/`, `secrets/`, `config/devices.json` and `%USERPROFILE%\.n8n\` (and `runs/` if you
  want the full history). Keep the backup private: it contains keys and conversations.
- **Password:** `py tools/set_password.py` (change: signs everyone out), `--off` to remove it.

## Scaling limits

- One dispatcher process on the main laptop; one job at a time per machine. Throughput grows with the number of
  devices, not with faster polling. Gemma (one llama-server) is shared by every request: with several people chatting
  at once, plans and answers queue behind each other.
- Browsers poll every 1–1.5 s; `/api/state` is about 25 KB. Fine for a classroom-sized group on a LAN.
- Chat history sent to Gemma is capped (6 turns, answers trimmed) to fit its 12k-token context.

## Known limits and next steps

- **Plain HTTP.** On an untrusted network, put the dispatcher behind an HTTPS reverse proxy (e.g. Caddy) so the
  password and cookie can't be read in transit.
- **One shared password, no per-person accounts:** everyone who signs in sees every chat.
- **n8n's editor is reachable on the LAN** (protected by n8n's own login). Setting `N8N_LISTEN_ADDRESS=127.0.0.1`
  before `n8n start` would keep it on this laptop only; everything Frankenstein needs still works.
- **`frankenstein/dispatcher.py` is large (~1,600 lines):** queue, both pipelines and the web API in one file. A
  future split into `hub.py` (queue + leases), `pipelines.py` and `httpapi.py` would make it easier to change safely;
  the six test suites cover the behaviour such a split must keep.
- **Small coordinator:** Gemma 4 E2B sometimes reads results (especially web results) less carefully than a larger
  model; Gemma 4 E4B is the next step up if the main laptop has ~8 GB free.
