"use strict";
// Frankenstein machine details: polls /api/state once a second; shows the machines, and for the chosen run its
// progress, a per-machine timeline, every job and the event log. Asking happens on the simple view (/).
let RUN = new URLSearchParams(location.search).get("run");
let S = null;
let lastRunsKey = "";
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v) => (Number.isFinite(Number(v)) ? String(Number(v)) : "?");  // worker-reported numbers: never markup
const dur = (a, b) => (a && b ? fmtS(b - a) : "");
const fmtS = (s) => (s >= 90 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : `${s.toFixed(s < 10 ? 1 : 0)} s`);
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// theme: the same saved choice as the chat (system / light / dark / frankenstein)
const THEMES = ["system", "light", "dark", "frankenstein"];
let theme = localStorage.getItem("frank-theme") || "system";
if (!THEMES.includes(theme)) theme = "system";
const media = matchMedia("(prefers-color-scheme: dark)");
function applyTheme() {
  document.documentElement.classList.toggle("frank", theme === "frankenstein");
  document.documentElement.classList.toggle("dark", theme === "dark" || (theme === "system" && media.matches));
  $("themeLabel").textContent = "Theme: " + theme;
  if (S) render();  // the timeline reads colours from the theme
}
media.addEventListener("change", applyTheme);
$("themeBtn").onclick = () => { theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length]; localStorage.setItem("frank-theme", theme); applyTheme(); };
applyTheme();

async function tick() {
  try {
    const r = await fetch("/api/state" + (RUN ? "?run=" + encodeURIComponent(RUN) : ""));
    S = await r.json();
    render();
  } catch (e) { console.warn(e); }
}
setInterval(tick, 1000);
tick();

$("runSel").onchange = (e) => { RUN = e.target.value; history.replaceState(null, "", "?run=" + RUN); tick(); };

function render() {
  const run = S.run;
  const c = S.config || {};
  $("cfg").innerHTML = `Coordinator <b>${esc(c.coordinator || "")}</b>` +
    (c.max_active_jobs_per_machine ? ` · ${esc(c.max_active_jobs_per_machine)} job at a time per machine` : "") +
    ` · idle machines help with other queues when theirs is empty`;
  const key = S.runs.map((r) => r.id + r.status).join();
  if (key !== lastRunsKey) {
    lastRunsKey = key;
    $("runSel").innerHTML = S.runs.slice().reverse().map((r) =>
      `<option value="${esc(r.id)}" ${run && r.id === run.id ? "selected" : ""}>${esc(r.id)} · ${esc(r.status)}</option>`).join("") ||
      "<option>no runs yet</option>";
  }
  renderMachines(run);
  for (const id of ["runBlock", "timelineBlock", "jobsBlock", "logBlock"]) $(id).hidden = !run;
  if (!run) return;
  $("simpleLink").href = "/?run=" + encodeURIComponent(run.id);
  renderRun(run);
  renderTimeline(run);
  renderJobs(run);
  renderEvents(run);
}

// ---------------------------------------------------------------- the run: question + seam
function renderRun(run) {
  const T = run.timing, st = run.status, general = (run.options || {}).mode === "general";
  $("question").innerHTML = `<span class="muted">Request</span> <span class="q">${esc(run.question || "")}</span>`;
  const steps = general
    ? [["Gemma plans", T.plan_start, T.plan_end, ["planning"]],
       ["Machines work", T.plan_end, T.extract_end, ["extracting"]],
       ["Gemma answers", T.final_start, T.final_end, ["finalizing"]]]
    : [["Gemma plans", T.plan_start, T.plan_end, ["planning"]],
       ["Machines read", T.first_lease || T.plan_end, T.extract_end, ["extracting"]],
       ["Review", T.review_start, T.review_end, ["reviewing"]],
       ["Rechecks", T.recheck_start, T.recheck_end, ["rechecking"]],
       ["Brief", T.final_start, T.final_end, ["finalizing"]]];
  const failed = st === "error";
  $("seam").innerHTML = steps.map(([name, a, b, keys]) => {
    const active = keys.includes(st), done = !!b && !active;
    const cls = failed && active ? "failed" : active ? "active" : done ? "done" : "";
    const t = done ? dur(a, b) : active && a ? dur(a, S.now) : "";
    return `<li class="${cls}">${esc(name)}${t ? ` <small>${t}</small>` : ""}</li>`;
  }).join("") + `<li class="${T.done ? "done" : failed ? "failed" : ""}">${T.done ? "Done" : failed ? "Stopped" : "Answer"}</li>`;
  const s = $("status");
  s.classList.toggle("err", failed);
  if (failed) s.textContent = `The run stopped: ${run.error || "unknown error"}`;
  else if (T.done) s.innerHTML = `Finished in ${fmtS(T.done - T.submitted)}.` +
    (general ? ` <a href="/?run=${encodeURIComponent(run.id)}">Read the answer</a>` : "");
  else s.textContent = `Running for ${fmtS(S.now - T.submitted)}…`;
}

