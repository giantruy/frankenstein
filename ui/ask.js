"use strict";
// Frankenstein chat: talk to the cluster over several turns. Each message is one run (Gemma plans, machines work,
// Gemma answers); the dispatcher keeps the chat, gives Gemma the earlier turns and keeps earlier files available.
// Full detail of any run lives at /board.
const $ = (id) => document.getElementById(id);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const MACHINE = { pi5: "Raspberry Pi", debian4: "macbian", "win11-coder": "Coder laptop", "win11-ocr": "OCR laptop",
  "win10-sd": "Image laptop", "win10-think": "Reasoning laptop", main: "Main laptop" };
const DOING = { information: "finding facts", writing: "writing", code: "coding", reasoning: "reasoning", image: "drawing",
  web: "searching the web" };
const CAP_OF = { text: "information", summarize: "writing", code: "code", check: "reasoning", illustrate: "image", ocr: "ocr",
  web: "web" };
const name = (wid) => MACHINE[wid] || wid;
const num = (v) => (Number.isFinite(Number(v)) ? String(Number(v)) : "?");  // server/worker numbers: never markup
const ALLOWED = [".txt", ".eml", ".md", ".pdf", ".png", ".jpg", ".jpeg", ".webp"];  // same list as the dispatcher
const MAX_MB = 40;
const FINISHED = (st) => st === "done" || st === "error";
const ICON = {
  copy: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/></svg>',
  check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>',
  send: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 19V5M6 11l6-6 6 6"/></svg>',
  busy: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3a9 9 0 1 0 9 9"/></svg>',
};

const params = new URLSearchParams(location.search);
let CHAT = params.get("chat");
let turns = [];          // run views of this chat, oldest first
let files = [];          // files picked for the next message
let poll = null;
let sending = false;
let allChats = [];
let drawnTurns = 0;

// ---------------------------------------------------------------- theme: system / light / dark / frankenstein (remembered)
const THEMES = ["system", "light", "dark", "frankenstein"];
let theme = localStorage.getItem("frank-theme") || "system";
if (!THEMES.includes(theme)) theme = "system";
const media = matchMedia("(prefers-color-scheme: dark)");
function applyTheme() {
  const cl = document.documentElement.classList;
  cl.toggle("frank", theme === "frankenstein");
  cl.toggle("dark", theme === "dark" || (theme === "system" && media.matches));
  $("themeLabel").textContent = "Theme: " + theme;
}
media.addEventListener("change", applyTheme);
$("themeBtn").onclick = () => { theme = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length]; localStorage.setItem("frank-theme", theme); applyTheme(); };
applyTheme();

// ---------------------------------------------------------------- sidebar: hidden on desktop by choice, slides over on phones
const narrow = () => matchMedia("(max-width: 900px)").matches;
if (localStorage.getItem("frank-sidebar") === "hidden") document.body.classList.add("side-hidden");
function setSide(open) {
  if (narrow()) document.body.classList.toggle("side-open", open);
  else { document.body.classList.toggle("side-hidden", !open); localStorage.setItem("frank-sidebar", open ? "shown" : "hidden"); }
  $("chatsToggle").setAttribute("aria-expanded", String(open));
  $("scrim").hidden = !(open && narrow());
}
$("chatsToggle").onclick = () => setSide(true);
$("sideClose").onclick = () => setSide(false);
$("scrim").onclick = () => setSide(false);
const closeChats = () => { if (narrow()) setSide(false); };

// ---------------------------------------------------------------- which machines are on
async function refreshReady() {
  try {
    const s = await (await fetch("/api/state")).json();
    const on = s.workers.filter((w) => w.status !== "offline" && w.enabled !== false && (w.capabilities || []).some((c) => CAP_OF[c]));
    const r = $("ready");
    if (!on.length) { r.textContent = "No machines are on"; r.title = "Start the model servers, then reload this page."; r.className = "ready none"; return; }
    const names = on.map((w) => name(w.worker_id));
    r.textContent = `${on.length} machine${on.length === 1 ? "" : "s"} ready`;
    r.title = names.join(", ");
    r.className = "ready";
  } catch { $("ready").textContent = "Can't reach Frankenstein"; $("ready").className = "ready none"; }
}
refreshReady();
setInterval(() => { if (!poll) refreshReady(); }, 8000);

