# Configuration reference

The dispatcher reads its settings in this order. Each step overrides the one before:

1. **Built-in defaults:** `DEFAULT_CONFIG` in `frankenstein/common.py`.
2. **The config file:** `FRANK_CONFIG`, else `frankenstein.config.json` in the project folder.
   `scripts\start_main.cmd` sets `FRANK_CONFIG=config\frankenstein.cluster.json`.
3. **`FRANK_*` environment variables** (below).

The file is **deep-merged** into the defaults, so set only the keys you want to change. For example,
`{"dispatcher": {"deadlines_s": {"task": 600}}}` changes one deadline and keeps the others.

Restart the dispatcher after editing the file. Check the result with `py tools/doctor.py`.

Device addresses and keys are configured separately, in `config/devices.json` (see [DEVICES.md](DEVICES.md)).

## `dispatcher`

| key | default | what it does |
|---|---|---|
| `host` / `port` | `0.0.0.0` / `8700` | Where the web UI and API listen. `--host` and `--port` on the command line override these. |
| `heartbeat_timeout_s` | 20 | A worker that hasn't been heard from for this long is marked offline, and its jobs are re-queued. |
| `max_attempts` | 3 | How many times a job may be tried (lost leases and errors both count) before it fails. |
| `job_timeout_s` | 900 | The lease deadline for any job kind not listed in `deadlines_s`. |
| `deadlines_s` | extract 180, recheck 300, ocr 60, summarize 120, embed 60, illustrate 300, code 240, tokbench 300, reset_warmup 600, task 420 | Lease deadline for each job kind, in seconds. A job still running after its deadline is re-queued, or failed once it reaches `max_attempts`. |
| `recheck_prefers_other_worker_s` | 6 | For this many seconds, a recheck waits for a different worker than the one that made the first answer. |
| `max_active_jobs_per_machine` | **1** | The number of jobs one physical machine runs at once. A 4 GB laptop can't run two models at once. `0` means no limit, for experiments only. |
| `overflow` | `{"text": ["summarize","code","check"], "summarize": ["text","code"]}` | Lets a capability's idle device help other queues. Example: an idle `text` device takes `summarize` jobs while the summarize device is busy. `{}` turns this off. |
| `ocr_before_plan_s` | 20 | How long chat mode waits for OCR text from a scanned image before Gemma plans. After that, Gemma plans without the text. |
| `keep_finished_runs_s` | 1800 | How long a finished run stays in memory. After that, it is read back from `runs/<id>/run.json` when someone opens it. |
| `allowed_hosts` | `[]` | Extra host names the web UI answers to; `localhost` and IP addresses always work. An entry starting with a dot (`.ngrok-free.app`) matches every subdomain. Other names get 421, which blocks DNS rebinding. |
| `trust_proxy` | false | Set this to true when a tunnel or reverse proxy on **this laptop** (ngrok, Caddy) forwards traffic. The dispatcher then trusts `X-Forwarded-For` (last entry) and `X-Forwarded-Proto`, but only from 127.0.0.1 or ::1, so the login lockout counts each visitor separately and the session cookie gets `Secure` over HTTPS. |

## `coordinator` (Gemma, or another planner)

| key | default | what it does |
|---|---|---|
| `provider` | `claude-cli` (the cluster config uses `n8n-gemma`) | Options: `n8n-gemma` (local Gemma through n8n), `llamacpp` (local llama-server directly), `claude-cli`, `anthropic`, `openai-compat`, `offline-rules` (tests only; NOT a model). |
| `model` | `sonnet` | A label for `n8n-gemma` and `llamacpp`; the model name for the cloud providers. |
| `n8n_url` / `path` | `http://127.0.0.1:5678` / `/webhook/frankenstein/gemma` | The n8n webhook that `n8n-gemma` calls. |
| `url` | `http://127.0.0.1:8090` | The llama-server that `llamacpp` calls. |
| `timeout_s` | 300 | How long one coordinator call may take. |
| `max_tokens` | 3072 | The output cap for `n8n-gemma` and `llamacpp`. |
| `max_rechecks` / `max_recheck_rounds` | 3 / 1 | The review policy for event-brief mode. |

## `models`, `generation`, `ocr`, `illustration`

| key | default | what it does |
|---|---|---|
| `models.text` / `models.image` | `qwen2.5:1.5b-instruct` / `qwen3-vl:2b-instruct` | The Ollama models that workers use in event-brief mode. |
| `generation` | temperature 0, seed 42, num_ctx 2048, num_predict 1024, keep_alive 24h | Sent with every job, so every machine uses the same settings. `cache_prompt` is also read for LAN devices. |
| `generation_by_capability` | `{"image": {"num_ctx": 4096}}` | Per-capability overrides. A scanned image needs a bigger context window. |
| `ocr.det` / `ocr.rec` | `PP-OCRv6_tiny_det` / `PP-OCRv6_tiny_rec` | The model folders under `models/ocr/` on the OCR machine. |
| `illustration.enabled` | true | Turns the optional illustration job on or off. The cluster config sets false. |

## Environment variables

| variable | used by | what it does |
|---|---|---|
| `FRANK_CONFIG` | dispatcher | Path to the config file. |
| `FRANK_COORD_PROVIDER` / `FRANK_COORD_MODEL` | dispatcher | Override `coordinator.provider` and `coordinator.model`. |
| `FRANK_TEXT_MODEL` / `FRANK_IMAGE_MODEL` | dispatcher | Override `models.text` and `models.image`. |
| `FRANK_DEVICES` | dispatcher | Path to the devices file. `none` turns the LAN devices off (tests). |
| `FRANK_UI_PASSWORD_FILE` | dispatcher | Path to the password hash. `none` turns the login off (tests only). |
| `FRANK_N8N_WEBHOOK_KEY` | dispatcher, tools | The dispatcher key: n8n webhooks require it, and machines send it as `X-Frankenstein-Key`. If it isn't set, it is read from `secrets/dispatcher-webhook.key`. `FRANK_DISPATCHER_KEY` is also accepted. |
| `FRANK_N8N_URL` | dispatcher | Overrides the n8n address. |
| `FRANK_RELAY` | dispatcher | `n8n` (default) or `direct`. In direct mode, the dispatcher calls devices itself, using `FRANK_KEY_<DEVICE>`. |
| `FRANK_GEMMA_KEY` | `llamacpp` provider | The bearer key for llama-server. |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENAI_BASE_URL` | cloud providers | Only needed for those providers. |
| `FRANK_DISPATCHER`, `OLLAMA_URL` | worker.py | The dispatcher and Ollama addresses for a worker. |

## Example: `config/frankenstein.cluster.json`

```json
{
  "dispatcher": {
    "max_active_jobs_per_machine": 1,
    "trust_proxy": true,
    "allowed_hosts": [".ngrok-free.app", ".ngrok.app", ".ngrok-free.dev", ".ngrok.dev"]
  },
  "coordinator": {"provider": "n8n-gemma", "model": "gemma-4-E2B-it-Q4_K_M", "timeout_s": 600},
  "illustration": {"enabled": false}
}
```
