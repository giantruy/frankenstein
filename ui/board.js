"use strict";
// Frankenstein job board: polls /api/state once a second and renders everything from it.
let RUN = new URLSearchParams(location.search).get("run");
let S = null;          // last state
let lastRunsKey = "";
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const secs = (a, b) => (a && b ? (b - a).toFixed(1) + " s" : "");
const shortUnit = (u) => {
  if (!u) return "";
  let m = u.match(/#m(\d+)$/); if (m) return "email m" + m[1];
  m = u.match(/#p(\d+)$/); if (m) return "venue p" + m[1];
  m = u.match(/form_(\d+)/); if (m) return "form " + m[1];
  m = u.match(/^([a-z_]+?)s?\.txt#s(\d+)$/); if (m) return m[1].replace(/_/g, " ") + " " + m[2];
  return u;
};

async function tick() {
  try {
    const r = await fetch("/api/state" + (RUN ? "?run=" + encodeURIComponent(RUN) : ""));
    S = await r.json();
    render();
  } catch (e) { console.warn(e); }
}
setInterval(tick, 1000);
tick();

function render() {
  const run = S.run;
  $("cfg").innerHTML = `<span>coordinator <b>${esc(S.config.coordinator)}</b></span>
    <span>text <b>${esc(S.config.models.text)}</b> · ctx ${esc(S.config.num_ctx)}</span><span>scans: OCR <b>${esc(S.config.ocr || "")}</b> → text model</span>
    <span>${S.config.max_active_jobs_per_machine ? S.config.max_active_jobs_per_machine + " job per laptop" : "no per-laptop limit"}</span>
    ${run ? `<span>run <b>${esc(run.id)}</b> <span class="status-pill">${esc(run.status)}</span></span>` : ""}`;
  const key = S.runs.map((r) => r.id + r.status).join();
  if (key !== lastRunsKey) {
    lastRunsKey = key;
    $("runSel").innerHTML = S.runs.slice().reverse().map((r) =>
      `<option value="${esc(r.id)}" ${run && r.id === run.id ? "selected" : ""}>${esc(r.id)} · ${esc(r.status)}</option>`).join("");
  }
  renderMachines(run);
  if (!run) { $("stages").innerHTML = `<span class="muted">No run yet. Start one above.</span>`; return; }
  renderStages(run);
  renderTimeline(run);
  renderJobs(run);
  const general = (run.options || {}).mode === "general";
  if (general) {
    $("escalations").innerHTML = '<p class="muted">General mode: Gemma planned tasks instead of field extraction (see below).</p>';
    $("rechecks").innerHTML = '<p class="muted">Not used in general mode.</p>';
    $("findings").innerHTML = '<span class="muted">General mode: each task\'s output is shown in the answer panel.</span>';
    renderGeneral(run);
  } else {
    renderEscalations(run);
    renderRechecks(run);
    renderAnswer(run);
    renderFindings(run);
  }
  renderEvents(run);
}

function renderStages(run) {
  const T = run.timing, st = run.status;
  const nowT = S.now;
  const stage = (name, a, b, key) => {
    const active = st === key;
    const done = !!b;
    const v = done ? secs(a, b) : active && a ? secs(a, nowT) + " …" : "—";
    return `<div class="stage ${active ? "active" : done ? "done" : "pending"}"><div class="n">${name}</div><div class="v">${v}</div></div>`;
  };
  $("stages").innerHTML =
    stage("1 · Cloud plan", T.plan_start, T.plan_end, "planning") +
    stage("2 · Laptops extract", T.first_lease || T.plan_end, T.extract_end, "extracting") +
    `<div class="stage ${run.checks_summary ? "done" : "pending"}"><div class="n">3 · Code checks</div><div class="v">${run.checks_summary ? `${run.checks_summary.checks_failed}/${run.checks_summary.checks_run} failed → ${run.checks_summary.escalations} escalated` : "—"}</div></div>` +
    stage("4 · Cloud review", T.review_start, T.review_end, "reviewing") +
    stage("5 · Rechecks", T.recheck_start, T.recheck_end, "rechecking") +
    stage("6 · Event brief", T.final_start, T.final_end, "finalizing") +
    `<div class="stage ${T.done ? "done" : "active"}"><div class="n">End-to-end</div><div class="v">${T.done ? secs(T.submitted, T.done) : secs(T.submitted, nowT) + " …"}</div></div>` +
    (run.error ? `<div class="stage"><div class="n">error</div><div class="v" style="color:var(--bad)">${esc(run.error)}</div></div>` : "");
}

function renderMachines(run) {
  const byM = {};
  for (const w of S.workers) (byM[w.machine_id] ||= []).push(w);
  const nm = Object.keys(byM).length, nw = S.workers.length;
  const real = Object.values(byM).filter((ws) => !ws[0].simulated).length;
  $("machNote").textContent = nw ? `${real} real device${real === 1 ? "" : "s"}` + (nm > real ? ` + ${nm - real} SIMULATED / stand-in` : "") +
    ` · ${nw} worker${nw === 1 ? "" : "s"}` + (nw > nm ? " (some processes share a laptop)" : "") : "No workers registered yet";
  $("machines").innerHTML = Object.entries(byM).map(([mid, ws]) => {
    const m = ws[0].machine || {};
    return `<div class="machine">
      <h3>💻 ${esc(ws[0].hostname)} <span class="badge mono">id ${esc(mid)}</span></h3>
      <div class="hw">${esc(m.model || "")} · ${esc(m.cpu || "")} · ${esc(m.ram_gb ?? "?")} GB RAM · ${esc(m.os || "")} ${esc(m.arch || "")}</div>
      ${ws.map(workerHTML).join("")}
    </div>`;
  }).join("");
  document.querySelectorAll("[data-toggle]").forEach((b) => b.onclick = async () => {
    const w = S.workers.find((x) => x.worker_id === b.dataset.toggle);
    await fetch(`/api/workers/${encodeURIComponent(w.worker_id)}/enable`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ enabled: !w.enabled }) });
    tick();
  });
}

