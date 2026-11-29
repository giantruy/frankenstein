# Main laptop: teammate checklist

> **Easier:** run `setup.cmd` (Windows) or `./setup.sh` (macOS, Linux), pick **Main laptop**, and the guide does
> steps 2–5 for you. The manual steps below are for reference and troubleshooting.

The main laptop runs **n8n**, **Gemma 4 E2B** and the **dispatcher + job board**.
You need two zips from the OCR laptop's owner (the person who ran `tools\make_keys.py`):
- `Frankenstein-share.zip`: the code. No secrets in it.
- `Frankenstein-main-keys.zip`: three key files for this laptop. Keep it private, and delete it after step 2.

## 1. Unpack
Unzip `Frankenstein-share.zip`, for example to `C:\Frankenstein`. Then unzip `Frankenstein-main-keys.zip` **into that same folder**, so you get `C:\Frankenstein\secrets\main.key`, `secrets\dispatcher-webhook.key` and `secrets\n8n-credentials.json`.

Every command below runs in PowerShell, from that folder:
```powershell
cd C:\Frankenstein
```

## 2. n8n: keys and workflows (once)
n8n must be installed already (`n8n --version` works). Stop n8n if it is running (Ctrl+C in its window), then run:
```powershell
.\scripts\setup_main.ps1
```
The script:
- checks Node, n8n, Python and the files;
- imports the device keys into n8n's encrypted store, then deletes `n8n-credentials.json`;
- imports and activates the **Frankenstein** workflow (one workflow with the device-call, Gemma and run webhooks), and unpublishes the older split "Frankenstein ·" workflows if they exist.

If it reports something MISSING, it prints how to fix it.

## 3. Gemma
1. Get `llama-server.exe`: the official llama.cpp Windows release (CPU x64 build) from github.com/ggml-org/llama.cpp/releases.
2. Get the model: `gemma-4-E2B-it-Q4_K_M.gguf`, about 3.4 GB (see docs/DEVICES.md for the link). If Gemma 4 E2B is already on this laptop, use that file.
3. Start Gemma in its own window, and leave it open:
   ```powershell
   .\scripts\start_gemma.ps1 -Model C:\models\gemma-4-E2B-it-Q4_K_M.gguf -Server C:\llama.cpp\llama-server.exe
   ```
4. Check it:
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8090/health
   ```

## 4. n8n
Start n8n in its own window, and leave it open:
```powershell
$env:EXECUTIONS_DATA_SAVE_ON_SUCCESS = "none"; $env:N8N_SECURE_COOKIE = "false"; n8n start
```
Open http://localhost:5678 and check that the **Frankenstein** workflow shows **Active**. In it, click two or three "Call …" HTTP nodes: each should show an OpenAI credential such as "Frankenstein win11-ocr · OpenAI API". If one is blank, choose it from the list and save.

## 5. Dispatcher and job board
In its own window, and leave it open:
```powershell
.\scripts\start_main.ps1
```
Where PowerShell scripts are blocked, use `scripts\start_main.cmd` instead (it also restarts the dispatcher by itself
if it stops). The chat is at http://localhost:8700/ and the machines at http://localhost:8700/board: every device that
answers turns green. The OCR device should already be green.

Optional, in their own windows:
- **Web search:** `scripts\start_web.cmd` (DuckDuckGo; see the README for SearXNG or Brave).
- **Password for the web UI** (once): `py tools\set_password.py`. Without one, anyone on the network can use the chat.

## 6. Check the OCR device from here
```powershell
curl.exe http://<ocr-device-ip>:8070/health
```
If this doesn't answer, the OCR laptop needs the firewall rule on the Surface (it allows only this laptop's IP).

## 7. Smoke test and demo
Smoke test (all capabilities that are online, through n8n):
```powershell
$env:FRANK_N8N_WEBHOOK_KEY = (Get-Content secrets\dispatcher-webhook.key -Raw).Trim(); py tools\smoke_test.py
```
Demo (scanned-form packet), sent through n8n:
```powershell
Invoke-RestMethod -Method Post http://127.0.0.1:5678/webhook/frankenstein/run -Headers @{ "X-Frankenstein-Key" = $env:FRANK_N8N_WEBHOOK_KEY } -ContentType application/json -Body '{"packet":"demo","question":"Propose an event schedule that accounts for the venue rules and volunteer availability. Flag open decisions."}'
```
Watch it on the board. Share `runs\_smoke\smoke-*.md` and any error messages.

## When device addresses change
When `config\devices.json` changes (new addresses or devices): Then rebuild and re-import the workflows: stop n8n, run the two commands below, and start n8n again.
```powershell
py tools\build_n8n.py
```
```powershell
.\scripts\setup_main.ps1 -WorkflowsOnly
```

## Windows that stay open on this laptop
1. Gemma (`start_gemma.ps1`)
2. n8n (`n8n start`, or `n8n.cmd start` where PowerShell scripts are blocked)
3. Dispatcher and web UI (`start_main.ps1` / `start_main.cmd`)
4. Web search, if used (`start_web.cmd`)

Day-to-day operation (data, backups, restarts, disk space): [ARCHITECTURE.md](ARCHITECTURE.md#operations).
