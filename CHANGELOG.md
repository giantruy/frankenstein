# Changelog

Newest first. Dates are when the work was committed.

## Unreleased

**Fixes**
- **"Gemma produced no runnable task" error.** A greeting, small talk, or a question Gemma can answer itself now gets an
  answer from Gemma directly (`tasks: []`). The dispatcher, n8n's plan check, and the answer prompt all accept an empty
  plan. Gemma also replies *to* the user, not about them.
- **Config files are deep-merged.** A config file that set `dispatcher.deadlines_s` used to drop every default
  deadline it didn't list. That gave chat tasks a 900 s deadline instead of 420 s.

**Reliability**
- **Runs saved on submit.** A run is written to disk the moment it is submitted, not only after its first step.
- **Interrupted runs.** A run that was still working when the dispatcher stopped now shows as an error after the
  restart ("interrupted… please send it again"). It no longer looks stuck forever.
- **`/healthz`.** A public, data-free health check for watchdogs and tunnels.
- **`tools/doctor.py`.** A read-only check-up of the dispatcher, Gemma, n8n and its webhook, web search, every machine,
  the password and keys, disk use, and ngrok tunnels. It exits with status 1 on any failure.

**Architecture**
- **`dispatcher.py` split** into `jobqueue.py`, `runstore.py`, `pipeline_event.py`, `pipeline_chat.py`, `httpapi.py`
  and `storage.py`. `Hub` is assembled from mixins over shared state; the old imports still work.

**Public demo URL (ngrok)**
- **`scripts\start_ngrok.cmd`** exposes only the dispatcher (port 8700). It refuses to start without a UI password.
- **`dispatcher.trust_proxy`** trusts forwarded headers only from this laptop. The login lockout counts each visitor
  separately, and session cookies are `Secure` over HTTPS.
- **`allowed_hosts`** accepts suffix entries, such as `.ngrok-free.app`.

**Docs**
- **`docs/CONFIG.md`:** every config key and environment variable.
- **This changelog.**
- **ARCHITECTURE.md:** updated for the module split, ngrok, health checks and interrupted runs.

## 2026-11-29
- **Reliability, scalability and docs:** atomic JSON saves, finished runs leave memory (archive index, lazy loading),
  auto-restart scripts, quiet client disconnects, a bounded failed-login table, and `docs/ARCHITECTURE.md`.
- **Machine details page:** in the chat style; themes shared from `ui/theme.css`.
- **Chat redesign:** in the llama.cpp web UI style, with a Frankenstein theme and a welcome page.
- **Web UI login:** a password sign-in for people, and the dispatcher key for machines.
- **Web search:** a `web` capability with an SSRF-guarded search service.
- **Frontend security:** strict CSP; CSRF and DNS rebinding are refused; uploads can't run script.
- **Chats:** conversations of several turns, with history and carried files.
- **Setup guide** (`setup.py`, TUI): one command per machine (OS, role, models).
- **One n8n workflow:** OCR-first and parallel routing.

## 2026-11-28
- **General mode** ("ask the cluster"): Gemma plans tasks, devices work in parallel, and Gemma combines the answers.
- **Initial cluster:** an n8n plus local Gemma coordinator, the LAN device layer, and the PP-OCRv6 OCR service.
