# Master Prompt: Frankenstein Hackathon Keynote (BCHacks, theme AFTERLIFE)

Paste everything below the line into an AI coding assistant. Replace every `[FILL: ...]` with your real information before sending, or leave it and the assistant must keep it as a visible placeholder.

---

## ROLE

Act as an award-winning presentation designer, creative director and senior frontend developer. Build a premium, 15-slide, interactive HTML keynote for a hackathon judging session. It must feel like a professionally art-directed technology launch, not a student slideshow or a generic AI-generated template.

## HARD RULES ABOUT CONTENT

1. Use only the project facts in section 1. Do not invent features, numbers, benchmarks, users, testimonials, prices, market sizes or team details.
2. Anything marked `[FILL]` or missing must appear as a clearly styled placeholder box (dashed border, monospace label such as `[PLACEHOLDER: benchmark results]`). Never replace a placeholder with made-up content.
3. Keep copy short. One idea per slide. Plain verbs, sentence case, no filler.

## 1. PROJECT FACTS (source of truth)

**Name:** Frankenstein
**Event / theme:** BCHacks, theme AFTERLIFE: retired laptops put back to work as a small AI cluster.
**One-line pitch:** Retired laptops, put back to work as a small AI cluster. [FILL: your own pitch if different]

**The question the demo answers:** Can two retired 4 GB laptops extract correct, cited facts from the same batch of documents faster than one laptop can?

**User and problem:** A student club organizer drops in a messy packet: emails, a venue PDF, event notices, budget pages, volunteer sign-ups. The documents contradict each other. Real examples from the demo packet (all fictional data):
- Venue booking says access 5:00 p.m.; a facilities update says Saturday access 5:30 p.m.
- A poster draft is dated February 30, 2027.
- Budget page 2 items add to $105.99 but the stated total is $115.99.
- A volunteer's availability is blank.
- Email thread changes doors and catering times; setup is 5:00 p.m.

**Solution:** Each laptop keeps a small local model warm (qwen2.5:1.5b-instruct, Q4_K_M, CPU only) and pulls one page or passage at a time from a shared queue. Code checks the routine facts. Only what needs judgment goes to a configurable cloud coordinator. The result is an event brief that cites its sources and lists open decisions.