function workerHTML(w) {
  const status = w.status;
  const c = w.current;
  const models = w.services  // a LAN device: its model services
    ? Object.entries(w.services).map(([cap, s]) => `${esc(cap)}: <code>${esc(s.model)}</code> :${esc(s.port)}` +
        ((w.health || {})[cap] ? ` <span class="${w.health[cap].ok ? "" : "bad"}">${w.health[cap].ok ? "● " + w.health[cap].ms + " ms" : "● down"}</span>` : "")).join(" · ")
    : (w.models || []).filter((m) => Object.values(S.config.models).includes(m.name))
      .map((m) => `<code>${esc(m.name)}</code> ${esc(m.quantization || "")} ${esc(m.digest || "")}`).join(" · ");
  const cur = c ? `<div class="current"><b>${esc(c.short)}</b> ${esc(c.kind)} · <span class="mono">${esc(c.unit_id || "")}</span><br>
      model <code>${esc(c.history[c.history.length - 1].model || c.model)}</code> · attempt ${c.attempts} · running ${(S.now - c.history[c.history.length - 1].start).toFixed(0)} s
      <div class="muted">${esc(c.task || "")}</div></div>`
    : `<div class="current idle">${status === "offline" ? "offline — leased jobs were returned to the queue" : "idle, waiting for a compatible job"}</div>`;
  return `<div class="wproc">
    <div class="line1"><span class="dot ${status}"></span><b>${esc(w.worker_id)}</b>
      ${w.simulated ? `<span class="badge sim">${w.services ? "SIMULATED / STAND-IN device" : "SIMULATED (mock backend, no model)"}</span>` : ""}
      ${w.enabled ? "" : '<span class="badge paused">paused</span>'}
      <span class="badge">${esc((w.capabilities || []).join(" + ") || "no capabilities")}</span>
      <span class="badge">${w.jobs_done} done</span>
      ${w.label ? `<span class="muted">${esc(w.label)}</span>` : ""}
      <button class="toggle" data-toggle="${esc(w.worker_id)}">${w.enabled ? "Pause" : "Resume"}</button></div>
    ${cur}
    <div class="models">${w.services ? "services" : "Ollama " + esc(w.ollama_version)} · ${models || "required models missing"}</div>
    ${ramHTML(w)}
  </div>`;
}

