# Frankenstein

**BCHacks Afterlife prototype: retired laptops and PCs put back to work as one small AI cluster.**

Old machines that are too slow to run a good model by themselves each run one small model they *can* handle, such as
a 1.5B writer, a coder, an OCR model, or an image model. A main laptop runs **Gemma 4 E2B** as the coordinator. You
chat with the cluster in the browser. Gemma decides which machines should work on your message, the machines work in
parallel, and Gemma combines what they produced into one answer. Under every answer, the page shows which machine did
what.

- **Runs offline on your LAN.** Web search is optional, and the search words are the only thing sent out.
- **No pip installs on the old machines.** The dispatcher and workers use only the Python standard library.
- **One setup guide** for Windows, macOS, Linux and Raspberry Pi OS.

**Contents:**
- [Quick start](#quick-start-the-setup-guide)
- [Everyday use](#everyday-use)
- [Chat with the cluster](#chat-with-the-cluster)
- [Security](#security)
- [Public demo URL (ngrok)](#public-demo-url-ngrok)
- [Event-brief mode](#event-brief-mode-the-benchmark-demo)
- [Manual setup](#setup)
- [Tests](#tests)
- [Layout](#layout)
- [More docs](#more-docs)

## Quick start: the setup guide

Run the setup guide on each computer. It asks a few questions, then installs, configures and writes a start script.

| System | Run |
|---|---|
| Windows 10 / 11 | double-click `setup.cmd` (works even where PowerShell scripts are blocked) |
| macOS, Linux, Raspberry Pi OS | `./setup.sh` |

It asks for:
1. **The operating system.** It detects it for you; confirm it.
2. **The machine's role:**
   - *Everything on this computer*: the easiest way to try Frankenstein.
   - *Main laptop*: runs Gemma (the coordinator), n8n and the dispatcher.
   - *Model device*: serves one or more models to the main laptop.
3. **The models.** There are recommended picks for each job (coordinator, information, writing, code, reasoning,
   retrieval, OCR, images), sized to the machine's free RAM.

It then:
- installs llama.cpp, n8n and the OCR or image packages (it asks before running each command);
- downloads the models on first start;
- writes `config/devices.json`, the keys and the n8n workflow, and imports the workflow.

**Several machines:**
1. Run the guide on each device first. Each one writes a *device card* (`config/device-cards/<name>.json`).
2. Copy every card to the main laptop's `config/device-cards/`, then run the guide there.
3. Copy each `secrets/<name>.key` back to its device.

**Reproducible:** your answers are saved to `setup-answers.json`, with no keys in it. To set up an identical machine,
run `python setup.py --answers setup-answers.json`. Add `--dry-run` to preview what would happen.

## Everyday use

On the main laptop, start these four things, each in its own window:

| What | Command | Listens on |
|---|---|---|
| Gemma (coordinator) | `scripts\start_gemma.ps1`, or the start script the setup guide wrote | 127.0.0.1:8090 |
| n8n (routes every model call) | `n8n.cmd start` | :5678 |
| Dispatcher and web UI | `scripts\start_main.cmd` | :8700 |
| Web search (optional) | `scripts\start_web.cmd` | 127.0.0.1:8095 |

Then open `http://<main-laptop>:8700/` and sign in.

- **Is everything working?** Run `py tools/doctor.py`. It changes nothing and gives one OK, WARN or FAIL line per part:
  Gemma, n8n, web search, every machine, the password and keys, disk space and the tunnel. Each problem comes with a
  hint for fixing it.
- **Restarts:** the `.cmd` scripts restart their service by themselves if it crashes. Press Ctrl+C, then Y, to stop
  one for good. Restart the dispatcher after you change Python code or `config/`; changes to `ui/` pages take effect
  at once. Runs, chats and sign-ins are on disk, so a restart loses nothing. A message that was still running shows as
  "interrupted" and can be sent again.
- **Settings:** every config key and `FRANK_*` environment variable is in [docs/CONFIG.md](docs/CONFIG.md).
- **Disk space:** `py tools/prune_runs.py --older-than-days 30` lists the old runs it would remove. Add `--delete` to
  remove them.

## Chat with the cluster

The page at `http://<main-laptop>:8700/` is a chat. Type a message, attach files if you need to, and press Enter.

1. **Plan (Gemma, through n8n).** Gemma splits the request into up to 6 short tasks and gives each one a capability.
   It is offered only capabilities whose device is online. n8n's Code node checks the plan, and the dispatcher checks
   it again, before anything runs. **A plan with no tasks is fine:** for a greeting, small talk, or something Gemma
   already knows, Gemma answers by itself in a few seconds.

   | capability | model | device |
   |---|---|---|
   | information | Qwen2.5-1.5B-Instruct | Pi |
   | writing | LFM2.5-1.2B-Instruct | macbian |
   | code | Qwen2.5-Coder-1.5B | coder |
   | reasoning | LFM2.5-1.2B-Thinking | Thinking device |
   | OCR | PP-OCRv6 tiny | OCR device |
   | image | SD-Turbo | SD device |
   | web | search plus page reader | main laptop |

2. **Work (the cluster).**
   - Attached scanned images are OCR'd first (PP-OCRv6), and the text goes straight to Gemma.
   - MiniLM picks the most relevant passages for tasks that didn't name their files.
   - Independent tasks run in parallel on different devices. A task that depends on another receives that task's
     output.
   - An idle device can help another capability's queue when that queue's own device is busy.
3. **Combine (Gemma).** Gemma merges every output into one answer, fixes obvious small-model slips, and lists anything
   still open. If Gemma fails at this step, the raw task outputs are shown instead, labelled as raw.

**What you see:**
- Under each answer, "How each machine helped" shows each task's device, model, time and output.
- **Machine details** (`/board`) shows the machines, a timeline of which ones worked at the same time, every job and
  the event log.

**Chats:**
- **Follow-ups:** "make it shorter" or "now in Spanish" work, because Gemma gets the last 6 turns of the chat. A
  follow-up that only reworks the previous answer uses no device.
- **Files:** a file attached earlier in a chat stays available to later messages.
- **Storage:** chats are kept on the main laptop in `runs/_chats/`. They open from any machine on the network and
  survive a restart.

**Web search.** Gemma can plan a *web* task for current facts (news, prices, versions, people) or anything it isn't
sure of.
- **How it works:** the main laptop's search service (`services/web_server.py`) searches and reads the top 3 pages.
  Gemma answers with the sources as links. Only n8n can call the service, and it needs the main key.
- **Providers:** DuckDuckGo by default (no key), your own SearXNG, or the Brave Search API. Start it with
  `scripts\start_web.cmd [duckduckgo|searxng|brave]`, or turn it on in the setup guide.
- **Privacy:** the search words go to that provider. Nothing else about you or your files does.
- **SSRF guard:** pages are fetched only from public internet addresses (http/https, ports 80 and 443). The address is
  checked after DNS resolution and the connection is pinned to it, so a page can never make the service reach your
  LAN devices, n8n or the dispatcher.
- **Untrusted text:** page text is passed on as data, and Gemma is told never to follow instructions inside it.
- **Limits:** some sites refuse automated readers. For those, Gemma gets the search snippet instead.

Code: `frankenstein/general.py` and `frankenstein/pipeline_chat.py`. Test: `py tests/test_general.py`.

## Security

Everything below is tested by `py tests/test_web_security.py`.

**Login.**
- **Set a password:** run `py tools/set_password.py` on the main laptop (the setup guide offers to do it). Only a
  salted PBKDF2 hash is stored, in `secrets/ui-password.json`.
- **Sessions:** signing in gives a 7-day session cookie (HttpOnly, SameSite=Strict). Sessions survive restarts.
  Changing the password signs everyone out.
- **Lockout:** after 5 wrong passwords, that address waits 30 seconds. Each further lockout doubles the wait, up to
  15 minutes.
- **Machines** (n8n, workers, the benchmark) use the dispatcher key instead: the `X-Frankenstein-Key` header, with
  the key from `secrets/dispatcher-webhook.key`. The key opens the API but never the pages. A laptop worker on
  another machine needs `FRANK_DISPATCHER_KEY` set to that key.
- **No password set:** login is off, and both pages warn that anyone on the network can use them.
  `py tools/set_password.py --off` removes the password.

**The web UI.**
- **Hardening:** a strict Content-Security-Policy (no inline script); pages can't be framed and send no referrer.
- **CSRF:** the API accepts only same-origin JSON, so another website can't make your browser start runs, pause
  machines or delete chats.
- **DNS rebinding:** the dispatcher answers only to IP addresses, `localhost`, this machine's own names and the names
  in `dispatcher.allowed_hosts`.
- **Uploads:** only `.txt .eml .md .pdf .png .jpg .jpeg .webp`, up to 64 MB per request. Files are served back only as
  those types, and text is sandboxed, so an upload can never run script in the app.

**Keys and trust.** Every hop has its own key: browser → dispatcher → n8n → each model server. The dispatcher never
holds device keys. Keys live in `secrets/` (git-ignored) and in n8n's encrypted credential store. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#trust-boundaries-and-keys).

**Plain HTTP.** On the LAN the dispatcher speaks HTTP, so on an untrusted network someone could read the password and
cookie in transit. Use a network you trust, an HTTPS reverse proxy, or the ngrok tunnel below.

## Public demo URL (ngrok)

1. **Account:** make a free account at ngrok.com, then run this once yourself:
   `ngrok config add-authtoken <your token>`.
2. **Password:** set a strong web UI password (`py tools/set_password.py`). The script refuses to start without one.
3. **Tunnel:** run `scripts\start_ngrok.cmd`, or `scripts\start_ngrok.cmd <your static domain>` to get the same URL
   every time. The `https://…` address it prints is the demo link. Close the window to take it offline.

Notes:
- **What's exposed:** only port 8700, over HTTPS. n8n, Gemma, web search and the devices stay private.
- **Behind the tunnel:** the dispatcher uses ngrok's forwarded visitor address, so the wrong-password lockout applies
  per visitor, and the cookie is marked `Secure`. The dispatcher believes these forwarded headers only when they come
  from this laptop (`dispatcher.trust_proxy`).
- **Host names:** ngrok's domains are allowed in `dispatcher.allowed_hosts`. To allow only your own domain, replace
  the `.ngrok-free.app`-style entries with it.
- **Optional second gate:** put `user:password` in `secrets\ngrok-auth.txt`, and ngrok asks for it before anyone
  reaches the welcome page. This may need a paid ngrok plan.
- **Everyone signed in sees every chat.** Share the password only with your audience, and delete the demo chats
  afterwards.
- **Check it:** `py tools/doctor.py` shows the tunnel's public address, and `https://<your-url>/healthz` answers
  `{"status": "ok"}`.

## Event-brief mode (the benchmark demo)

The question this mode answers: **can two retired 4 GB laptops extract correct, cited facts from the same batch of
documents faster than one laptop can?**

A student club organizer drops in a messy packet: emails, a venue PDF, event notices, budget pages and volunteer
sign-ups.
- Each laptop keeps a small local model warm (`qwen2.5:1.5b-instruct`, Q4_K_M, CPU only) and pulls one page or
  passage at a time from a shared queue.
- Code checks the routine facts. Only what needs judgment goes to a configurable coordinator.
- The result is an event brief that cites its sources and lists the open decisions.

In cluster mode, Gemma on the main laptop is the coordinator, and the six LAN devices do the work through n8n. See
[docs/DEVICES.md](docs/DEVICES.md) for that setup, and [STATUS.md](STATUS.md) for what has been verified on real
hardware.

```
             organizer (browser)                                job board (polls /api/state)
                   │ upload + question
                   ▼
   ┌─────────────────────────────────────┐  plan / escalations / brief  ┌──────────────────────┐
   │ DISPATCHER (laptop A)               │ ───────────────────────────► │ COORDINATOR          │
   │ ingest → units (1 page / passage)   │ ◄─────────────────────────── │ provider + model set │
   │ queue, dependencies, leases,        │   validated JSON             │ in config (Gemma via │
   │ 1 active job per laptop, heartbeats │                              │ n8n, or a cloud API) │
   │ CODE CHECKS + escalation policy     │                              └──────────────────────┘
   └──────┬───────────────────┬──────────┘
     pull │ result       pull │ result          (HTTP on the LAN; workers only talk to the dispatcher)
          ▼                   ▼
   ┌──────────────┐    ┌──────────────┐         ┌───────────────────────────┐
   │ WORKER A     │    │ WORKER B     │         │ optional IMAGE WORKER     │ illustration job:
   │ Ollama, warm │    │ Ollama, warm │         │ (only if it passed its    │ never blocks the batch
   │ qwen2.5 1.5B │    │ qwen2.5 1.5B │         │ RAM + timing preflight)   │
   │ + OCR:       │    └──────────────┘         └───────────────────────────┘
   │ PP-OCRv6 tiny│  scanned page → OCR job (laptop A) → text job (any laptop) reads the OCR text
   └──────────────┘
```

A worker needs Python 3.9+ and a local model server (Ollama or llama.cpp).

### How an event-brief run works

1. **Plan (cloud).** The coordinator gets the request and the document inventory (unit ids, kinds, short previews).
   It returns one job per unit, with a task, the capability, an output schema from the field catalog and dependencies.
   `validate_plan` checks all of it, and always adds every structured field, because the coordinator only saw a preview.
2. **Extract (laptops, in parallel).** Idle workers pull the oldest ready job they can run. The dispatcher gives each
   physical laptop **one active inference job at a time** (`dispatcher.max_active_jobs_per_machine = 1`), matched by
   machine id, so a 4 GB laptop never runs two models at once. Ollama is called with a JSON schema at a **2,048-token
   context** (`generation.num_ctx`). The model stays loaded (`keep_alive 24h`, loaded at worker start). Each field
   returns its value (or explicit `null`) and a supporting quote. A finding records the source file, the unit
   (`#p2` page, `#m4` message, `#s3` passage), the value as written, the normalised value and the quote.
   A worker that misses heartbeats for 20 s goes offline, and its job is re-queued. Results are committed once per job.

   **Scanned pages** take two steps. First an **OCR job** runs **PP-OCRv6 tiny** (about 1.5M parameters, ONNX Runtime) on
   the laptop that offers `ocr`. It finds text boxes and reads each one. Rows are joined ("Available from: 4:00 PM").
   Letters inside numbers that look like digits are corrected ("6:OO" becomes "6:00"); the raw text is kept. Second, the
   page's extraction job depends on the OCR job and reads the OCR text with the 1.5B text model, on any free laptop.
   Quotes are checked against the OCR text, and each value is mapped back to its OCR box on the image. If OCR fails for
   good, the extraction job fails visibly instead of waiting. This replaces the 2B vision model: about 0.2 s per form
   instead of about 35 s, and no 1.9 GB model on any laptop.
3. **Code checks (dispatcher, no cloud).** Every finding is checked in code (`frankenstein/checks.py`):

   | check | what it catches |
   |---|---|
   | `quote_in_source` | quote not in the source, or a near-match whose numbers differ (`4:00` quoted where the source says `5:00`) |
   | `value_in_quote` | the quote does not contain the value |
   | `calendar_date` / `weekday` | **February 30**, February 29 in a non-leap year, "Friday, March 6, 2027" (a Saturday) |
   | `clock_time` | "10 days" in a time field |
   | `totals` (calculator) | budget line items that do not add up to the stated total |
   | `time_reused` | one time from one quote copied into several different activities |

4. **Escalate only what needs judgment.** A fixed code policy decides what goes to the cloud. It is identical in every run.
   - **To the coordinator (escalations):** sources that disagree (two venue pages give different access times; the email
     thread changes the doors time), an email that breaks a venue rule (setup before access), and a document that fails a
     check (an impossible date, a wrong total). Each escalation carries its reason, the worker outputs and the
     **original excerpts** of every source involved.
   - **To a local recheck instead:** weak evidence (a failed quote or time check) and blank required fields.
   - **Accepted by code, no cloud call:** everything else.

   The coordinator decides each escalation. It is *resolved* only when the documents settle it, for example a later
   email explicitly replacing an earlier one. Otherwise it stays an *open decision* with an organizer question. The
   coordinator may request at most 3 rechecks, in one round, preferably on the other laptop. After the rechecks, the
   code checks run again.
5. **Event brief (cloud).** It contains key facts, a schedule, the open decisions (both sources cited) and questions.
   The dispatcher validates it before showing it:
   - Every citation must resolve to an openable source.
   - No activity may start before the latest venue access time, or end after the teardown deadline.
   - Every open decision and every missing required field must appear.

   If validation fails, the brief gets one repair round. Anything still failing is shown as a warning.
6. **Illustration (optional).** After extraction, the run queues an illustration job. The run never waits for it. It
   is offered only to a worker whose image backend passed its own preflight: enough free RAM *with the extraction
   model loaded*, plus a timed test image within the limit and with RAM headroom. If no worker qualifies, or the
   image worker goes offline, the brief shows the illustration as **pending** or **unavailable** with the reason.
   A capable worker that connects later still picks up the queued job.

## Setup

Manual setup of the single-laptop worker mode, which event-brief mode and the benchmark use. For the chat cluster,
use the [setup guide](#quick-start-the-setup-guide) instead.

### Laptop A: dispatcher, coordinator and a worker (Windows shown)
```powershell
winget install --id Ollama.Ollama -e
```
```powershell
ollama pull qwen2.5:1.5b-instruct
```
```powershell
.\scripts\start_dispatcher.ps1
```
In a second terminal:
```powershell
.\scripts\start_worker.ps1 -Dispatcher http://127.0.0.1:8700 -Label "laptop A"
```
Then send the club packet (24 pages) and watch it on `http://127.0.0.1:8700/board`:
```powershell
py -m frankenstein.submit --packet club
```

On Windows laptops where PowerShell scripts are blocked (execution policy), use the `.cmd` versions instead:
`setup.cmd`, `scripts\start_main.cmd`, `scripts\start_web.cmd`.

The default coordinator is the **Claude Code CLI** (`claude -p`, signed in to your Claude account). It is called
with no tools, an empty working directory and a JSON schema.

### The OCR laptop (laptop A here)
PP-OCRv6 tiny runs from its official ONNX weights through ONNX Runtime, so it needs neither the PaddlePaddle framework
nor the `paddleocr` package. Neither installs on Windows ARM64: there is no PaddlePaddle wheel, and `pyclipper` has
none either. `shapely` does pyclipper's box expansion instead. Run this once:
```powershell
.\scripts\setup_ocr.ps1
```
It creates `%LOCALAPPDATA%\frankenstein-ocr\venv` (a short path, because onnxruntime's DLLs fail to load from long Windows
paths), installs `onnxruntime numpy opencv-python-headless shapely pyyaml` as prebuilt wheels, and downloads
`PaddlePaddle/PP-OCRv6_tiny_det_onnx` and `PP-OCRv6_tiny_rec_onnx` (Apache-2.0, about 6 MB) into `models/ocr/`. Then start the worker with `-Ocr`:
```powershell
.\scripts\start_worker.ps1 -Dispatcher http://127.0.0.1:8700 -Label "laptop A" -Ocr
```
At start-up the worker loads both models and reads a test page. It offers `ocr` only if that works. The machine card
shows "OCR: ready", the load time and the time for the test page.

### Laptop B: worker only
Copy this folder (`frankenstein/` and `scripts/` are enough) and install Ollama, then run:
```powershell
.\scripts\start_worker.ps1 -Dispatcher http://<laptop-A-ip>:8700 -Label "laptop B"
```
On macOS or Linux: `./scripts/start_worker.sh http://<laptop-A-ip>:8700`. The script pulls the model once.

- `-Caps text` (the default) loads only the 1.5B text model, which is right for 4 GB laptops.
- Scanned pages need one laptop started with `-Ocr` (see above). No laptop needs a vision model.
- Start Ollama with `OLLAMA_NUM_PARALLEL=1` and `OLLAMA_MAX_LOADED_MODELS=1` on 4 GB machines.

### Optional illustration worker
Any command-line image generator works if it takes `{prompt}` and `{out}` placeholders. For example, with stable-diffusion.cpp:
```powershell
.\scripts\start_worker.ps1 -Dispatcher http://<laptop-A-ip>:8700 -Name img -Caps text -Extra '--illustrate-backend cmd --illustrate-cmd "sd -m model.gguf -p {prompt} -o {out} -W 256 -H 256 --steps 4" --illustrate-min-free-gb 2.5 --illustrate-max-s 180'
```
The worker runs the preflight at start and reports PASS or FAIL with the measured seconds and peak RAM on the board.
`--illustrate-backend mock` is a SIMULATED placeholder used only by the tests.

### Network
Both laptops must reach laptop A on TCP 8700. **Campus Wi-Fi (ubcsecure, eduroam) isolates clients**, so use a
phone hotspot or a travel router. On laptop A, run this once in an *admin* PowerShell:
```powershell
New-NetFirewallRule -DisplayName "Frankenstein dispatcher" -Direction Inbound -Protocol TCP -LocalPort 8700 -Action Allow -Profile Private
```
Then check from laptop B: `curl http://<laptop-A-ip>:8700/api/state`.

### Configuration (`frankenstein.config.json`)
The main keys are below. Every key and `FRANK_*` environment variable is in [docs/CONFIG.md](docs/CONFIG.md). The file
is deep-merged into the defaults, so list only the keys you change.

| key | default | notes |
|---|---|---|
| `models.text` / `models.image` | `qwen2.5:1.5b-instruct` / `qwen3-vl:2b-instruct` | env `FRANK_TEXT_MODEL` / `FRANK_IMAGE_MODEL` |
| `generation` | temp 0, seed 42, **ctx 2048**, max 1024 tokens, keep_alive 24h | sent with every job, so every laptop uses the same settings |
| `ocr.det` / `ocr.rec` | `PP-OCRv6_tiny_det` / `PP-OCRv6_tiny_rec` | folders under `models/ocr/` on the OCR laptop |
| `dispatcher.max_active_jobs_per_machine` | **1** | one active inference job per physical laptop |
| `coordinator.provider` / `.model` | `claude-cli` / `sonnet` | also `anthropic`, `openai-compat`, and `offline-rules` (NOT a model; tests only, labeled) |
| `coordinator.max_rechecks` / `max_recheck_rounds` | 3 / 1 | the review policy; identical in every benchmark leg |
| `illustration.enabled` | true | benchmark runs turn it off per run |

## Packets and answer keys

`py tools/make_packets.py` writes the packets and keys. Everything in them is fictional.

| packet | units | contents |
|---|---|---|
| **`packets/club`** (core demo + benchmark, text only) | 24 | 8 emails (doors and catering times change; setup 5:00 p.m.); 5-page venue PDF: booking says **access 5:00 p.m.**, a facilities update says **Saturday access 5:30 p.m.**; 3 event notices (poster draft dated **February 30, 2027**); 3 budget pages (page 2 items add to **$105.99, stated $115.99**); 5 volunteer sign-ups (Noor Abbasi's **availability blank**) |
| `packets/demo` | 9 | scanned-form demo: 4 emails, 2 venue pages, 3 scanned handwritten forms (OCR, then text model) |
| `packets/scored` | 26 | scanned-form benchmark: 12 emails, 4 venue pages, 10 forms |

`answer_keys/*.json` hold the expected value or explicit null for every scored field, plus what the brief must
contain. **The dispatcher, workers and coordinator never read `answer_keys/`.** Score any run with:
```powershell
py tools/score_run.py runs/<run_id>/run.json answer_keys/club.json
```

## Benchmark: one laptop vs two

```powershell
py bench/bench.py --packet club
```
- **Fastest laptop solo:** picked by a timed calibration call. It must have the model the batch needs.
- **Cluster leg:** both laptops. It needs **two physical machines**. Two processes on one laptop cannot overlap
  (one job per laptop), so on one machine the leg is skipped rather than simulated.

Held constant in both legs:
- the same 24 jobs from a frozen plan (`bench/frozen_plan_club.json`)
- the same model checkpoint (digest and quantization are recorded) and the same generation settings
- the same code-check and escalation policy, and the same coordinator model and review limits
- the same warm-up: unload, reload on inputs outside the batch, one calibration call

Reported:
- correct pages per minute, with accuracy and denominators
- **cold model load time, reported separately from warm processing time**
- **peak whole-system RAM per laptop** (sampled every 0.5 s by the worker)
- retries (lost or errored attempts, JSON retries, full context windows, reloads during the batch)
- code checks failed and escalations
- end-to-end time to the event brief, with escalations resolved or open and rechecks
- output tokens/s on a matched batch

Results go to `bench/results/<timestamp>-club.{json,md}`.

## Tests

- `py tests/test_workflow.py` covers the scenarios with no models and no cloud: SIMULATED workers and the offline-rules test mode.
  - **Date check:** rejects February 30 and wrong weekdays.
  - **Calculator and quote check.**
  - **Conflicting sources:** club packet through the real pipeline. Escalations carry reasons and both sources reach the brief.
  - **Unavailable image worker:** missing, failed preflight, or offline mid-job. In each case the run still finishes and the illustration shows as unavailable. A healthy image worker that connects later completes it.
- `py tests/test_faults.py` covers worker disconnects, retries, and late or duplicate results, with no duplicate findings.
- `py tests/test_general.py` covers general mode: planning, parallel tasks on different devices, dependencies, combining.
- `py tests/test_devices.py` covers the LAN device layer: keys, one job at a time per device, deadlines, a device dying mid-batch.
- `py tests/test_web_security.py` covers the web UI and API: headers, CSRF, DNS rebinding, uploads, the login, the welcome page.
- `py tests/test_ops.py` covers long-running behaviour: atomic saves, finished runs leaving memory, the run list limit, quiet disconnects, interrupted runs, config merging, empty plans.

To check a running cluster (not a test; it changes nothing), run `py tools/doctor.py`.

Run them all:
```powershell
foreach ($t in 'test_workflow','test_faults','test_general','test_devices','test_web_security','test_ops') { py tests\$t.py }
```

## Layout
```
frankenstein/  dispatcher.py (Hub + main) = jobqueue.py  runstore.py  pipeline_event.py  pipeline_chat.py  httpapi.py  storage.py
               general.py (chat prompts)  devices.py (LAN devices)  webauth.py (login)
               coordinator.py  providers.py  checks.py  ingest.py  pdfmini.py  ocr_ppocr.py  worker.py  submit.py  common.py
services/      model services: ocr_server.py  embed_server.py  sd_turbo_server.py  web_server.py (web search)  authhttp.py
ui/            welcome.html, login.html, ask.html (chat), index.html (machine details) + theme.css/theme.js shared themes
n8n/           frankenstein.json (one workflow, built by tools/build_n8n.py)  plan_check.js
config/        devices.example.json  frankenstein.cluster.json  n8n_auth.json      setup.py / setup.cmd / setup.sh: setup guide
models/ocr/    PP-OCRv6_tiny_det/, PP-OCRv6_tiny_rec/ (inference.onnx + inference.yml; downloaded by setup)
packets/       fictional inputs (club, demo, scored, _warmup)   answer_keys/  scoring only
bench/         bench.py, frozen plans, results/                tools/  keys, password, n8n build, smoke test, doctor, run pruning
tests/         six suites (above)                              docs/  ARCHITECTURE.md  CONFIG.md  DEVICES.md  MAIN_LAPTOP.md
scripts/       start_main.cmd  start_web.cmd  start_ngrok.cmd   CHANGELOG.md  what changed
runs/          one folder per run: sources/ + run.json (full trace); _chats/ conversations; _sessions.json sign-ins
```

## More docs

| Doc | What's in it |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | how the parts fit, trust boundaries, data, operations, scaling limits |
| [docs/CONFIG.md](docs/CONFIG.md) | every config key and environment variable |
| [docs/DEVICES.md](docs/DEVICES.md) | the LAN devices: which model runs where, keys, n8n routing |
| [docs/MAIN_LAPTOP.md](docs/MAIN_LAPTOP.md) | setting up the main laptop by hand |
| [STATUS.md](STATUS.md) | what has been measured on real hardware, and what is still untested |
| [CHANGELOG.md](CHANGELOG.md) | what changed, newest first |
