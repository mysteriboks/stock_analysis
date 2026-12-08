// Automation view: scheduled re-analysis + alert rules CRUD.
import { $, el, fetchJSON } from "./util.js";
import { toast } from "./ui.js";

const CRON_PRESETS = [
  { label: "Daily at 6pm (weekdays)", value: "0 18 * * 1-5" },
  { label: "Every hour", value: "0 * * * *" },
  { label: "Every 15 minutes", value: "*/15 * * * *" },
  { label: "Weekly (Monday 8am)", value: "0 8 * * 1" },
  { label: "Custom…", value: "" },
];

const RULE_TYPES = [
  { value: "price_above", label: "Price rises above", needsThreshold: true, unit: "$" },
  { value: "price_below", label: "Price falls below", needsThreshold: true, unit: "$" },
  { value: "pct_move_day", label: "Day move exceeds", needsThreshold: true, unit: "%" },
  { value: "target_price_hit", label: "Price reaches analyst target", needsThreshold: false },
  { value: "stop_loss_hit", label: "Price hits stop-loss", needsThreshold: false },
  { value: "recommendation_changed", label: "Recommendation changes", needsThreshold: false },
  { value: "confidence_dropped", label: "Confidence drops by", needsThreshold: true, unit: "(0-1)" },
  { value: "earnings_within_days", label: "Earnings within N days", needsThreshold: true, unit: "days" },
  { value: "score_cross_above", label: "Quant score rises above", needsThreshold: true, needsModel: true, unit: "pts" },
  { value: "score_cross_below", label: "Quant score falls below", needsThreshold: true, needsModel: true, unit: "pts" },
  { value: "insider_buy_above", label: "Insider buy exceeds", needsThreshold: true, needsCsuite: true, unit: "$ USD" },
  { value: "super_investor_new_position", label: "Super investor new 13F position", needsThreshold: false },
  { value: "convergence_at_least", label: "Convergence score at least", needsThreshold: true, unit: "/ 4" },
];

export async function loadAutomation() {
  buildScheduleForm();
  await buildRuleForm();
  $("#schedule-form").onsubmit = onCreateSchedule;
  $("#rule-form").onsubmit = onCreateRule;
  await Promise.all([loadSchedules(), loadRules()]);
}

/* ── Schedules ─────────────────────────────────────────────────────────── */

function buildScheduleForm() {
  const presetSel = $("#schedule-cron-preset");
  presetSel.innerHTML = "";
  CRON_PRESETS.forEach((p) => presetSel.append(el("option", { value: p.value }, p.label)));
  presetSel.onchange = () => {
    const field = $("#schedule-cron-custom-field");
    const custom = $("#schedule-cron-custom");
    if (presetSel.value === "") {
      field.classList.remove("hidden");
      custom.focus();
    } else {
      field.classList.add("hidden");
      custom.value = presetSel.value;
    }
  };
  presetSel.dispatchEvent(new Event("change"));
}

async function loadSchedules() {
  const body = $("#schedule-body");
  body.innerHTML = "";
  let items = [];
  try {
    items = await fetchJSON("/api/schedules");
  } catch (_) { items = []; }
  $("#schedule-empty").classList.toggle("hidden", items.length > 0);
  items.forEach((s) => body.append(scheduleRow(s)));
}

function scheduleRow(s) {
  const tr = el("tr", {});
  tr.append(el("td", {}, el("div", { class: "wl-sym" }, s.target === "watchlist" ? "Watchlist" : s.target)));
  tr.append(el("td", {}, el("code", {}, s.cron_expr)));
  tr.append(el("td", {}, s.depth + (s.monitor_only ? " · monitor" : "")));
  tr.append(el("td", {}, s.last_run_at ? s.last_run_at.replace("T", " ").slice(0, 19) : "Never run"));
  tr.append(el("td", { class: "muted", style: "max-width:220px;white-space:normal" }, s.last_result || "—"));
  tr.append(el("td", { class: "wl-actions" },
    el("label", { class: "check" },
      el("input", {
        type: "checkbox", checked: s.enabled ? "checked" : null,
        onchange: (e) => onToggleSchedule(s.id, e.target.checked),
      }), "On"),
    el("button", { class: "btn btn-ghost btn-sm btn-danger", onclick: () => onDeleteSchedule(s.id) }, "Delete")));
  return tr;
}