function ramHTML(w) {
  const r = w.ram, warm = Object.entries(w.warm || {}), il = w.illustrate;
  const parts = [];
  if (r) parts.push(`RAM ${r.used_gb} / ${r.total_gb} GB · peak ${r.peak_gb} GB since ${new Date(r.peak_since * 1000).toLocaleTimeString()}`);
  for (const [m, x] of warm) parts.push(`warm: <code>${esc(m)}</code> loaded in ${x.ollama_load_s}s, kept ${esc(x.keep_alive)}`);
  const oc = w.ocr;
  if (oc) parts.push(`OCR: <b style="color:${oc.ok ? "var(--good,#7ee787)" : "var(--bad)"}">${oc.ok ? "ready" : "not available"}</b>${oc.simulated ? " (SIMULATED)" : ""} — ${esc(oc.reason)}${oc.load_s != null ? ` · loaded in ${oc.load_s}s` : ""}`);
  if (il) parts.push(`image generation: <b style="color:${il.ok ? "var(--good,#7ee787)" : "var(--bad)"}">${il.ok ? "passed" : "failed"}</b> preflight${il.simulated ? " (SIMULATED backend)" : ""} — ${esc(il.reason)}`);
  return parts.length ? `<div class="ram">${parts.join("<br>")}</div>` : "";
}

function renderTimeline(run) {
  const T = run.timing;
  const t0 = T.submitted, t1 = T.done || S.now;
  const span = Math.max(5, t1 - t0);
  const rows = [];
  const machineOf = {};
  for (const w of S.workers) machineOf[w.worker_id] = w.machine_id;
  const wids = new Set();
  for (const j of run.jobs) for (const h of j.history) { wids.add(h.worker); machineOf[h.worker] ||= h.machine_id; }
  for (const w of S.workers) wids.add(w.worker_id);
  const W = Math.max(700, $("timeline").clientWidth - 4), L = 190, R = 12, rowH = 30;
  const x = (t) => L + ((t - t0) / span) * (W - L - R);
  rows.push({ label: "☁ cloud coordinator", kind: "coord" });
  [...wids].sort().forEach((w) => rows.push({ label: w, worker: w }));
  const H = rows.length * rowH + 26;
  let svg = `<svg width="${W}" height="${H}" role="img" aria-label="Job timeline">`;
  // overlap shading: >=2 distinct physical machines busy
  const iv = [];
  for (const j of run.jobs) for (const h of j.history) iv.push([h.start, h.end || S.now, h.machine_id || machineOf[h.worker]]);
  const pts = [...new Set(iv.flatMap((a) => [a[0], a[1]]))].sort((a, b) => a - b);
  for (let i = 0; i + 1 < pts.length; i++) {
    const mid = (pts[i] + pts[i + 1]) / 2;
    const ms = new Set(iv.filter((a) => a[0] <= mid && mid < a[1]).map((a) => a[2]));
    if (ms.size >= 2) svg += `<rect x="${x(pts[i])}" y="0" width="${Math.max(1, x(pts[i + 1]) - x(pts[i]))}" height="${H - 22}" fill="#7ee78722"/>`;
  }
  // axis
  const step = span > 600 ? 60 : span > 240 ? 30 : span > 90 ? 10 : 5;
  for (let s = 0; s <= span; s += step) {
    svg += `<line x1="${x(t0 + s)}" x2="${x(t0 + s)}" y1="0" y2="${H - 22}" stroke="#2a3039"/>` +
      `<text x="${x(t0 + s)}" y="${H - 8}" fill="#8d96a3" font-size="11" text-anchor="middle">${s}s</text>`;
  }
  rows.forEach((r, i) => {
    const y = i * rowH + 4;
    const sim = S.workers.find((w) => w.worker_id === r.worker)?.simulated;
    svg += `<text x="6" y="${y + 17}" fill="${r.kind ? "#4fd1c5" : "#e7e9ec"}" font-size="12">${esc(r.label.length > 26 ? r.label.slice(0, 25) + "…" : r.label)}${sim ? " (SIM)" : ""}</text>`;
    if (r.kind === "coord") {
      for (const c of run.coordinator_calls) {
        const a = x(c.started), b = x(c.ended || S.now);
        svg += `<rect x="${a}" y="${y + 3}" width="${Math.max(2, b - a)}" height="${rowH - 10}" rx="3" fill="#4fd1c5"><title>${esc(c.purpose)} (${esc(c.state)}) ${secs(c.started, c.ended)}</title></rect>`;
        if (b - a > 34) svg += `<text x="${a + 4}" y="${y + 17}" fill="#08201d" font-size="11">${esc(c.purpose)}</text>`;
      }
      return;
    }
    for (const j of run.jobs) for (const h of j.history) {
      if (h.worker !== r.worker) continue;
      const a = x(h.start), b = x(h.end || S.now);
      const bad = h.outcome.startsWith("lost") || h.outcome.startsWith("cancel") || h.outcome.startsWith("error") || h.outcome.startsWith("dup");
      const fill = bad ? "url(#hatch)" : j.kind === "illustrate" ? "#f78fb3" : j.kind === "recheck" ? "#f0b72f" : j.kind === "ocr" ? "#b58cf5" : "#5fa8f5";
      svg += `<rect class="jb" data-job="${esc(j.id)}" x="${a}" y="${y + 3}" width="${Math.max(2, b - a)}" height="${rowH - 10}" rx="3" fill="${fill}" ${bad ? 'stroke="#ff7b72"' : ""}>` +
        `<title>${esc(j.short)} ${esc(j.unit_id)} · ${esc(h.outcome)} · ${secs(h.start, h.end)}</title></rect>`;
      if (b - a > 26) svg += `<text x="${a + 4}" y="${y + 17}" fill="#0b0d10" font-size="11" pointer-events="none">${esc(j.short)}</text>`;
    }
  });
  svg = svg.replace("<svg ", `<svg `) + `<defs><pattern id="hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="3" height="6" fill="#ff7b7288"/></pattern></defs></svg>`;
  $("timeline").innerHTML = svg;
  const o = run.overlap || {};
  $("overlap").textContent = `${o.machines?.length || 0} machine(s) worked this run · physical overlap ${o.physical_overlap_s ?? 0}s` +
    (o.process_overlap_s > o.physical_overlap_s ? ` · process overlap ${o.process_overlap_s}s` : "");
}

