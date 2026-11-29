"use strict";
// Frankenstein simple page: ask -> watch the seam -> read the answer. Full detail lives at /board.
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const MACHINE = { pi5: "Raspberry Pi", debian4: "macbian", "win11-coder": "Coder laptop", "win11-ocr": "OCR laptop",
  "win10-sd": "Image laptop", "win10-think": "Reasoning laptop" };
const DOING = { information: "finding facts", writing: "writing", code: "coding", reasoning: "reasoning", image: "drawing" };
const CAP_OF = { text: "information", summarize: "writing", code: "code", check: "reasoning", illustrate: "image", ocr: "ocr" };
const name = (wid) => MACHINE[wid] || wid;

let RUN = new URLSearchParams(location.search).get("run");
let files = [];
let timer = null;

// ---------------------------------------------------------------- which machines are on
async function refreshReady() {
  try {
    const s = await (await fetch("/api/state")).json();
    const on = s.workers.filter((w) => w.status !== "offline" && w.enabled !== false && (w.capabilities || []).some((c) => CAP_OF[c]));
    const r = $("ready");
    if (!on.length) {
      r.textContent = "No machines are on. Start the model servers, then reload this page.";
      r.className = "ready none";
      return;
    }
    const names = on.map((w) => name(w.worker_id));
    const list = names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : names[0];
    r.textContent = `${on.length} machine${on.length === 1 ? "" : "s"} ready: ${list}.`;
    r.className = "ready";
  } catch { $("ready").textContent = "Can't reach Frankenstein. Check that the main laptop is running it."; }
}
refreshReady();
setInterval(() => { if (!timer) refreshReady(); }, 8000);

// ---------------------------------------------------------------- files
$("addFiles").onclick = () => $("files").click();
$("files").onchange = () => { files = files.concat([...$("files").files]); $("files").value = ""; drawFiles(); };
function drawFiles() {
  $("fileList").innerHTML = files.map((f, i) =>
    `<li>${esc(f.name)}<button type="button" aria-label="Remove ${esc(f.name)}" data-i="${i}">×</button></li>`).join("");
  $("fileList").querySelectorAll("button").forEach((b) => b.onclick = () => { files.splice(+b.dataset.i, 1); drawFiles(); });
}
const readFile = (f) => new Promise((res) => { const rd = new FileReader(); rd.onload = () => res({ name: f.name, data_b64: rd.result.split(",")[1] }); rd.readAsDataURL(f); });

// ---------------------------------------------------------------- ask
document.querySelectorAll(".example").forEach((b) => b.onclick = () => { $("q").value = b.textContent; $("q").focus(); });
$("q").addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) $("askForm").requestSubmit(); });
$("askForm").onsubmit = async (e) => {
  e.preventDefault();
  const q = $("q").value.trim();
  if (!q) { $("q").focus(); return; }
  $("askBtn").disabled = true; $("askBtn").textContent = "Asking…";
  try {
    const body = { question: q, files: await Promise.all(files.map(readFile)), options: { mode: "general", illustration: false } };
    const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!j.run_id) throw new Error(j.error || "no run id");
    RUN = j.run_id;
    history.replaceState(null, "", "?run=" + RUN);
    files = []; drawFiles();
    follow();
  } catch (err) {
    showRun(); $("status").textContent = `Frankenstein didn't accept the request: ${err.message}. Check the main laptop and ask again.`;
    $("status").className = "status err"; resetButton();
  }
};
const resetButton = () => { $("askBtn").disabled = false; $("askBtn").textContent = "Ask"; };
const showRun = () => { $("run").hidden = false; $("examples").hidden = true; };

// ---------------------------------------------------------------- follow a run
function follow() {
  showRun();
  clearInterval(timer);
  tick();
  timer = setInterval(tick, 1500);
}
async function tick() {
  let run;
  try { run = (await (await fetch("/api/state?run=" + encodeURIComponent(RUN))).json()).run; } catch { return; }
  if (!run) return;
  $("detailsLink").href = "/board?run=" + encodeURIComponent(run.id);
  if (!$("q").value && run.question) $("q").value = run.question;
  draw(run);
  if (run.status === "done" || run.status === "error") { clearInterval(timer); timer = null; resetButton(); refreshReady(); }
}