// ---------------------------------------------------------------- machines
function renderMachines(run) {
  const ws = S.workers;
  const on = ws.filter((w) => w.status !== "offline").length;
  const sim = ws.filter((w) => w.simulated).length;
  $("machNote").textContent = ws.length ? `${on} of ${ws.length} online` + (sim ? ` · ${sim} simulated` : "") : "No machines registered yet";
  $("machines").innerHTML = ws.map((w) => {
    const c = w.current, h = c && c.history[c.history.length - 1];
    const now = c
      ? `<p class="m-now" title="${esc(jobWhat(c, run))}"><b>${esc(c.short)}</b> ${esc(clip(jobWhat(c, run), 110))}<br><span class="muted">${esc(h.model || c.model)}` +
        `${h.served_as ? ` · helping the ${esc(c.capability)} queue` : ""} · ${fmtS(S.now - h.start)}</span></p>`
      : `<p class="m-now muted">${w.status === "offline" ? "Offline. Its jobs went back to the queue." : "Idle, waiting for work."}</p>`;
    const svc = w.services
      ? Object.entries(w.services).map(([cap, s]) => {
          const hl = (w.health || {})[cap];
          return `<li><span class="cap">${esc(cap)}</span><code>${esc(s.model)}</code>` +
            (hl ? (hl.ok ? `<span class="ok">● ${esc(hl.ms)} ms</span>` : `<span class="down">● down</span>`) : "") + `</li>`;
        }).join("")
      : (w.models || []).map((m) => `<li><span class="cap">${esc(m.capability || "model")}</span><code>${esc(m.name)}</code></li>`).join("");
    const r = w.ram;
    return `<div class="machine ${esc(w.status)}">
      <div class="m-head"><span class="dot ${esc(w.status)}"></span><b>${esc(w.worker_id)}</b>
        ${w.simulated ? '<span class="tag warn">simulated</span>' : ""}${w.enabled ? "" : '<span class="tag warn">paused</span>'}
        <button class="toggle" data-toggle="${esc(w.worker_id)}">${w.enabled ? "Pause" : "Resume"}</button></div>
      <div class="m-label">${esc(w.label || w.hostname || "")}</div>
      ${now}
      <ul class="services">${svc}</ul>
      <div class="m-foot">${num(w.jobs_done)} job${w.jobs_done === 1 ? "" : "s"} done${r ? ` · RAM ${num(r.used_gb)} / ${num(r.total_gb)} GB` : ""}</div>
    </div>`;
  }).join("");
  document.querySelectorAll("[data-toggle]").forEach((b) => b.onclick = async () => {
    const w = S.workers.find((x) => x.worker_id === b.dataset.toggle);
    await fetch(`/api/workers/${encodeURIComponent(w.worker_id)}/enable`, { method: "POST",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: !w.enabled }) });
    tick();
  });
}

const clip = (s, n) => (s.length > n ? s.slice(0, n - 1).trimEnd() + "…" : s);

function jobWhat(j, run) {
  if (j.kind === "ocr") return `OCR of ${j.unit_id || "a scan"}`;
  if (j.kind === "task") return j.task || "task";
  if (j.kind === "summarize") return `summary of ${j.unit_id || ""}`;
  if (j.kind === "embed") return "picking relevant passages";
  return (j.task || j.kind) + (j.unit_id ? ` · ${j.unit_id}` : "");
}