function renderJobs(run) {
  $("jobs").innerHTML = `<tr><th>job</th><th>unit</th><th>needs</th><th>state</th><th>worker</th><th>model reported</th><th>tries</th><th>time</th></tr>` +
    run.jobs.map((j) => {
      const h = j.history[j.history.length - 1];
      return `<tr><td class="mono ${j.kind === "recheck" ? "kind-recheck" : ""}">${esc(j.short)}${j.kind === "recheck" ? " ↺" : ""}</td>
        <td class="mono">${esc(shortUnit(j.unit_id))}</td><td>${esc(j.capability)}</td>
        <td class="state ${esc(j.state)}">${esc(j.state)}</td><td class="mono">${esc(h ? h.worker : "")}</td>
        <td class="mono">${esc(j.model_reported || (j.state === "leased" ? j.model : ""))}</td><td>${j.attempts}</td>
        <td class="mono">${j.wall_s ? j.wall_s.toFixed(1) + "s" : ""}</td></tr>`;
    }).join("");
}

const chk = (c) => `<span class="chk ${c.ok === false ? "fail" : c.ok ? "ok" : ""}" title="${esc(c.detail)}">${c.ok === false ? "✗" : "✓"} ${esc(c.check.replace(/_/g, " "))}</span>`;

function renderEscalations(run) {
  const cs = run.checks_summary;
  if (!cs) { $("escalations").innerHTML = `<p class="muted">Code checks run when extraction finishes.</p>`; return; }
  const F = run.findings;
  const one = (e, cleared) => {
    const d = e.decision || {};
    const cls = cleared ? "cleared" : d.outcome || "";
    return `<div class="esc ${esc(cls)}"><div><b class="mono">${esc(e.id)}</b> <b>${esc(e.topic)}</b>
        ${cleared ? '<span class="badge">cleared after recheck</span>' : d.outcome ? `<span class="badge ${esc(d.outcome)}">${esc(d.outcome.replace("_", " "))}</span>` : '<span class="badge">waiting for the coordinator</span>'}</div>
      <div class="why"><span class="muted">Why it went to the coordinator:</span> ${esc(e.reason)}</div>
      <div>${chipsFor(run, e.finding_ids)}</div>
      ${d.explanation ? `<div class="dec"><span class="muted">Coordinator:</span> ${esc(d.explanation)}${d.organizer_question ? `<br><b>Organizer decides:</b> ${esc(d.organizer_question)}` : ""}</div>` : ""}</div>`;
  };
  $("escalations").innerHTML = `<div class="checksum">Code ran ${cs.checks_run} checks on the findings: ${cs.checks_failed} failed.
      ${cs.escalations} escalated to the coordinator (need judgment) · ${cs.recheck_candidates} recheck candidates · ${cs.missing} missing required.
      Everything else was accepted by code without a cloud call.</div>` +
    run.escalations.map((e) => one(e, false)).join("") + (run.cleared_escalations || []).map((e) => one(e, true)).join("") +
    ((run.missing || []).length ? `<div class="checksum">Missing: ${run.missing.map((m) => esc(m.description)).join("; ")}</div>` : "");
}