**How a run works:**
1. Plan (cloud coordinator): one job per unit (task, capability, output schema, dependencies). Code validates the plan.
2. Extract (laptops in parallel): idle workers pull the oldest ready job. One active inference job per physical laptop. 2,048-token context, model kept loaded. Each field returns a value (or explicit null) plus a supporting quote. Findings record source file, unit (#p2 page, #m4 message, #s3 passage), value as written, normalised value and quote. A worker silent for 20 s goes offline and its job is re-queued; results commit once.
   - Scanned pages: an OCR job (PP-OCRv6 tiny, about 1.5M parameters, ONNX Runtime) reads text boxes, then a text job extracts from the OCR text. About 0.2 s per form instead of about 35 s with a 2B vision model, and no 1.9 GB model on any laptop.
3. Code checks (no cloud): `quote_in_source`, `value_in_quote`, `calendar_date` / `weekday` (catches February 30 and wrong weekdays), `clock_time` ("10 days" in a time field), `totals` (line items vs stated total), `time_reused` (one time copied into several activities).
4. Escalate only what needs judgment, by a fixed policy identical in every run:
   - To the coordinator: sources that disagree, an email that breaks a venue rule, a document that fails a check. Each escalation carries its reason, worker outputs and original excerpts.
   - To a local recheck: weak evidence (failed quote or time check) and blank required fields.
   - Accepted by code, no cloud call: everything else.
   - Coordinator may request at most 3 rechecks in one round; code checks then re-run.
5. Event brief (cloud): key facts, schedule, open decisions (both sources cited), questions. Dispatcher validates: every citation resolves to an openable source; no activity before the latest access time or after teardown; every open decision and missing required field appears. One repair round, then warnings.
6. Optional illustration job. It never blocks the batch, and is shown as pending or unavailable with a reason if no capable worker exists.

**Architecture:** Organizer (browser) uploads and asks a question. Dispatcher on laptop A: ingest to units, queue, dependencies, leases, one active job per laptop, heartbeats, code checks, escalation policy, live job board (polls /api/state). Worker A and Worker B run Ollama with qwen2.5 1.5B (worker A also does OCR). Optional image worker only if it passed its RAM and timing preflight. Cloud coordinator (default Claude Code CLI, called with no tools, an empty working directory and a JSON schema; provider and model set in config). Workers talk only to the dispatcher over HTTP on the LAN.

**Technologies used:** Pure Python standard library (Python 3.9+, no pip installs on the old laptops); Ollama; qwen2.5:1.5b-instruct; PP-OCRv6 tiny (ONNX Runtime); Claude Code CLI as default coordinator; browser job board (HTML/JS/CSS served by the dispatcher). [FILL: laptop models, image backend, any other APIs or hardware]

**Cluster mode (future development / extended build):** n8n plus local Gemma 4 E2B (llama.cpp) on the main laptop. Gemma plans jobs, reviews findings, requests focused rechecks and writes the brief. Six LAN devices offer seven capabilities over authenticated HTTP: Qwen2.5-1.5B (structured extraction), LFM2.5-Instruct (summaries), LFM2.5-Thinking (rechecks of conflicting findings), Qwen2.5-Coder (coding), MiniLM (passage retrieval), PP-OCRv6 (OCR with boxes), SD-Turbo (images). n8n holds every bearer key, checks Gemma's plan structure and routes each job. The dispatcher keeps job IDs, dependencies, deadlines, retries and the live board.

**Security and scaling facts available:** authenticated HTTP and bearer keys held by n8n in cluster mode; coordinator runs with no tools; answer keys never read by dispatcher, workers or coordinator; add a laptop by copying the folder and starting a worker; one active job per laptop; heartbeat timeout re-queue; tests cover worker disconnects, retries, late or duplicate results with no duplicate findings (`tests/test_faults.py`) and the workflow scenarios (`tests/test_workflow.py`).

**Benchmark (method only, results to be supplied):** one laptop vs two on the 24-unit club packet, same frozen plan, same model checkpoint, same checks and coordinator limits. Metrics: correct pages per minute with accuracy and denominators, cold load time separate from warm time, peak RAM per laptop, retries, checks failed and escalations, end-to-end time to brief, output tokens/s.
[FILL: actual results from bench/results/]

**Demo:** open the dispatcher board, click "Run the club packet (24 pages)". [FILL: screenshots, video/GIF link]

**Repo and team:** [FILL: GitHub URL, confirm access for organizers and judges] [FILL: team members, name and what each did]

**Business inputs:** [FILL: evidence such as organizer interviews, survey, testimonials] [FILL: who pays, pricing, go-to-market] [FILL: how this differs from existing tools] [FILL: privacy stance for real club data, cloud calls per run] [FILL: measurable impact such as time saved]

## 2. JUDGING RUBRIC THE DECK MUST SERVE

Tag every slide with the criterion it serves (small label at top-left, also shown in the slide map).
- **The Build:** functionality (works as intended), architecture (sound, maintainable), security (protects data and privacy), scaling (handles growth), UI/UX (intuitive, accessible).
- **The Idea:** innovation (new approach), creativity (original thinking), impact (meaningful difference).
- **The Pitch:** a clear working demo (live or video); readiness for Q&A on technical and business decisions.
- **The Case:** problem + target user, evidence that the problem and demand exist, unique value and tangible benefits.

**Business lens (cross-functional):** view scaling and architecture through cost-efficiency; security as compliance and trust; UI/UX as retention and conversion; innovation as something people will adopt or pay for; impact as measurable metrics (time saved, cost reduced). Treat the pitch as a sales pitch: the demo shows the "aha" moment, the closing slide prepares answers on business model and go-to-market. Add one-line "business lens" notes where relevant, using only supplied facts or placeholders.

## 3. SLIDE PLAN (15 slides)

| # | Slide | Rubric tag | Content |
|---|---|---|---|
| 1 | Cinematic opening | Pitch | Title, tagline, animated two-laptops-stitched-together SVG, keyboard hints |
| 2 | Problem + user | Case | Conflicting documents as scattered cards; the club organizer as user |
| 3 | The aha moment | Pitch | Drop in the packet, get a brief that cites its sources; conflicts become open decisions |
| 4 | Concept + theme | Idea | Afterlife: old laptops, a second job; animated queue-to-laptops diagram |
| 5 | How it works | Build: functionality | Six-step timeline with progress lines |
| 6 | Architecture | Build: architecture | Animated SVG system diagram |
| 7 | Technologies | Build | Four stack cards plus placeholder for extras |
| 8 | Interface | Build: UI/UX | Browser frame with screenshot placeholder |
| 9 | Demo | Pitch | Video/GIF placeholder; what to watch for (the four conflicts) |
| 10 | Validation | Build | Six code checks list; solo vs cluster bar chart with TBD bars |
| 11 | Security + scaling | Build | Two columns with business-lens notes; fault-test line |
| 12 | Innovation | Idea | Three differentiators; "how it differs" placeholder |
| 13 | Business case | Case | Value statement, supplied numbers only, evidence and pricing placeholders |
| 14 | Impact + future | Idea | Cluster mode capabilities; impact and status placeholders |
| 15 | Closing + Q&A | Pitch | "It's alive.", repo, team, likely judge questions (why not one bigger machine, what leaves the LAN, who pays) |

## 4. VISUAL DIRECTION

Cinematic technology keynote: Apple launch staging, sci-fi operating system, cyberpunk digital archaeology, a haunted-hardware "afterlife" mood (spirits, embers, wisps). Oversized editorial type, generous negative space, asymmetric compositions, varied layouts per slide, bento grids where useful, technical HUD metadata. Avoid identical card grids on every slide and heavy gradient washes.

**Palette:**
- Background `#080B10`, panels `#151D25`, primary text `#F2F5F3`, secondary text `#87949B`
- Digital revival green `#8BFFB0`, electric blue `#48C8FF`
- Afterlife additions: spirit violet `#B28CFF`, ember gold `#FFC76B`, ghost rose `#FF6FA8`, warning amber `#FFB86B` (for conflicts)
- Each slide gets one accent cycling green, blue, violet, gold, rose. The accent drives that slide's labels, progress lines, card borders and cursor color.
- Two blurred aurora glows drift behind every slide (accent color and violet). The title uses a slow animated multicolor sheen.

**Typography:** Space Grotesk (headlines), Inter (body), Space Mono (technical labels). Fluid scale from a `--u: min(1vw, 1.7778vh)` unit so 16:9 layouts hold on any desktop or projector. Body lines under 80 characters.

## 5. NAVIGATION (critical)

A real slide deck, not a scrolling page. Slides stack absolutely, each exactly 100vh, one visible at a time.
- Keyboard: ArrowDown/ArrowRight/Space/PageDown next; ArrowUp/ArrowLeft/Shift+Space/PageUp previous; Home/End first/last; M toggles the slide map; L toggles the spotlight; Esc closes the map.
- Mouse wheel and trackpad: one gesture equals one slide, inertia ignored while a transition runs, no half-visible slides, no getting stuck, no rapid skipping (lock for the duration of the transition, about 780-840 ms).
- Touch swipe supported.
- UI: counter (01 / 15), top progress bar, vertical dot rail with hover labels, previous/next buttons, a "map" button. The slide map is a full-screen grid of all slides (title plus rubric tag) that zooms in; clicking a tile jumps there with that slide's transition. Navigation stays unobtrusive.
- Easing `cubic-bezier(0.22, 1, 0.36, 1)`, duration about 780 ms.

## 6. TRANSITIONS (non-linear, varied)

Do not use one vertical slide for everything. Each slide declares `data-fx` for the effect it enters with; the entering slide owns the effect, and going backward plays it reversed. Implement with CSS keyframes (no libraries):
- **zoom:** old slide scales up (about 2.6x) and blurs away; new slide scales in from about 0.55.
- **zoom-out:** new slide arrives from large; old slide shrinks away.
- **slanted wipe (two directions):** `clip-path: polygon(...)` diagonal edge sweeps across, with the old slide pushing slightly left and dimming. Keep the same number of polygon points in from/to states so it interpolates.
- **gate:** `clip-path: inset(0 50%)` to `inset(0)`, opening from the center.
- **iris:** `clip-path: circle(0%)` to `circle(150%)` from the center.
- **3D flip:** `rotateX` in/out with `perspective` on the stage.
- **tilt-slide:** new slide enters from the right with a slight rotation while the old one rotates away.
- **glitch:** stepped skew, translate and hue-rotate (use on the opening and closing slides).
Mix these so no two neighboring slides feel the same. Add parallax on the background and a staggered text entrance on every slide (opacity plus translate, per-element delay). Honor `prefers-reduced-motion` by shortening animations.

## 7. SPECIAL EFFECTS (research-informed)

Based on common creative-cursor and particle techniques (ghost/wisp trails, flashlight/spotlight reveal, constellation networks, ripples, magnetic elements):
- **Constellation background:** drifting colored "souls" on a canvas, connected by faint lines when close, pushing away from the cursor and connecting to it with violet threads.
- **Custom cursor:** glowing dot plus lagging ring in the current slide's accent color; ring grows and tints over buttons, cards and placeholders. Hide the native cursor only for fine pointers and when reduced motion is off.
- **Ghost-wisp trail:** soft additive-blend glows that drift upward and fade behind the cursor.
- **Soul burst on click:** radial particle burst plus an expanding ripple ring.
- **Spotlight:** a radial vignette that follows the cursor, subtle by default, toggled with L.
- **Text scramble:** headlines resolve from glitch characters on slide entry.
- **3D tilt cards** that follow the cursor with a colored glow on hover; **magnetic** navigation buttons.
- **Atmosphere:** subtle CRT scanlines, a vignette, HUD-style metadata, hardware-inspired SVG (laptops stitched together with an animated dashed line, animated dashed data-flow arrows in diagrams).
Effects should feel cinematic and purposeful. Keep legibility first: text contrast must stay high over particles and the spotlight.

## 8. TECHNICAL REQUIREMENTS

- One self-contained HTML file: HTML5, CSS3, vanilla JavaScript, inline SVG. No React, npm, build step or backend. Fonts only via Google Fonts with system fallbacks.
- Works by double-clicking in Chrome or Edge; optimized for 16:9 desktop and projectors; scales across resolutions; no broken assets or dead buttons.
- Clearly commented sections (tokens, transitions, navigation, effects) and modular slide markup so content is easy to replace later. Each `<section class="s">` carries `data-t` (title), `data-fx` (transition) and `data-r` (rubric tag).
- Visible keyboard focus, accessible labels on buttons, reduced-motion support.
- Placeholders are real, styled elements, never lorem ipsum.

## 9. FINAL QA CHECKLIST (the assistant must verify before answering)

- All 15 slides exist; no pseudocode or omitted slides.
- Every navigation method works, with no conflicts between keyboard, wheel and buttons.
- Each transition plays forward and backward without leaving slides half visible.
- No invented numbers or claims; every unknown is a visible placeholder.
- Rubric tags present on all slides; business-lens notes present on build slides where useful.
- Cursor, particles, spotlight and scramble can be disabled (L key, reduced motion, touch devices).
- Return the complete HTML source in one code block or file.