async function onCreateSchedule(ev) {
  ev.preventDefault();
  const targetMode = $("#schedule-target-mode").value;
  const target = targetMode === "watchlist" ? "watchlist" : $("#schedule-symbol").value.trim().toUpperCase();
  const cronExpr = ($("#schedule-cron-preset").value || $("#schedule-cron-custom").value).trim();
  const payload = {
    target, cron_expr: cronExpr, depth: $("#schedule-depth").value,
    use_cache: $("#schedule-use-cache").checked, monitor_only: $("#schedule-monitor-only").checked,
  };
  try {
    await fetchJSON("/api/schedules", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    $("#schedule-symbol").value = "";
    await loadSchedules();
  } catch (err) {
    toast(err.message, { type: "error" });
  }
}

async function onToggleSchedule(id, enabled) {
  try {
    await fetchJSON(`/api/schedules/${id}/toggle?enabled=${enabled}`, { method: "POST" });
  } catch (err) {
    toast(err.message, { type: "error" });
  }
  await loadSchedules();
}

async function onDeleteSchedule(id) {
  try {
    await fetchJSON(`/api/schedules/${id}`, { method: "DELETE" });
  } catch (err) { /* 204 has no body — fetchJSON's .json() no-ops safely */ }
  await loadSchedules();
}

/* ── Rules ─────────────────────────────────────────────────────────────── */

async function buildRuleForm() {
  const sel = $("#rule-type");
  sel.innerHTML = "";
  RULE_TYPES.forEach((t) => sel.append(el("option", { value: t.value }, t.label)));

  const modelSel = $("#rule-model");
  if (modelSel) {
    modelSel.innerHTML = "";
    try {
      const [pResp, mResp] = await Promise.all([
        fetchJSON("/api/screener/presets").catch(() => ({ items: [] })),
        fetchJSON("/api/screener/models").catch(() => []),
      ]);
      for (const p of pResp.items || []) {
        modelSel.append(el("option", { value: p.id }, p.name));
      }
      for (const m of mResp || []) {
        modelSel.append(el("option", { value: m.id }, `${m.name} (Saved)`));
      }
    } catch (_) {
      modelSel.append(el("option", { value: "weighted_ranking" }, "Weighted Ranking"));
    }
  }

  sel.onchange = syncThresholdField;
  syncThresholdField();
}

function syncThresholdField() {
  const type = RULE_TYPES.find((t) => t.value === $("#rule-type").value) || RULE_TYPES[0];
  $("#rule-threshold-field").classList.toggle("hidden", !type.needsThreshold);
  $("#rule-threshold-unit").textContent = type.unit || "";
  $("#rule-model-field")?.classList.toggle("hidden", !type.needsModel);
  $("#rule-csuite-field")?.classList.toggle("hidden", !type.needsCsuite);
}

async function loadRules() {
  const body = $("#rule-body");
  body.innerHTML = "";
  let items = [];
  try {
    items = await fetchJSON("/api/rules");
  } catch (_) { items = []; }
  $("#rule-empty").classList.toggle("hidden", items.length > 0);
  items.forEach((r) => body.append(ruleRow(r)));
}

function ruleRow(r) {
  const typeInfo = RULE_TYPES.find((t) => t.value === r.rule_type);
  const params = r.params || {};
  const extra = [];
  if (params.preset_id || params.model_id) extra.push(params.preset_id || params.model_id);
  if (params.c_suite_only) extra.push("C-suite only");
  const condText = ((typeInfo && typeInfo.label) || r.rule_type) + (extra.length ? ` (${extra.join(", ")})` : "");
  const tr = el("tr", {});
  tr.append(el("td", {}, el("div", { class: "wl-sym" }, r.symbol)));
  tr.append(el("td", {}, condText));
  tr.append(el("td", { class: "num" }, r.threshold != null ? String(r.threshold) : "—"));
  tr.append(el("td", {}, r.cooldown_min + "m"));
  tr.append(el("td", {}, r.last_fired_at ? r.last_fired_at.replace("T", " ").slice(0, 19) : "Never fired"));
  tr.append(el("td", { class: "wl-actions" },
    el("label", { class: "check" },
      el("input", {
        type: "checkbox", checked: r.enabled ? "checked" : null,
        onchange: (e) => onToggleRule(r.id, e.target.checked),
      }), "On"),
    el("button", { class: "btn btn-ghost btn-sm btn-danger", onclick: () => onDeleteRule(r.id) }, "Delete")));
  return tr;
}

async function onCreateRule(ev) {
  ev.preventDefault();
  const type = RULE_TYPES.find((t) => t.value === $("#rule-type").value);
  const params = {};
  if (type.needsModel && $("#rule-model")?.value) params.model_id = $("#rule-model").value;
  if (type.needsCsuite && $("#rule-csuite")?.checked) params.c_suite_only = true;
  const payload = {
    symbol: $("#rule-symbol").value.trim().toUpperCase(),
    rule_type: type.value,
    threshold: type.needsThreshold ? Number($("#rule-threshold").value) : null,
    params,
    cooldown_min: Number($("#rule-cooldown").value) || 60,
  };
  try {
    await fetchJSON("/api/rules", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    $("#rule-symbol").value = "";
    $("#rule-threshold").value = "";
    if ($("#rule-csuite")) $("#rule-csuite").checked = false;
    await loadRules();
  } catch (err) {
    toast(err.message, { type: "error" });
  }
}

async function onToggleRule(id, enabled) {
  try {
    await fetchJSON(`/api/rules/${id}/toggle?enabled=${enabled}`, { method: "POST" });
  } catch (err) {
    toast(err.message, { type: "error" });
  }
  await loadRules();
}

async function onDeleteRule(id) {
  try {
    await fetchJSON(`/api/rules/${id}`, { method: "DELETE" });
  } catch (err) { /* 204 has no body */ }
  await loadRules();
}