function chipsFor(run, ids) {
  return (ids || []).map((fid) => {
    const f = run.findings[fid];
    return f ? `<button class="chip" data-f="${esc(fid)}" title="“${esc(f.quote || "")}”">${esc(shortUnit(f.unit_id))} · ${esc(f.field)} = ${esc(f.value ?? "null")}</button>` : "";
  }).join("");
}

function renderRechecks(run) {
  const notes = run.recheck_notes || [];
  if (!run.rechecks.length) {
    $("rechecks").innerHTML = `<p class="muted">${run.review ? "The coordinator requested no rechecks." : "Rechecks appear here after the cloud review."}</p>`;
    return;
  }
  $("rechecks").innerHTML = run.rechecks.map((rc) => {
    const j = run.jobs.find((x) => x.id === rc.job_id) || {};
    const h = (j.history || [])[j.history?.length - 1];
    const ns = notes.filter((n) => n.recheck === rc.short);
    return `<div class="rc"><div class="h"><b class="mono">${esc(rc.short)}</b><span class="mono">${esc(rc.unit_id)}</span>
        <span class="state ${esc(j.state)}">${esc(j.state || "")}</span></div>
      <div class="why">“${esc(rc.reason)}”</div>
      <div class="out">fields: ${rc.fields.map((f) => `<code>${esc(f)}</code>`).join(", ")} · worker: <span class="mono">${esc(h ? h.worker : "waiting")}</span>
      ${ns.map((n) => `<br><span class="outcome ${esc(n.outcome)}">${esc(n.outcome)}</span> ${esc(n.field)}: ${fmtVal(n.original_value)} → ${fmtVal(n.recheck_value)}
        <span class="muted">(${esc(n.worker_original || "")} → ${esc(n.worker_recheck || "")})</span>`).join("")}</div></div>`;
  }).join("");
}

const fmtVal = (v) => (v === null || v === undefined ? '<span class="null">null</span>' : esc(v));

function chips(sources, cites) {
  const list = sources || (cites || []).map((c) => ({ finding: c, valid: true }));
  return list.map((s) => `<button class="chip ${s.valid ? "" : "bad"}" data-f="${esc(s.finding)}" title="${esc(s.label || s.finding)}${s.quote ? ' — “' + esc(s.quote) + '”' : ""}">${esc(shortUnit(s.unit_id))} · ${esc((s.finding || "").split(".").slice(1).join("."))}</button>`).join("");
}

function renderAnswer(run) {
  const f = run.final;
  if (!f) { $("answer").innerHTML = `<h2>Event brief</h2><p class="muted">${run.status === "error" ? "Run failed: " + esc(run.error) : "Waiting for the coordinator’s event brief…"}</p>${illusHTML(run)}`; return; }
  const fb = (run.coordinator_fallback || []).length ? `<div class="warnings">Coordinator failed at: ${run.coordinator_fallback.map(esc).join(", ")}. Those parts were produced by code rules (labelled), not by the coordinator model.</div>` : "";
  $("answer").innerHTML = `<h2>Event brief <span class="muted">· ${esc(run.coordinator || "")}</span></h2>${fb}<p class="summary">${esc(f.summary)}</p>
    ${(f.key_facts || []).length ? `<div class="section-label">Key facts</div><table class="facts">${f.key_facts.map((k) => `<tr><td><b>${esc(k.fact)}</b></td><td>${esc(k.value)}</td><td>${chips(k.sources, k.citations)}</td></tr>`).join("")}</table>` : ""}
    <div class="section-label">Proposed schedule</div>
    <table class="sched"><tr><th>time</th><th>activity</th><th>owner</th><th>sources</th></tr>
    ${f.schedule.map((s) => `<tr><td class="t">${esc(s.start)}${s.end ? "–" + esc(s.end) : ""}</td><td>${esc(s.activity)}${s.note ? `<div class="muted">${esc(s.note)}</div>` : ""}</td>
      <td>${esc(s.owner || "")}</td><td>${chips(s.sources, s.citations)}</td></tr>`).join("")}</table>
    <div class="section-label">Open decisions: sources disagree</div>
    <div class="conflicts">${f.conflicts.map((c) => `<div class="conflict"><b>${esc(c.topic)}</b> <span class="muted">${esc(c.description)}</span>
      <div class="sides">${c.sides.map((sd, i) => `${i ? '<div class="vs">vs</div>' : ""}<div class="side">${esc(sd.claim)}<div>${chips(sd.sources, sd.citations)}</div></div>`).join("")}</div>
      <div class="handle">Schedule: ${esc(c.how_schedule_handles_it)}</div></div>`).join("") || '<span class="muted">none</span>'}</div>
    <div class="section-label">Open decisions and questions for the organizer</div>
    <ol class="questions">${f.questions.map((q) => `<li><b>${esc(q.question)}</b> <span class="muted">${esc(q.why)}</span> ${chips(q.sources, q.citations)}</li>`).join("")}</ol>
    ${illusHTML(run)}
    ${run.final_errors && run.final_errors.length ? `<div class="warnings">Validation warnings: ${run.final_errors.map(esc).join("; ")}</div>` : '<div class="muted">All citations validated against openable sources.</div>'}`;
}