function draw(run) {
  const g = run.general || {}, plan = g.plan, res = g.results || {}, st = run.status;
  const jobOf = (tid) => (run.jobs || []).find((j) => j.short === tid) || {};
  // the seam
  const steps = [{ label: "Your request", cls: "done" },
    { label: "Gemma plans", cls: st === "planning" || st === "submitted" ? "active" : plan ? "done" : st === "error" ? "failed" : "" }];
  for (const t of (plan && plan.tasks) || []) {
    const j = jobOf(t.id), last = (j.history || [])[(j.history || []).length - 1];
    const who = last ? name(last.worker) : "waiting for a machine";
    const cls = j.state === "done" ? "done" : j.state === "failed" ? "failed" : j.state === "leased" ? "active" : "";
    steps.push({ label: `${who} ${DOING[t.capability] || t.capability}`, cls });
  }
  if (!plan) steps.push({ label: "Machines", cls: "" });
  steps.push({ label: "Gemma combines", cls: st === "finalizing" ? "active" : g.answer ? "done" : "" });
  steps.push({ label: "Answer", cls: st === "done" ? "done" : "" });
  $("seam").innerHTML = steps.map((s) => `<li class="${s.cls}"><span class="step">${esc(s.label)}</span></li>`).join("");
  // status line
  const busy = ((plan && plan.tasks) || []).filter((t) => jobOf(t.id).state === "leased").map((t) => name(jobOf(t.id).history.slice(-1)[0].worker));
  const s = $("status");
  s.className = "status";
  if (st === "error") {
    s.className = "status err";
    s.innerHTML = `The cluster couldn't finish: ${esc(run.error)}. Ask again, or open <a href="/board?run=${esc(run.id)}">machine details</a> to see which machine stopped.`;
  } else if (st === "planning" || st === "submitted") s.textContent = "Gemma is reading your request and deciding which machines should help.";
  else if (st === "finalizing") s.textContent = "Gemma is putting the machines' work together.";
  else if (st === "done") s.textContent = `Done in ${Math.round(run.timing.done - run.timing.submitted)} seconds.`;
  else s.textContent = busy.length ? `${busy.join(" and ")} ${busy.length === 1 ? "is" : "are"} working on it.` : "Waiting for a free machine.";
  // answer
  const out = g.answer;
  $("answer").hidden = !out;
  if (out) {
    const imgs = Object.values(res).filter((r) => r.image_url).map((r) => `<img src="${esc(r.image_url)}" alt="Image made by ${esc(name(r.device))}">`).join("");
    $("answer").innerHTML = (run.coordinator_fallback || []).length
      ? `<p class="status err">Gemma couldn't combine the results, so each machine's work is shown as it came back.</p>` + render(out.answer) + imgs
      : render(out.answer) + imgs;
    const open = out.open_questions || [];
    $("open").hidden = !open.length;
    $("openList").innerHTML = open.map((q) => `<li>${esc(q)}</li>`).join("");
  }
  // how each machine helped
  $("how").hidden = !plan;
  if (plan) {
    $("howList").innerHTML = plan.tasks.map((t) => {
      const r = res[t.id] || {}, j = jobOf(t.id), last = (j.history || [])[(j.history || []).length - 1];
      const who = last ? `<b>${esc(name(last.worker))}</b> (${esc(last.model || "")})` : "not started";
      const body = r.image_url ? `<img src="${esc(r.image_url)}" alt="">` : r.text ? render(r.text) : r.error ? `<p class="status err">Failed: ${esc(r.error)}</p>` : "";
      return `<div class="task"><div class="task-head">${who} ${esc(DOING[t.capability] || t.capability)}${r.seconds ? `, ${r.seconds} s` : ""}: ${esc(t.instruction)}</div><div class="task-body">${body}</div></div>`;
    }).join("");
  }
}

// ---------------------------------------------------------------- safe, small markdown: escape first, then format
function render(md) {
  const blocks = [];
  let s = String(md || "").replace(/```[a-zA-Z0-9]*\r?\n([\s\S]*?)```/g, (m, code) => { blocks.push(code); return `\u0000${blocks.length - 1}\u0000`; });
  s = esc(s);
  const lines = s.split(/\r?\n/);
  let html = "", inList = false;
  for (const line of lines) {
    const item = line.match(/^\s*[-*•]\s+(.*)$/);
    if (item && !inList) { html += "<ul>"; inList = true; }
    if (!item && inList) { html += "</ul>"; inList = false; }
    let l = (item ? item[1] : line)
      .replace(/^#{1,4}\s+(.*)$/, "<h3>$1</h3>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
    html += item ? `<li>${l}</li>` : l.startsWith("<h3>") ? l : l.trim() ? `<p>${l}</p>` : "";
  }
  if (inList) html += "</ul>";
  return html.replace(/<p>\u0000(\d+)\u0000<\/p>|\u0000(\d+)\u0000/g, (m, a, b) => `<pre><code>${esc(blocks[+(a ?? b)])}</code></pre>`);
}

if (RUN) follow();