// ---------------------------------------------------------------- conversations list (+ search)
async function loadChats() {
  try { allChats = (await (await fetch("/api/chats")).json()).chats || []; } catch { return; }
  drawChats();
}
function drawChats() {
  const q = $("chatSearch").value.trim().toLowerCase();
  const list = q ? allChats.filter((c) => c.title.toLowerCase().includes(q)) : allChats;
  $("chatList").innerHTML = list.length ? list.map((c) =>
    `<li><a href="/?chat=${encodeURIComponent(c.id)}" class="${c.id === CHAT ? "current" : ""}" data-chat="${esc(c.id)}"
       title="${esc(c.title)}">${esc(c.title)}<small>${num(c.turns)} message${c.turns === 1 ? "" : "s"} · ${esc(ago(c.updated))}</small></a></li>`).join("")
    : `<li class="empty">${q ? "No matches." : "No conversations yet."}</li>`;
  $("chatList").querySelectorAll("a[data-chat]").forEach((a) => a.onclick = (e) => { e.preventDefault(); openChat(a.dataset.chat); closeChats(); });
}
$("chatSearch").oninput = drawChats;
function ago(t) {
  const s = Date.now() / 1000 - t;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(t * 1000).toLocaleDateString();
}
$("newChat").onclick = () => { openChat(null); closeChats(); $("q").focus(); };
$("deleteChat").onclick = async () => {
  if (!CHAT || !confirm("Delete this conversation? The machines' work stays on the machine details page.")) return;
  await fetch(`/api/chats/${encodeURIComponent(CHAT)}/delete`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
  openChat(null);
  loadChats();
};

// ---------------------------------------------------------------- open a chat
async function openChat(id) {
  CHAT = id;
  history.replaceState(null, "", id ? "?chat=" + encodeURIComponent(id) : "/");
  turns = [];
  drawnTurns = 0;
  clearInterval(poll); poll = null;
  if (id) await refreshChat();
  draw();
  drawChats();
  loadChats();
}
async function refreshChat() {
  if (!CHAT) return;
  try {
    const r = await fetch("/api/chats/" + encodeURIComponent(CHAT));
    if (!r.ok) { CHAT = null; history.replaceState(null, "", "/"); return; }
    const c = await r.json();
    turns = c.turns || [];
    $("chatTitle").textContent = c.title;
    document.title = c.title + " · Frankenstein";
  } catch { /* keep what we have */ }
}
function follow() {
  clearInterval(poll);
  poll = setInterval(async () => {
    await refreshChat();
    draw();
    if (turns.every((t) => FINISHED(t.status))) { clearInterval(poll); poll = null; setBusy(false); refreshReady(); loadChats(); }
  }, 1500);
}

// ---------------------------------------------------------------- files
$("addFiles").onclick = () => $("files").click();
$("files").onchange = () => {
  const picked = [...$("files").files];
  const bad = picked.filter((f) => !ALLOWED.some((x) => f.name.toLowerCase().endsWith(x)));
  const big = picked.filter((f) => f.size > MAX_MB * 2 ** 20);
  files = files.concat(picked.filter((f) => !bad.includes(f) && !big.includes(f)));
  $("files").value = "";
  drawFiles();
  if (bad.length || big.length) alert([bad.length ? `Not attached (only ${ALLOWED.join(" ")}): ${bad.map((f) => f.name).join(", ")}` : "",
    big.length ? `Too large (max ${MAX_MB} MB): ${big.map((f) => f.name).join(", ")}` : ""].filter(Boolean).join("\n"));
};
function drawFiles() {
  $("fileList").innerHTML = files.map((f, i) =>
    `<li>${esc(f.name)}<button type="button" aria-label="Remove ${esc(f.name)}" data-i="${i}">×</button></li>`).join("");
  $("fileList").querySelectorAll("button").forEach((b) => b.onclick = () => { files.splice(+b.dataset.i, 1); drawFiles(); });
}
const readFile = (f) => new Promise((res) => { const rd = new FileReader(); rd.onload = () => res({ name: f.name, data_b64: rd.result.split(",")[1] }); rd.readAsDataURL(f); });
const docsOf = (run) => [...new Set(Object.values(run.units || {}).map((u) => u.doc).filter(Boolean))];

// ---------------------------------------------------------------- composer: grows with the text; Enter sends, Shift+Enter = new line
function autosize() { const t = $("q"); t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, innerHeight * 0.4) + "px"; }
$("q").addEventListener("input", () => { autosize(); updateSend(); });
$("q").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("askForm").requestSubmit(); }
});
const updateSend = () => { $("askBtn").disabled = sending || !!poll || !$("q").value.trim(); };
function setBusy(on) {
  $("askBtn").classList.toggle("busy", on);
  $("askBtn").innerHTML = on ? ICON.busy : ICON.send;
  $("askBtn").setAttribute("aria-label", on ? "Working…" : "Send");
  updateSend();
}
$("askForm").onsubmit = async (e) => {
  e.preventDefault();
  const q = $("q").value.trim();
  if (!q || sending || poll) { $("q").focus(); return; }
  sending = true;
  setBusy(true);
  try {
    const body = { question: q, files: await Promise.all(files.map(readFile)),
      options: { mode: "general", illustration: false, ...(CHAT ? { chat_id: CHAT } : {}) } };
    const r = await fetch("/api/runs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const j = await r.json();
    if (!j.run_id) throw new Error(j.error || "no run id");
    if (j.chat_id && j.chat_id !== CHAT) { CHAT = j.chat_id; history.replaceState(null, "", "?chat=" + encodeURIComponent(CHAT)); }
    $("q").value = ""; autosize(); files = []; drawFiles();
    await refreshChat();
    draw();
    follow();
    loadChats();
  } catch (err) {
    alertTurn(`Frankenstein didn't accept the message: ${err.message}. Check the main laptop and try again.`);
    setBusy(false);
  } finally { sending = false; updateSend(); }
};
function alertTurn(msg) {
  const li = document.createElement("li");
  li.className = "turn"; li.innerHTML = `<p class="status err">${esc(msg)}</p>`;
  $("thread").appendChild(li);
}

// ---------------------------------------------------------------- draw the conversation
function draw() {
  const inChat = turns.length > 0;
  document.body.classList.toggle("in-chat", inChat);
  $("chatHead").hidden = !inChat;
  if (!inChat) document.title = "Frankenstein";
  $("q").placeholder = inChat ? "Reply, or ask a follow-up" : "Type a message";
  const last = turns[turns.length - 1];
  $("detailsLink").href = last ? "/board?run=" + encodeURIComponent(last.id) : "/board";
  const docs = [...new Set(turns.flatMap(docsOf))];
  $("chatFiles").hidden = !docs.length;
  $("chatFiles").textContent = docs.length ? `Files in this conversation: ${docs.join(", ")}` : "";
  const grew = turns.length > drawnTurns;
  const openHow = [...$("thread").querySelectorAll("details.how")].map((d) => d.open);  // keep what the reader opened
  $("thread").innerHTML = turns.map((run, i) => turnHTML(run, i === turns.length - 1, i)).join("");
  $("thread").querySelectorAll("details.how").forEach((d, i) => { if (openHow[i]) d.open = true; });
  $("thread").querySelectorAll("[data-copy]").forEach((b) => b.onclick = () => copyAnswer(b));
  if (grew) $("conversation").scrollTop = $("conversation").scrollHeight;
  drawnTurns = turns.length;
  if (!poll && !sending) setBusy(false);
}

function turnHTML(run, latest, i) {
  const g = run.general || {}, out = g.answer, st = run.status;
  const own = docsOf(run).filter((d) => !((run.options || {}).carried_files || []).includes(d));
  let h = `<li class="turn"><div class="you"><div class="bubble">${esc(run.question)}</div>` +
    (own.length ? `<div class="attached">${own.map((d) => `<span>${esc(d)}</span>`).join("")}</div>` : "") + `</div><div class="reply">`;
  if (!FINISHED(st) || (latest && st === "error")) h += progressHTML(run);
  if (out) {
    const res = g.results || {};
    const imgs = Object.values(res).filter((r) => r.image_url).map((r) => `<img src="${esc(r.image_url)}" alt="Image made by ${esc(name(r.device))}">`).join("");
    h += `<article class="answer" id="ans${i}">${(run.coordinator_fallback || []).length
      ? `<p class="status err">Gemma couldn't combine the results, so each machine's work is shown as it came back.</p>` : ""}${render(out.answer)}${imgs}</article>`;
    const open = out.open_questions || [];
    if (open.length) h += `<section class="open"><h2>Still open</h2><ul>${open.map((q) => `<li>${esc(q)}</li>`).join("")}</ul></section>`;
    const secs = run.timing && run.timing.done ? Math.round(run.timing.done - run.timing.submitted) : null;
    h += `<div class="msg-actions"><button type="button" class="icon-btn" data-copy="ans${i}" aria-label="Copy answer" title="Copy">${ICON.copy}</button>` +
      (secs != null ? `<span class="stat">${num(secs)} s</span>` : "") +
      `<a href="/board?run=${esc(run.id)}">details</a></div>`;
    h += howHTML(run);
  } else if (st === "error" && !latest) {
    h += `<p class="status err">This message didn't finish: ${esc(run.error || "")}</p>`;
  }
  return h + "</div></li>";
}

async function copyAnswer(btn) {
  const el = document.getElementById(btn.dataset.copy);
  try { await navigator.clipboard.writeText(el ? el.innerText : ""); btn.innerHTML = ICON.check; setTimeout(() => { btn.innerHTML = ICON.copy; }, 1500); }
  catch { /* clipboard blocked: nothing to do */ }
}

function progressHTML(run) {
  const g = run.general || {}, plan = g.plan, st = run.status;
  const jobOf = (tid) => (run.jobs || []).find((j) => j.short === tid) || {};
  const steps = [{ label: "Gemma plans", cls: st === "planning" || st === "submitted" ? "active" : plan ? "done" : st === "error" ? "failed" : "" }];
  for (const t of (plan && plan.tasks) || []) {
    const j = jobOf(t.id), last = (j.history || [])[(j.history || []).length - 1];
    const cls = j.state === "done" ? "done" : j.state === "failed" ? "failed" : j.state === "leased" ? "active" : "";
    steps.push({ label: `${last ? name(last.worker) : "waiting for a machine"} · ${DOING[t.capability] || t.capability}`, cls });
  }
  steps.push({ label: "Gemma answers", cls: st === "finalizing" ? "active" : g.answer ? "done" : "" });
  const busy = ((plan && plan.tasks) || []).filter((t) => jobOf(t.id).state === "leased").map((t) => name(jobOf(t.id).history.slice(-1)[0].worker));
  let status;
  if (st === "error") status = `<p class="status err">The cluster couldn't finish: ${esc(run.error)}. Send it again, or open <a href="/board?run=${esc(run.id)}">machine details</a> to see which machine stopped.</p>`;
  else status = `<p class="status"><span class="spinner" aria-hidden="true"></span>${esc(st === "planning" || st === "submitted" ? "Gemma is reading the conversation…"
    : st === "finalizing" ? "Gemma is writing the answer…"
    : busy.length ? `${busy.join(" and ")} ${busy.length === 1 ? "is" : "are"} working on it…` : plan && !plan.tasks.length ? "Gemma is answering…" : "Waiting for a free machine…")}</p>`;
  return `<div class="progress">${status}<ol class="steps" aria-label="Progress">${steps.map((s) => `<li class="${s.cls}">${esc(s.label)}</li>`).join("")}</ol></div>`;
}

function howHTML(run) {
  const g = run.general || {}, plan = g.plan, res = g.results || {};
  if (!plan || !plan.tasks.length) return "";
  const jobOf = (tid) => (run.jobs || []).find((j) => j.short === tid) || {};
  const rows = plan.tasks.map((t) => {
    const r = res[t.id] || {}, j = jobOf(t.id), last = (j.history || [])[(j.history || []).length - 1];
    const who = last ? `<b>${esc(name(last.worker))}</b> (${esc(last.model || "")})` : "not started";
    const body = r.image_url ? `<img src="${esc(r.image_url)}" alt="">` : r.text ? render(r.text) : r.error ? `<p class="status err">Failed: ${esc(r.error)}</p>` : "";
    return `<div class="task"><div class="task-head">${who} ${esc(DOING[t.capability] || t.capability)}${r.seconds ? `, ${num(r.seconds)} s` : ""}: ${esc(t.instruction)}</div><div class="task-body">${body}</div></div>`;
  }).join("");
  const n = plan.tasks.length;
  return `<details class="how"><summary>How ${n} machine${n === 1 ? "" : "s"} helped</summary><div class="how-body">${rows}</div></details>`;
}

// ---------------------------------------------------------------- safe, small markdown: escape first, then format
// Links (web sources): the text is already escaped; only http(s) targets become links, opened in a new tab with no
// referrer and no access to this page. Anything else (javascript:, data:, ...) stays plain text.
function links(escaped) {
  const safe = (u) => { try { const x = new URL(u.replace(/&amp;/g, "&")); return /^https?:$/.test(x.protocol) ? x.href : null; } catch { return null; } };
  const a = (href, label) => `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer nofollow">${label}</a>`;
  return escaped
    .replace(/\[([^\]]{1,200})\]\((https?:\/\/[^\s)]+)\)/g, (m, label, u) => { const h = safe(u); return h ? a(h, label) : m; })
    .replace(/(^|[\s(])(https?:\/\/[^\s<)"]+[^\s<)".,;:!?])/g, (m, pre, u) => { const h = safe(u); return h ? pre + a(h, u) : m; });
}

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
    l = links(l);
    html += item ? `<li>${l}</li>` : l.startsWith("<h3>") ? l : l.trim() ? `<p>${l}</p>` : "";
  }
  if (inList) html += "</ul>";
  return html.replace(/<p>\u0000(\d+)\u0000<\/p>|\u0000(\d+)\u0000/g, (m, a, b) => `<pre><code>${esc(blocks[+(a ?? b)])}</code></pre>`);
}

// ---------------------------------------------------------------- start
(async () => {
  const run = params.get("run");  // old links (?run=...) open the chat that message belongs to
  if (!CHAT && run) {
    try {
      const v = (await (await fetch("/api/state?run=" + encodeURIComponent(run))).json()).run;
      if (v && v.options && v.options.chat_id) CHAT = v.options.chat_id;
    } catch { /* fall through to a new chat */ }
  }
  await openChat(CHAT);
  if (turns.some((t) => !FINISHED(t.status))) { setBusy(true); follow(); }
  updateSend();
})();