function illusHTML(run) {
  const il = run.illustration || { status: "not requested" };
  if (il.status === "not requested") return `<div class="illusbox muted">Illustration: not requested${il.reason ? " (" + esc(il.reason) + ")" : ""}.</div>`;
  return `<div class="illusbox"><b>Illustration (optional job)</b> · <span class="st-${esc(il.status)}">${esc(il.status)}</span>
    ${il.reason ? ` — ${esc(il.reason)}` : ""}${il.worker ? ` · on <span class="mono">${esc(il.worker)}</span>` : ""}
    ${il.wall_s ? ` · ${il.wall_s.toFixed(0)} s` : ""}${il.peak_ram_gb ? ` · peak RAM ${il.peak_ram_gb} GB` : ""}${il.simulated ? ' <span class="badge sim">SIMULATED image backend</span>' : ""}
    <div class="muted">The document batch never waits for this job. Prompt: ${esc(il.prompt || "")}</div>
    ${(il.preflight_failures || []).length ? `<div class="muted">Preflight: ${il.preflight_failures.map(esc).join("; ")}</div>` : ""}
    ${il.image_url ? `<img src="${esc(il.image_url)}?t=${Math.floor(S.now)}" alt="Generated event illustration">` : ""}</div>`;
}

function renderFindings(run) {
  const byUnit = {};
  for (const f of Object.values(run.findings)) (byUnit[f.unit_id] ||= []).push(f);
  $("findings").innerHTML = Object.keys(run.units).filter((u) => byUnit[u]).map((u) => `<div class="unit"><div class="uh">${esc(u)}</div>
    <table>${byUnit[u].map((f) => `<tr data-f="${esc(f.id)}"><td class="mono" style="width:220px">${esc(f.id)}</td><td>${fmtVal(f.value)}</td>
      <td><span class="ev ${esc(String(f.evidence.status).split(" ")[0])}">${esc(f.evidence.status)}</span>
        ${(f.checks || []).filter((c) => c.ok === false || ["calendar_date", "totals", "weekday"].includes(c.check)).map(chk).join("")}</td>
      <td class="st ${esc(f.status)}">${esc(f.status)}${f.review_note ? " · " + esc(f.review_note) : ""}</td>
      <td class="mono muted">${esc(f.worker)}</td></tr>`).join("")}</table></div>`).join("") || '<span class="muted">No findings yet.</span>';
}

function renderEvents(run) {
  const t0 = run.timing.submitted;
  $("events").innerHTML = run.events.slice().reverse().map((e) =>
    `<div class="t-${esc(e.type)}">+${(e.t - t0).toFixed(1).padStart(6)}s  ${esc(e.type.padEnd(11))} ${esc(e.msg)}</div>`).join("");
}

// ---------------------------------------------------------------- source viewer
document.addEventListener("click", (ev) => {
  const el = ev.target.closest("[data-f]");
  if (el) openFinding(el.dataset.f);
});
$("vClose").onclick = () => $("viewer").close();

