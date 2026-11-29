# Status (2026-11-28)

> **Test data removed (2026-11-29, on request):** all old run records (`runs\`), every benchmark result file
> (`bench\results\`), the rejected plans and the one-machine test configuration (`config\devices.test.json`) were deleted.
> The numbers below are kept as they were recorded, but the files they cite no longer exist. `tools\local_cluster.py`
> needs a `config\devices.test.json` again before it can be used. New runs and benchmarks recreate `runs\` and `bench\results\`.

## Cluster mode: n8n + local Gemma 4 + six LAN devices

Built on **this laptop only**: the Surface, which is the PP-OCRv6 device. The other six devices are not reachable from
here (campus Wi-Fi isolates clients), and n8n does not install here: its native module `isolated-vm` has no
Windows-ARM64 build for Node 26, and n8n supports Node 20–24.

### Verified on this laptop
| what | evidence |
|---|---|
| PP-OCRv6 OCR service (REAL) | `services/ocr_server.py`: bearer-protected (401 without a key), 19 text boxes in about 0.21 s per demo form, reached through the relay |
| Device layer: authentication, concurrency, deadlines, retries, failure | `py tests/test_devices.py` 15/15: config with secrets rejected; requests without a key get 401; 6 jobs split across 2 devices that overlap in time but run one job at a time per device; a job past its deadline is re-queued; a device killed mid-batch is marked offline and its job finishes on the other device without using up an attempt; findings committed once |
| n8n workflows (files) | `tools/build_n8n.py` writes one importable workflow, `n8n/frankenstein.json`, with the device-call, Gemma and run webhooks: no dangling links, no secrets in the exports, every Code node parses. The device router rejects unknown devices and paths outside the allow-list. The plan check (`n8n/plan_check.js`, run with Node) catches unknown units, bad capabilities, unknown schemas, empty tasks and cycles |
| Dispatcher ↔ n8n protocol | Exercised against the **n8n emulator** (`tools/n8n_emulator.py`: same webhooks, same header-auth, same routing and plan check): **not n8n itself** |
| End-to-end demo through the emulated n8n webhook | Run `1128-185840-ca8c`, scanned-form demo packet: 22 jobs on 5 test devices (3 OCR on the real service, 9 extractions and 9 summaries on Ollama stand-ins, 1 MiniLM retrieval on a stub). Process overlap 69.6 s; **physical overlap 0 s**, because only one real device is in the test. The n8n plan check rejected four invented jobs from the stand-in coordinator. The **stand-in** coordinator (Qwen2.5-1.5B via Ollama, *not* Gemma) could not produce a valid review or brief, so the labelled rule-based fallback ran: 4/6 brief checks. This says nothing about Gemma |
| Smoke-test harness | `tools/smoke_test.py` on the test rig: OCR **REAL PASS**. Text, summarize, check, embed, image and the coordinator path PASS on **stand-ins or simulated** devices. Coder correctly FAILS on its simulated stub (canned code fails the unit tests). Every endpoint refused a request without a key |
| Tests still green | `tests/test_workflow.py` 36/36, `tests/test_faults.py` all pass |
| Benchmark code path (subset mode) | `bench/results/20261128-192617-scored-TEST-RIG-stand-ins.md`. No device runs the mixed batch, so both legs used the same 16 text units (10 scans excluded and listed). Solo 66 s, "cluster" 70 s, 11/16 pages in both: **about 1.0×, as expected**, because only one test device serves Qwen extraction. These are stand-in numbers, not a cluster measurement |

Bugs found and fixed while testing:
- A reasoning-reply parser returned the inner JSON object instead of the final answer.
- A dead device used up a job's attempts in seconds, because each failed call counted as a check-in. It is now marked down at the first connection failure, and the job's attempt is refunded.
- Calibration jobs failed on devices.
- A coordinator failure killed the run. The run now continues with a labelled rule-based fallback.
- **Benchmark fairness:** in the solo leg the dispatcher queued summaries for a paused device and waited up to 120 s for them inside the measured extraction window. That produced a fake 2× "speedup" (kept as `bench/results/*-REJECTED-stub-summary-timing-bug.*`). Paused devices no longer count, the extraction clock stops at the end of extraction, and benchmark runs add no summaries.

### Verified live on the real setup (2026-11-29, shared campus network)
- **Main laptop:** n8n installed (Node 22). The 8 Frankenstein credentials were imported; the 3 workflows were imported and published.
- **Gemma:** `ggml-org/gemma-4-E2B-it-GGUF:Q4_0` on llama-server, bound to 127.0.0.1:8090, with the key from `secrets\main.key`.
  - It was first started without the key: the smoke test caught this (HTTP 400 instead of 401). It was fixed by restarting with the key; it now answers 401 without it.
- **The OCR laptop (Surface):** the PP-OCRv6 service on 8070, with its rotated key. The firewall allows only the main laptop.
- **`tools/smoke_test.py --only ocr,coordinate` on the main laptop: both PASS, both REAL, through n8n.**
  - Gemma returned schema-valid JSON in 30 s.
  - OCR read 19 boxes in 0.21 s.
  - Both refuse requests without a key (401).
- **Watch:** Gemma generated about 15 tok/s, and a 5-token reply came back empty (token limit reached), which suggests thinking tokens. If the plan, review or brief are slow or empty, add `--reasoning-budget 0`.

### Combined n8n workflow (2026-11-29, main laptop)
- The three workflows are now **one**, "Frankenstein" (`n8n/frankenstein.json`), with the device-call, gemma and run webhooks. The old split workflows are kept in n8n but unpublished.
- Device addresses moved to the `10.82.x.x` campus network (`config/devices.json`). win10-sd serves images on **8080**, not 8060.
- Node credentials come from `config/n8n_auth.json` (ids and names only, no secrets), matching what works live. Most chat services use the hand-made "Bearer Auth account N" credentials, not the OpenAI credentials from `make_keys.py`.
- `tools/smoke_test.py` through n8n: **6/8 PASS, all REAL**. Gemma, qwen, lfm-instruct, coder (it answers, but its code fails the unit tests), OCR and SD-Turbo pass, and each refuses requests without a key.
  - **pi5/minilm:** the bearer key is accepted, but port 8081 returns 404 for `/v1/embeddings`. That port is not running `services/embed_server.py`.
  - **win10-think:** 10.82.235.141:8080 is not reachable.

### Still needs live verification
1. **n8n itself:** importing the credentials and the three workflows, activating them, and running them on the main laptop (Node 22/24 or Docker).
2. **Gemma 4 E2B Q4_K_M** on the main laptop: plan, review, focused rechecks and brief quality; RAM under the 25 GB limit with n8n running; the right `-c`.
3. **Every LAN device:** Pi 5 (Qwen2.5-1.5B, MiniLM), Debian (LFM2.5-Instruct), Win 11 coder (Qwen2.5-Coder), Win 10 (LFM2.5-Thinking), Win 10 (SD-Turbo via OpenVINO; the `optimum` and `fastsdcpu` backends are written but not run). Run `py tools/smoke_test.py` with `config/devices.json`.
4. **Two physical workers with overlapping inference times:** the board measures physical overlap per device id; simulated devices never count.
5. **Benchmarks:**
   - The solo-vs-cluster scored batch on the real devices. No single device can run the mixed batch, so the shared text subset is used and stated.
   - The full mixed batch on the cluster.
   - The same-model tokens/s batch. It needs Qwen2.5-1.5B on two or more devices: see the placement note in [docs/DEVICES.md](docs/DEVICES.md).
6. **Placement by measured performance:** RAM and acceleration of the two Windows devices whose RAM wasn't given; tokens/s per device from the smoke test.

---

# Earlier single-laptop worker mode

Hardware available today: **one** laptop: a Microsoft Surface Laptop 7th Edition (Snapdragon X Elite
X1E80100, 12 cores, **16 GB**, Windows 11 ARM64, CPU inference). It runs Ollama 0.40.19 with `qwen2.5:1.5b-instruct`
(Q4_K_M, digest 65ec06548149). Its network is campus Wi-Fi (`ubcsecure`), which blocks laptop-to-laptop traffic.
**No 4 GB laptop has been tested yet.**

## Measured on real hardware (one laptop, labeled solo)

Benchmark `bench/results/20261128-175308-club.md` (`py bench/bench.py --packet club`):
- 24-unit club packet, run from a frozen plan of 24 jobs (`bench/frozen_plan_club.json`)
- worker started with `--caps text`
- ctx 2048, temperature 0, seed 42
- one active job per laptop
- coordinator `claude-sonnet-5-5` through the Claude CLI

| metric | solo (this laptop) |
|---|---|
| correct pages / min | **9.95** (21 correct pages / 126.65 s warm extraction) |
| page accuracy | 21/24 (88%); fields 97/100; explicit nulls 46/47 |
| cold model load (after unload) | 0.79 s Ollama load (1.77 s first call); **not included** in warm time |
| warm extraction wall | 126.65 s (about 5.3 s per page) |
| peak whole-system RAM | 12.19 / 15.6 GB, but this is the whole machine, including the browser and other apps (11.7 GB before the worker started). Ollama reports the model itself at **1.04 GiB** at ctx 2048 |
| retries | 0 re-attempts, 0 JSON retries, 0 full context windows, 0 reloads during the batch |
| context use | largest prompt 388 tokens of 2,048 |
| code checks | 162 run, 7 failed, 8 escalations to the coordinator |
| end-to-end to the event brief | **195.5 s** (cloud plan 22 · local extraction 123 · cloud review 17 · brief 33) |
| escalations (e2e run) | 8: 6 open decisions, 2 resolved (emails changing the doors and catering times); 0 rechecks requested |
| event-brief checks (answer key) | **7/7**: venue access conflict with both pages cited; schedule starts ≥ 17:30; Noor's blank availability; February 30 flagged; budget total flagged; every item cited; all citations resolve |
| output tok/s (12 matched jobs) | 56.6 aggregate, 58.7 generation |

Wrong pages:
- `email_thread.txt#m4`: in the throughput run the model copied "7:30 p.m." into several time fields. The new
  `time_reused` check flags this.
- `event_notices.txt#s1`: the room was given as "Birch Room at Larchmont Community Centre". The answer key is strict.
- `event_notices.txt#s2`: the event-name quote did not contain the value.

An earlier live run (`runs/1128-173652-23a4`) got 21/24 pages and 7/7 brief checks in 222 s. The live demo shows the
same escalation flow.

## OCR for scanned pages: PP-OCRv6 tiny on this laptop (measured)

This laptop is the OCR laptop. PP-OCRv6 tiny (PaddleOCR 3.7, June 2026; Apache-2.0) runs from the official ONNX weights
(`PaddlePaddle/PP-OCRv6_tiny_det_onnx` 1.8 MB, `PP-OCRv6_tiny_rec_onnx` 4.5 MB) on onnxruntime 1.32 for ARM64. It runs
through our own wrapper, `frankenstein/ocr_ppocr.py`. Neither PaddlePaddle nor the `paddleocr` package installs on
Windows ARM64: there is no PaddlePaddle wheel, and `pyclipper` needs the MSVC build tools. Setup is `scripts/setup_ocr.ps1`.

- **Load and speed:** 0.13–0.19 s to load. About **0.19 s per scanned form** (detection about 0.1 s, recognition about
  0.09 s), compared with about 35 s per form for the 2B vision model it replaces.
- **Reading quality, all 13 forms** (after the digit fix below): every handwritten time read correctly, both blank forms
  read as blank, 12/13 names exact. "OwenFitzgerald" lost its space; "IvY" has the wrong case, which the scorer accepts.

Benchmark on the 26-unit scanned-form packet (`bench/results/20261128-182037-scored.md`), solo, compared with the earlier vision-model run:

| | OCR + text model (now) | 2B vision model (earlier, ctx 4096) |
|---|---|---|
| correct pages / min | **7.22** | 2.36 |
| warm extraction wall | **150 s** | 508 s |
| page accuracy | 18/26 (69%) | 20/26 (77%) |
| scanned forms correct | 8/10 | 10/10 |
| end-to-end | 260 s, 5/5 brief checks | 589 s, 5/5 |

Both form misses in that run were OCR slips:
- "10PM" was read as "1OPM", and the 1.5B model turned it into 12:00. The code check did flag that the quote doesn't contain the value.
- "Owen Fitzgerald" was read without its space.

The first slip is now fixed. Letters that look like digits are corrected inside numbers and times, including just before
AM/PM, and the raw OCR text is kept. That fix came **after** the benchmark; re-reading the 10 forms gives every time
right. The benchmark has not been re-run, so the table shows the numbers as measured. The six wrong email and venue pages
are the same as in the vision run: they are text-model errors, not OCR errors.

The scanned-form demo packet ran end to end in **110 s**, with 6/6 brief checks. That run found a second bug, also fixed:
a recheck of Jordan's blank availability answered with Jordan's phone number, and the phone number replaced the correct
blank. A recheck value that fails a code check can no longer replace the original.

## Validated (tests, no models, no cloud; SIMULATED workers, offline-rules test mode)

`py tests/test_workflow.py`: **36/36 pass** (including: OCR failing for good fails the page's extraction job instead of hanging). `py tests/test_faults.py`: **all pass**.

- **Date check:** rejects February 30, 2027 and February 29, 2027. Accepts February 29, 2028. Catches "Friday, March 6, 2027", which is a Saturday.
- **Calculator:** flags budget page 2 (105.99 vs 115.99) and accepts page 1.
- **Quote check:** rejects a near-match quote whose time was changed.
  - This was a real weakness. Before the fix, fuzzy matching accepted "4:00" quoted where the source said "5:00".
- **Conflicting sources:**
  - The venue access conflict (p1 17:00 vs p2 17:30), setup before access, the impossible date and the wrong total are
    each escalated with a reason.
  - Routine verified facts are not escalated.
  - The brief must cite both sides of every open decision.
- **Unavailable image worker:** the document run finishes and the brief shows the illustration as *unavailable*, with
  the reason, in each case:
  - no image worker
  - an image worker that fails its RAM preflight (it never offers the capability)
  - an image worker that goes offline mid-job (the lost attempt is in the job history)

  A healthy image worker that connects later completes the queued job.
- **Disconnects:** retries, late results and duplicate results never record a finding twice.

## Not measured yet

1. **Two physical laptops, and the one-vs-two speedup.** Only one machine exists, so the cluster leg was *not run*.
   With one active job per laptop, a second process on the same laptop cannot overlap, so there is no simulated
   substitute. To measure it, connect laptop B and run `py bench/bench.py --packet club`. The cluster column is labeled
   REAL only when two machine ids take part.
2. **4 GB laptops.** RAM peak, load time and pages per minute on the actual retired laptops. Expect slower extraction
   than the Snapdragon; the 1.04 GiB model leaves roughly 2–2.5 GB for the OS on a 4 GB machine. Run the worker with
   `-Caps text` and Ollama with `OLLAMA_NUM_PARALLEL=1 OLLAMA_MAX_LOADED_MODELS=1`.
3. **OCR on another laptop.** OCR has run only on this Snapdragon laptop. A second OCR laptop, or an x86 one, would need `setup_ocr.ps1` and its own preflight.
4. **Real image generation.** Only the SIMULATED mock image backend has run. No image model was downloaded. Before the
   live demo, start the image worker with a real `--illustrate-cmd` and read its preflight line: PASS or FAIL, seconds,
   peak RAM. On a 4 GB laptop that is also running the text model, expect FAIL. That is the intended outcome: the brief
   then shows the illustration as unavailable.
5. **The LAN path.** The dispatcher has only been bound to 127.0.0.1 here. It needs the firewall rule from the README.
6. **macOS or Linux workers,** and the `anthropic` and `openai-compat` coordinator providers. They are written but not exercised.

## Superseded or rejected measurements (kept for transparency)
- `bench/rejected_frozen_plan_club_skipped_units.json`: the coordinator left out the 3 budget pages, because the
  benchmark question did not mention the budget. Now:
  - the benchmark asks a per-packet question that covers the budget;
  - plan validation adds a job for any page a plan skips.
- `bench/results/20261128-155809-scored.*` and `*-prompt-v1-example-leak.*`: the earlier vision-packet benchmark at
  ctx 4096. Its "cluster" column was two processes on one laptop, labeled SIMULATED. It no longer applies, because the
  dispatcher now allows one job per laptop.

## To finish when laptop B arrives (about 30 min)
1. Put both laptops on the same hotspot. On laptop A, add the firewall rule from the README, then run
   `.\scripts\start_dispatcher.ps1` and `.\scripts\start_worker.ps1 -Dispatcher http://127.0.0.1:8700 -Ocr` (laptop A does the OCR).
2. On laptop B, install Python and Ollama, copy `frankenstein/` and `scripts/`, and run
   `.\scripts\start_worker.ps1 -Dispatcher http://<A-ip>:8700 -Label "laptop B"`. The script pulls the model.
3. On `/board`, check for two machine cards. Then run `py -m frankenstein.submit --packet club` and confirm physical
   overlap > 0 s on the board's timeline.
4. Run `py bench/bench.py --packet club` (about 10 min), then update the table above with the solo and cluster columns.
