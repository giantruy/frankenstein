# Frankenstein: judge walkthrough (about 5 minutes)

> **Note (2026-11-29):** the web UI is now a chat (`/`) plus **Machine details** (`/board`). The event-brief panels this
> walkthrough mentions (Findings, the source viewer, Coordinator rechecks, Code checks → escalations) and the packet
> buttons were removed from the UI. The event-brief pipeline itself still runs: start a packet with
> `py -m frankenstein.submit --packet club` (or `demo`), watch the machines and timeline on `/board`, and read the
> full trace (findings, quotes, checks, escalations, rechecks, brief) in `runs/<run id>/run.json`.

**The question:** can two retired 4 GB laptops extract correct, cited facts from the same batch faster than one can?
Each laptop keeps a 1.5B model warm and reads one page at a time. Code checks the routine facts. A cloud model only
judges what code cannot settle.

Open the job board on laptop A: `http://127.0.0.1:8700/`. Under **Machines** there should be two machine cards with
different hostnames and machine ids. Each card shows:
- the warm model and how long it took to load
- whole-system RAM, current and peak
- "1 job per laptop" in the header

## 1. The batch (20 s)
The club packet has 24 fictional pages and passages:
- 8 emails
- a 5-page venue PDF
- 3 event notices
- 3 budget pages
- 5 volunteer sign-ups

Click **Run the club packet (24 pages)**.

## 2. Both laptops at once (60–90 s)
- **1 · Cloud plan** takes about 20 s. Each job covers one page or passage and has a schema.
- **2 · Laptops extract.** On the **Timeline**, each laptop takes the next page as soon as it finishes the last one.
  - Green shading marks the time when both physical laptops were busy at once.
  - The header reports the measured *physical overlap* in seconds.
- Each machine card shows the page it is reading and the model reading it.
- **Optional fault demo:** stop laptop B's worker mid-job. After 20 s it shows as offline. The log shows `disconnect`
  and then `retry`, and laptop A finishes the page. No finding is recorded twice.

## 3. Inspect a finding (30 s)
In **Findings**, click any row, for example `venue p2 · venue_access_start`. The source viewer shows:
- the PDF page text with the **supporting quote highlighted**, and a link to the original page
- the value as written ("5:30 p.m.") and normalised (17:30)
- the **code checks** that passed: quote in source, quote contains value, real clock time
- which laptop and which model produced it

**Scanned forms (optional, about 30 s):** run the **Scanned-form demo packet**.
- Each scanned form first becomes a purple OCR job (`o1`, `o2`…) on laptop A, which runs PP-OCRv6 tiny in about 0.2 s per form.
- A text job then reads the OCR text on whichever laptop is free.
- Click a form finding. The scan shows a thin box around every piece of text the OCR found, and highlights the box the value came from.

## 4. The venue conflict and why it went to the cloud (60 s)
**3 · Code checks** reports how many checks ran and how many failed, then how many items were escalated. Scroll to
**Code checks → escalations to the coordinator**. Each card says *why* it was escalated:
- *sources disagree on the venue access time:* the booking confirmation (p1) says 17:00; the facilities update (p2) says
  17:30. Code cannot know which applies, so both excerpts went to the coordinator. The coordinator marked it an
  **open decision**: "Will Larchmont confirm whether access on March 6 is 5:00 or 5:30 p.m.?"
- *calendar date check failed:* the poster draft says **Saturday, February 30, 2027**, which the date parser rejects.
- *totals check failed:* the budget page 2 items add to $105.99, but the page states $115.99.
- *emails disagree on the doors time:* **resolved**, because the 11 Feb email explicitly moves doors to 7:30 p.m.

Everything else was accepted by code without a cloud call. Any rechecks show as amber `r1`… jobs.

## 5. The event brief (60 s)
- **Key facts**, each with source chips. The venue access fact shows both values.
- **Schedule:** setup starts at **17:30**, the later access time, until the venue confirms. Code enforces this; the
  dispatcher rejects any schedule item before the latest stated access time.
- **Open decisions:** the venue access conflict, with **both sources** cited, plus questions about the poster date,
  the budget total and Noor Abbasi's blank availability.
- **Illustration:** an optional job. Without a worker that passed the image-generation RAM and time preflight, it shows
  **unavailable**, with the reason, and the brief did not wait for it.

## 6. Numbers (30 s)
`bench/results/*-club.md` has the one-laptop vs two-laptop comparison:
- correct pages per minute (scored against a separate answer key), with accuracy and denominators
- cold model load, reported separately from warm processing
- peak RAM per laptop
- retries and escalations
- end-to-end time

Reproduce with `py bench/bench.py --packet club`.

### Honest caveats
- The 1.5B model still makes copy errors, for example putting one time into several fields. Code catches the
  common patterns (`time_reused`, `value_in_quote`, `clock_time`). The coordinator catches others when they cause a
  disagreement. Accuracy is scored per page, not eyeballed.
- On one laptop, two worker processes do not run in parallel (one job per laptop), so the speedup needs two
  physical machines. Simulated runs are labeled SIMULATED on the board and in reports.