function openFinding(fid) {
  const run = S.run, f = run.findings[fid];
  if (!f) return;
  const u = run.units[f.unit_id];
  const src = `/runs/${encodeURIComponent(run.id)}/src/${encodeURIComponent(u.doc)}`;
  $("vTitle").textContent = `${f.id}  ·  ${u.unit_id}`;
  let html = "";
  if (u.kind === "image") {
    const pct = (bb, cls) => { const [x1, y1, x2, y2] = bb.map((v) => Math.max(0, Math.min(1000, v)) / 10);
      return `<div class="${cls}" style="left:${x1}%;top:${y1}%;width:${x2 - x1}%;height:${y2 - y1}%"></div>`; };
    const ocr = u.ocr;
    const boxes = ocr ? (ocr.lines || []).map((ln) => pct(ln.bbox, "ocrbox")).join("") : "";
    const box = f.bbox ? pct(f.bbox, "bbox") : "";
    let otext = "";
    if (ocr) {
      const t = u.text || "", m = f.evidence && f.evidence.match;
      otext = `<div class="srcnote">OCR text (${esc((ocr.models || {}).det || "OCR")}, ${(ocr.lines || []).length} boxes; quote checked against this text):</div>
        <pre>${m ? esc(t.slice(0, m[0])) + "<mark>" + esc(t.slice(m[0], m[1])) + "</mark>" + esc(t.slice(m[1])) : esc(t)}</pre>`;
    }
    html = `<div class="srcnote">Original scanned image. ${ocr ? "Thin boxes = text the OCR found. " : ""}${f.bbox ? "Highlighted box = the OCR line this value came from." : "No image region for this value."}</div>
      <div class="imgwrap"><img src="${src}" alt="${esc(u.unit_id)}">${boxes}${box}</div>${otext}`;
  } else {
    const text = u.text || "";
    let a = -1, b = -1;
    if (f.evidence && f.evidence.match) [a, b] = f.evidence.match;
    else if (f.quote) { a = text.toLowerCase().indexOf(f.quote.toLowerCase()); b = a >= 0 ? a + f.quote.length : -1; }
    const body = a >= 0 ? esc(text.slice(0, a)) + "<mark>" + esc(text.slice(a, b)) + "</mark>" + esc(text.slice(b)) : esc(text);
    const pdf = u.doc.toLowerCase().endsWith(".pdf");
    html = `<div class="srcnote">${pdf ? `Text of PDF page ${u.page}. <a href="${src}#page=${u.page}" target="_blank" rel="noopener">Open the original PDF at page ${u.page} ↗</a>`
      : `Passage ${esc(u.locator || "")} of <a href="${src}" target="_blank" rel="noopener">${esc(u.doc)} ↗</a>`}
      ${a >= 0 ? "· highlighted = supporting quote" : "· the quote could not be located in this source"}</div><pre>${body}</pre>`;
  }
  $("vSrc").innerHTML = html;
  const row = (k, v) => `<dt>${k}</dt><dd>${v}</dd>`;
  $("vMeta").innerHTML = `<dl>${row("field", `<code>${esc(f.field)}</code> (${esc(f.type)})`)}${row("value as written", fmtVal(f.value))}
    ${row("normalised", fmtVal(f.value_norm))}${row("supporting quote", f.quote ? "“" + esc(f.quote) + "”" : '<span class="null">none</span>')}
    ${row("evidence check", `<span class="ev ${esc(String(f.evidence.status).split(" ")[0])}">${esc(f.evidence.status)}</span> ${f.evidence.score != null ? "score " + f.evidence.score : ""}`)}
    ${row("quote contains value", f.value_in_quote === null || f.value_in_quote === undefined ? "n/a" : f.value_in_quote ? "yes" : "<b style='color:var(--bad)'>no</b>")}
    ${row("code checks", (f.checks || []).map((c) => `${chk(c)} <span class="muted">${esc(c.detail)}</span>`).join("<br>") || "none")}
    ${row("review status", `<span class="st ${esc(f.status)}">${esc(f.status)}</span> ${esc(f.review_note || "")}`)}
    ${f.superseded_by ? row("superseded by", `<button class="chip" data-f="${esc(f.superseded_by)}">${esc(f.superseded_by)}</button>`) : ""}
    ${f.recheck_of ? row("recheck of", `<button class="chip" data-f="${esc(f.recheck_of)}">${esc(f.recheck_of)}</button>`) : ""}
    ${row("read by", `<span class="mono">${esc(f.worker)}</span> on ${esc(f.hostname)}`)}${row("model", `<code>${esc(f.model)}</code>`)}
    ${row("job", `<span class="mono">${esc(f.job_short)}</span> (${esc(f.kind)}, attempt ${f.attempt})`)}
    ${row("source file", `<a href="${src}" target="_blank" rel="noopener">${esc(u.doc)} ↗</a>`)}</dl>`;
  if (!$("viewer").open) $("viewer").showModal();
}

