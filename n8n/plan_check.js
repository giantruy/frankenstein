// Plan structure check that runs INSIDE n8n ("Check plan structure" Code node, Gemma branch of the "Frankenstein" workflow) on every plan Gemma
// returns, before the dispatcher sees it. tools/build_n8n.py inlines this file; tools/n8n_emulator.py runs it with node.
// The dispatcher validates the plan again (field catalog, auto-repairs); errors from both go back to Gemma for repair.
function checkPlan(plan, ctx) {
  const errors = [];
  if (!plan || typeof plan !== 'object') return ['plan is not a JSON object'];
  const jobs = Array.isArray(plan.jobs) ? plan.jobs : null;
  if (!jobs || jobs.length === 0) return ['plan.jobs must be a non-empty array'];
  const units = new Map((ctx.units || []).map(u => [u.unit_id, u]));
  const caps = new Set(ctx.capabilities || ['text']);
  const schemas = new Set(ctx.schemas || []);
  const ids = new Set();
  for (const j of jobs) {
    const id = j && j.id;
    if (!id || typeof id !== 'string') { errors.push('a job has no id'); continue; }
    if (ids.has(id)) errors.push(`duplicate job id ${id}`);
    ids.add(id);
    if (!units.has(j.unit_id)) errors.push(`${id}: unit_id ${JSON.stringify(j.unit_id)} is not in the uploaded inventory`);
    if (!Array.isArray(j.capabilities) || j.capabilities.length !== 1 || !caps.has(j.capabilities[0]))
      errors.push(`${id}: capabilities must be one of ${[...caps].join(', ')}`);
    const sch = j.output_schema || {};
    if (!sch.name || (schemas.size && !schemas.has(sch.name) && !(sch.custom_fields || []).length))
      errors.push(`${id}: output_schema.name ${JSON.stringify(sch.name)} is not a known schema`);
    if (!Array.isArray(j.depends_on)) errors.push(`${id}: depends_on must be an array`);
    if (!j.task || !String(j.task).trim()) errors.push(`${id}: empty task`);
  }
  // dependencies exist and form no cycle
  const graph = new Map(jobs.filter(j => j && j.id).map(j => [j.id, (j.depends_on || [])]));
  for (const [id, deps] of graph) for (const d of deps) if (!graph.has(d)) errors.push(`${id}: depends_on unknown job ${d}`);
  const state = new Map();
  const visit = (n) => {
    if (state.get(n) === 1) return true;
    if (state.get(n) === 2) return false;
    state.set(n, 1);
    const cyc = (graph.get(n) || []).some(m => graph.has(m) && visit(m));
    state.set(n, 2);
    return cyc;
  };
  for (const n of graph.keys()) if (visit(n)) { errors.push('dependency cycle'); break; }
  return errors;
}
// General mode (any question): tasks for capable devices, built by Gemma in the "plan_general" stage.
function checkGeneralPlan(plan, ctx) {
  const errors = [];
  if (!plan || !Array.isArray(plan.tasks)) return ['plan.tasks must be an array'];
  // no tasks is fine when a scanned image is attached: its OCR text goes straight to Gemma for the answer
  // ... and when a chat follow-up only reworks the conversation (Gemma rewrites its earlier answer itself)
  const hasScan = (ctx.units || []).some(u => u.kind === 'image');
  if (plan.tasks.length === 0 && !hasScan && !ctx.has_history) return ['plan.tasks must be a non-empty array'];
  if (plan.tasks.length > 8) errors.push('too many tasks (max 8)');
  const caps = new Set(ctx.capabilities || []);
  const units = new Set((ctx.units || []).map(u => u.unit_id));
  const ids = new Set(plan.tasks.map(t => t && t.id));
  if (ids.size !== plan.tasks.length) errors.push('task ids are not unique');
  for (const t of plan.tasks) {
    if (!caps.has(t.capability)) errors.push(`${t.id}: capability ${JSON.stringify(t.capability)} has no online device`);
    if (!t.instruction || !String(t.instruction).trim()) errors.push(`${t.id}: empty instruction`);
    for (const u of t.unit_ids || []) if (!units.has(u)) errors.push(`${t.id}: unknown unit_id ${u}`);
    for (const d of t.depends_on || []) if (!ids.has(d) || d === t.id) errors.push(`${t.id}: depends_on unknown task ${d}`);
  }
  return errors;
}
if (typeof module !== 'undefined') module.exports = { checkPlan, checkGeneralPlan };