// ---------------------------------------------------------------- timeline
function renderTimeline(run) {
  const T = run.timing, t0 = T.submitted, t1 = T.done || S.now, span = Math.max(5, t1 - t0);
  const wids = new Set(S.workers.map((w) => w.worker_id));
  const machineOf = {};
  for (const w of S.workers) machineOf[w.worker_id] = w.machine_id;
  for (const j of run.jobs) for (const h of j.history) { wids.add(h.worker); machineOf[h.worker] ||= h.machine_id; }
  const rows = [{ label: "Gemma", kind: "coord" }, ...[...wids].sort().map((w) => ({ label: w, worker: w }))];
  const W = Math.max(720, $("timeline").clientWidth - 14), L = 130, R = 12, rowH = 30, H = rows.length * rowH + 26;
  const x = (t) => L + ((t - t0) / span) * (W - L - R);
  const ink = css("--fg"), muted = css("--fg-muted"), line = css("--line-soft");
  let svg = `<svg width="${W}" height="${H}" role="img" aria-label="What each machine did over time">`;
  const iv = [];
  for (const j of run.jobs) for (const h of j.history) iv.push([h.start, h.end || S.now, h.machine_id || machineOf[h.worker]]);
  const pts = [...new Set(iv.flatMap((a) => [a[0], a[1]]))].sort((a, b) => a - b);
  for (let i = 0; i + 1 < pts.length; i++) {  // shade where 2+ physical machines were busy at once
    const mid = (pts[i] + pts[i + 1]) / 2;
    const ms = new Set(iv.filter((a) => a[0] <= mid && mid < a[1]).map((a) => a[2]));
    if (ms.size >= 2) svg += `<rect x="${x(pts[i])}" y="0" width="${Math.max(1, x(pts[i + 1]) - x(pts[i]))}" height="${H - 22}" fill="${css("--ok")}" fill-opacity=".14"/>`;
  }
  const step = span > 1200 ? 120 : span > 600 ? 60 : span > 240 ? 30 : span > 90 ? 10 : 5;
  for (let s = 0; s <= span; s += step) {
    svg += `<line x1="${x(t0 + s)}" x2="${x(t0 + s)}" y1="0" y2="${H - 22}" stroke="${line}"/>` +
      `<text x="${x(t0 + s)}" y="${H - 8}" fill="${muted}" font-size="11" text-anchor="middle">${s}s</text>`;
  }
  const fillFor = (j) => css(j.kind === "ocr" ? "--ocr" : j.kind === "recheck" ? "--recheck" : "--job");
  rows.forEach((r, i) => {
    const y = i * rowH + 4;
    svg += `<text x="4" y="${y + 17}" fill="${r.kind ? css("--coord") : ink}" font-size="12.5" font-weight="${r.kind ? 600 : 400}">${esc(r.label.length > 17 ? r.label.slice(0, 16) + "…" : r.label)}</text>`;
    if (r.kind === "coord") {
      for (const c of run.coordinator_calls || []) {
        const a = x(c.started), b = x(c.ended || S.now);
        svg += `<rect x="${a}" y="${y + 3}" width="${Math.max(2, b - a)}" height="${rowH - 10}" rx="3" fill="${css("--coord")}"><title>${esc(c.purpose)} (${esc(c.state)}) ${dur(c.started, c.ended)}</title></rect>`;
        if (b - a > 40) svg += `<text x="${a + 5}" y="${y + 17}" fill="#fff" font-size="11" pointer-events="none">${esc(c.purpose)}</text>`;
      }
      return;
    }
    for (const j of run.jobs) for (const h of j.history) {
      if (h.worker !== r.worker) continue;
      const a = x(h.start), b = x(h.end || S.now);
      const bad = /^(lost|cancel|error|dup)/.test(h.outcome);
      svg += `<rect x="${a}" y="${y + 3}" width="${Math.max(2, b - a)}" height="${rowH - 10}" rx="3" fill="${bad ? "url(#hatch)" : fillFor(j)}" ${bad ? `stroke="${css("--danger")}"` : ""}>` +
        `<title>${esc(j.short)} · ${esc(jobWhat(j, run))} · ${esc(h.outcome)} ${dur(h.start, h.end)}${h.served_as ? " · overflow from the " + esc(j.capability) + " queue" : ""}</title></rect>`;
      if (b - a > 26) svg += `<text x="${a + 5}" y="${y + 17}" fill="#fff" font-size="11" pointer-events="none">${esc(j.short)}</text>`;
    }
  });
  svg += `<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="6" fill="${css("--danger")}" opacity=".45"/></pattern></defs></svg>`;
  $("timeline").innerHTML = svg;
  const o = run.overlap || {};
  $("overlap").textContent = `${o.machines?.length || 0} machine${(o.machines?.length || 0) === 1 ? "" : "s"} worked on this run` +
    (o.physical_overlap_s ? ` · ${fmtS(o.physical_overlap_s)} with 2+ busy at once` : "");
}

// ---------------------------------------------------------------- jobs
function renderJobs(run) {
  $("jobs").innerHTML = `<tr><th>Job</th><th>What</th><th>Needs</th><th>State</th><th>Machine</th><th>Model</th><th>Tries</th><th>Time</th></tr>` +
    run.jobs.map((j) => {
      const h = j.history[j.history.length - 1];
      return `<tr><td class="mono">${esc(j.short)}</td><td class="what"><span title="${esc(jobWhat(j, run))}">${esc(jobWhat(j, run))}</span></td><td>${esc(j.capability)}</td>
        <td class="state ${esc(j.state)}">${esc(j.state === "leased" ? "running" : j.state)}</td>
        <td>${esc(h ? h.worker : "")}${h && h.served_as ? ' <span class="tag">overflow</span>' : ""}</td>
        <td class="mono">${esc(j.model_reported || (h && h.model) || "")}</td><td>${num(j.attempts)}</td>
        <td class="mono">${Number(j.wall_s) ? Number(j.wall_s).toFixed(1) + " s" : ""}</td></tr>`;
    }).join("");
}

// ---------------------------------------------------------------- event log
function renderEvents(run) {
  const t0 = run.timing.submitted;
  $("events").innerHTML = run.events.slice().reverse().map((e) =>
    `<div class="t-${esc(e.type)}">+${(e.t - t0).toFixed(1).padStart(6)}s  ${esc(e.type.padEnd(11))} ${esc(e.msg)}</div>`).join("");
}