// ---------------------------------------------------------------- submit
$("runSel").onchange = (e) => { RUN = e.target.value; history.replaceState(null, "", "?run=" + RUN); tick(); };

async function startRun(body) {
  const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json();
  if (j.run_id) { RUN = j.run_id; history.replaceState(null, "", "?run=" + RUN); lastRunsKey = ""; tick(); }
  else alert(j.error || "failed");
}
$("runDemo").onclick = () => startRun({ question: $("question").value, packet: "demo" });
$("runClub").onclick = () => startRun({ question: $("question").value, packet: "club" });
async function readFiles() {
  const fs = [...$("files").files];
  return Promise.all(fs.map((f) => new Promise((res) => {
    const rd = new FileReader();
    rd.onload = () => res({ name: f.name, data_b64: rd.result.split(",")[1] });
    rd.readAsDataURL(f);
  })));
}
$("runUpload").onclick = async () => {
  const files = await readFiles();
  if (!files.length) return alert("Choose files first");
  startRun({ question: $("question").value, files });
};
$("runAsk").onclick = async () => {
  const q = $("question").value.trim();
  if (!q) return alert("Type a question or task first");
  const files = await readFiles();
  startRun({ question: q, files, options: { mode: "general", illustration: false } });
};

// ---------------------------------------------------------------- general mode: plan -> device outputs -> answer
function mdLite(s) {  // minimal, safe formatting: escape everything, then code fences, bold and line breaks
  let h = esc(s || "");
  h = h.replace(/```[a-zA-Z0-9]*\n([\s\S]*?)```/g, (m, c) => `<pre class="code">${c}</pre>`);
  h = h.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/^#{1,4} (.*)$/gm, "<b>$1</b>");
  return h.replace(/\n/g, "<br>");
}

function renderGeneral(run) {
  const g = run.general || {}, plan = g.plan, res = g.results || {}, out = g.answer;
  const jobOf = (tid) => run.jobs.find((j) => j.short === tid) || {};
  let h = `<h2>Answer <span class="muted">· ${esc(run.coordinator || "")}</span></h2>`;
  if ((run.coordinator_fallback || []).length) h += `<div class="warnings">Gemma could not combine the results: the task outputs are shown as they are.</div>`;
  if (!plan) {
    h += `<p class="muted">${run.status === "error" ? "Run failed: " + esc(run.error) : "Gemma is planning…"}</p>`;
    $("answer").innerHTML = h; return;
  }
  h += out ? `<div class="general-answer">${mdLite(out.answer)}</div>` +
      ((out.open_questions || []).length ? `<div class="section-label">Still open</div><ul>${out.open_questions.map((q) => `<li>${esc(q)}</li>`).join("")}</ul>` : "")
    : `<p class="muted">The devices are working; Gemma combines their outputs when they finish…</p>`;
  h += `<div class="section-label">Gemma's plan: ${esc(plan.summary || "")}</div><div class="tasks">`;
  for (const t of plan.tasks) {
    const r = res[t.id] || {}, j = jobOf(t.id), last = (j.history || [])[(j.history || []).length - 1];
    const srcs = (t.unit_ids && t.unit_ids.length ? t.unit_ids : t.auto_units || []);
    h += `<details class="task" ${r.text || r.image_url ? "open" : ""}><summary><b class="mono">${esc(t.id)}</b> <span class="badge">${esc(t.capability)}</span>
        <span class="state ${esc(j.state || "")}">${esc(j.state || "planned")}</span>
        ${last ? `on <b>${esc(last.worker)}</b> <code>${esc(last.model || "")}</code>` : ""} ${r.seconds ? `· ${r.seconds} s` : ""}
        ${(t.depends_on || []).length ? `<span class="muted">· uses ${t.depends_on.map(esc).join(", ")}</span>` : ""}</summary>
      <div class="muted">Instruction: ${esc(t.instruction)}</div>
      ${srcs.length ? `<div class="muted">Sources: ${srcs.map(esc).join(", ")}${t.auto_units ? " (picked by MiniLM)" : ""}</div>` : ""}
      ${r.image_url ? `<img class="taskimg" src="${esc(r.image_url)}" alt="image from ${esc(t.id)}">` : ""}
      ${r.text ? `<div class="taskout">${mdLite(r.text)}</div>` : ""}
      ${r.error ? `<div class="warnings">Failed: ${esc(r.error)}</div>` : ""}</details>`;
  }
  $("answer").innerHTML = h + "</div>";
}
