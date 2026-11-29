# Frankenstein cluster: devices, placement and startup

One main laptop runs **n8n**, **Gemma 4 E2B** (llama.cpp) and the dispatcher with the job board. The LAN devices
serve the other seven model capabilities over **authenticated HTTP**. All inference stays on the LAN.

```
 organizer ──► n8n "run event packet" webhook ──► dispatcher (queue, deadlines, retries, code checks, board :8700)
                                                     │ every model call goes back through n8n:
                         n8n "Gemma" workflow ◄──────┤  plan / review (rechecks) / event brief  ──► Gemma llama-server :8090
                         n8n "device call" workflow ◄┘  one job → one device, key from the n8n credential
                                    │
   pi5: Qwen2.5-1.5B :8080 + MiniLM :8081   debian4: LFM2.5-Instruct :8080   win10-think: LFM2.5-Thinking :8080
   win11-coder: Qwen2.5-Coder :8080         win11-ocr: PP-OCRv6 :8070        win10-sd: SD-Turbo :8060
```

## Placement (configurable: `config/devices.json`)

| device | RAM | role / models | why |
|---|---|---|---|
| main laptop (Win 11) | 31.9 GB, ~6 GB free | n8n, **Gemma 4 E2B Q4_K_M** (about 3.4 GB), dispatcher | E4B (about 5.4 GB) would leave no headroom next to n8n in 6 GB |
| Raspberry Pi 5 | 16 GB | **Qwen2.5-1.5B-Instruct** (text extraction) + **all-MiniLM-L6-v2** (retrieval) | the most free RAM of the small devices; MiniLM is tiny |
| Debian box | 4 GB DDR3 | **LFM2.5-1.2B-Instruct** (summaries) | the smallest model on the smallest device; summaries are optional, so they never block a run |
| Win 11 (coder) | ? | **Qwen2.5-Coder-1.5B** | separate coding smoke test |
| Win 11 Surface Laptop 7 | 15.6 GB, Snapdragon X Elite | **PP-OCRv6 tiny** (about 0.2 s per form, measured) | ONNX Runtime on ARM64; PaddleOCR itself does not install on Windows ARM64 |
| Win 10 | 32 GB | **SD-Turbo** (`rupeshs/sd-turbo-openvino`, OpenVINO) | the most RAM, for the image pipeline |
| Win 10 | ? | **LFM2.5-1.2B-Thinking** (Gemma's focused rechecks) | reasoning model kept off the extraction path |

**For the benchmark:** comparing one device with the cluster needs the same text model on two or more devices. Add a
second `llama-server` with `qwen2.5-1.5b-instruct-q4_k_m.gguf` on port **8082** to the devices with RAM to spare:
**win10-sd** (32 GB), **win11-ocr** (16 GB) and **pi5**, which already has it. Add each one to `devices.json` as
`{"name": "qwen", "kind": "llama_chat", "capability": "text", "port": 8082, ...}`. Rerun `py tools/smoke_test.py`, which
records tokens/s per device, and keep the placement the measurements support.

## 1. Keys (main laptop, once)
```powershell
copy config\devices.example.json config\devices.json
```
Set each device's `host` in `config\devices.json`. Then:
```powershell
py tools\make_keys.py
```
This writes one random key per device to `secrets\<device>.key`, plus `secrets\dispatcher-webhook.key` and
`secrets\n8n-credentials.json`. No key is printed. Copy each `.key` file to its device only, for example on a USB stick
or with `scp`. Never paste keys into chat, a config file or a workflow.

## 2. Devices (each with its own key file)

llama.cpp devices use `--api-key-file`. Without the key, every endpoint except `/health` answers **401**.
- **Pi 5:**
  ```bash
  llama-server -m qwen2.5-1.5b-instruct-q4_k_m.gguf --host 0.0.0.0 --port 8080 --api-key-file ~/pi5.key -c 4096 -t 4 --jinja
  ```
  MiniLM: either `llama-server -m all-MiniLM-L6-v2-Q8_0.gguf --embeddings --pooling mean --host 0.0.0.0 --port 8081 --api-key-file ~/pi5.key`,
  or keep the existing ONNX model behind `FRANK_SERVICE_KEY=$(cat ~/pi5.key) python3 -m services.embed_server --model-dir ~/all-MiniLM-L6-v2 --port 8081`.
- **Debian (4 GB):**
  ```bash
  llama-server -m LFM2.5-1.2B-Instruct-Q4_K_M.gguf --host 0.0.0.0 --port 8080 --api-key-file ~/debian4.key -c 2048 -t 2 --jinja
  ```
- **Win 11 coder:**
  ```powershell
  llama-server.exe -m qwen2.5-coder-1.5b-instruct-q4_k_m.gguf --host 0.0.0.0 --port 8080 --api-key-file win11-coder.key -c 4096 --jinja
  ```
- **Win 10 thinking:**
  ```powershell
  llama-server.exe -m LFM2.5-1.2B-Thinking-Q4_K_M.gguf --host 0.0.0.0 --port 8080 --api-key-file win10-think.key -c 4096 --jinja
  ```
  The dispatcher reads the final JSON after the reasoning, whether it arrives as `reasoning_content` or inside `<think>`.
- **Win 11 OCR (this Surface):** run `.\scripts\setup_ocr.ps1` once, then:
  ```powershell
  $env:FRANK_SERVICE_KEY = (Get-Content secrets\win11-ocr.key -Raw).Trim()
  ```
  ```powershell
  & "$env:LOCALAPPDATA\frankenstein-ocr\venv\Scripts\python.exe" -m services.ocr_server --port 8070
  ```
- **Win 10 SD-Turbo:** in the Python environment that already runs `rupeshs/sd-turbo-openvino`, which needs `optimum[openvino]` and `diffusers`:
  ```powershell
  $env:FRANK_SERVICE_KEY = (Get-Content win10-sd.key -Raw).Trim()
  ```
  ```powershell
  python -m services.sd_turbo_server --backend optimum --model rupeshs/sd-turbo-openvino --port 8060
  ```
  If FastSD CPU is serving the model, start its API (`python src/app.py --api`) and use `--backend fastsdcpu --upstream http://127.0.0.1:8000`.

Allow each port through the device's firewall for the main laptop's address only, if the OS supports it.

## 3. Main laptop
1. **Gemma**, bound to localhost because only n8n calls it. Model:
   [`gemma-4-E2B-it-Q4_K_M.gguf`](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/blob/main/gemma-4-E2B-it-Q4_K_M.gguf),
   or `llama-server -hf <repo>:Q4_K_M` if the laptop already has it cached.
   ```powershell
   llama-server.exe -m gemma-4-E2B-it-Q4_K_M.gguf --host 127.0.0.1 --port 8090 --api-key-file secrets\main.key -c 12288 --jinja -ngl 0 --device none
   ```
   `-ngl 0 --device none` keeps it on the CPU. Without them, llama-server exits silently while loading the model on this laptop.
   Check RAM after a full run (Task Manager). If the laptop goes past its 25 GB limit, drop to `-c 8192`.
2. **n8n.** It needs Node 20–24 LTS (not Node 26), or use Docker. Install it with:
   ```powershell
   npm install -g n8n
   ```
   Import the credentials, then **delete the file**:
   ```powershell
   n8n import:credentials --input=secrets\n8n-credentials.json
   ```
   Build the workflows from your device config, then import them:
   ```powershell
   py tools\build_n8n.py
   ```
   ```powershell
   n8n import:workflow --input=n8n\frankenstein.json
   ```
   Start n8n without saving successful executions, so prompts don't fill its database:
   ```powershell
   $env:EXECUTIONS_DATA_SAVE_ON_SUCCESS = "none"; n8n start
   ```
   In the n8n editor, open the **Frankenstein** workflow (all three webhooks: device-call, gemma, run). Confirm each node shows its credential, then **activate** it. If the older split "Frankenstein ·" workflows are still active, deactivate them first: they use the same webhook paths.
3. **Dispatcher and job board:**
   ```powershell
   .\scripts\start_main.ps1     # or scripts\start_main.cmd where PowerShell scripts are blocked (it also restarts by itself)
   ```
   The board is at `http://<main-ip>:8700/`. Each device card turns green when its `/health` answers.
4. **Smoke test** (all seven capabilities plus Gemma, through n8n). The coding and image tests run here, separately from the event demo:
   ```powershell
   $env:FRANK_N8N_WEBHOOK_KEY = (Get-Content secrets\dispatcher-webhook.key -Raw).Trim(); py tools\smoke_test.py
   ```
5. **Demo:** send the packet through n8n:
   ```powershell
   Invoke-RestMethod -Method Post http://127.0.0.1:5678/webhook/frankenstein/run -Headers @{ "X-Frankenstein-Key" = $env:FRANK_N8N_WEBHOOK_KEY } -ContentType application/json -Body '{"packet":"demo","question":"Propose an event schedule that accounts for the venue rules and volunteer availability. Flag open decisions."}'
   ```
   Or from the main laptop: `py -m frankenstein.submit --packet demo`, then watch it on `/board`.
6. **Benchmark:**
   ```powershell
   py bench\bench.py --packet scored
   ```
   - It runs the fastest compatible device alone, then the cluster, on the same frozen plan, with Gemma on the main laptop in both legs.
   - If no single device can run the full mixed batch, both legs use the shared text subset and the report says so. The full mixed batch is then reported separately as `cluster_full`.
   - The tokens/s leg uses the same text model on every device that serves `text`.

## Where the keys live
- n8n's encrypted credential store: "Frankenstein <device>" (`Authorization: Bearer …`) and "Frankenstein dispatcher webhook".
- Each device holds only its own key file.
- Workflow exports reference credentials by id and name only (`tools/build_n8n.py` checks this).
- Successful executions are not saved. Request logs from the services show only method, path, status and time.

## Testing on one machine (no LAN, no n8n)
`py tools/local_cluster.py` starts `config/devices.test.json`:
- the **real** OCR service;
- **stand-in** devices that forward to this machine's Ollama (labelled STAND-IN);
- **simulated** devices (MiniLM, Coder, SD) that return canned output (labelled SIMULATED);
- an **n8n emulator** with the same webhook contract;
- the dispatcher.

Simulated devices never count as physical machines in the overlap figures.
