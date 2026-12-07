// Interactive multi-factor Quantitative Screener (#/screener):
// preset & saved models, debounced weight sliders, filters, windowed table,
// Score Audit Drawer, Compare Mode, and Watchlist/Analyze quick actions.
import { $, el, fetchJSON, fmtNum, fmtMoney, debounce, navigate, sortByAccessor } from "./util.js";
import {
  confirmModal,
  exportTableCsv,
  promptModal,
  scoreMeter,
  sicToSector,
  toast,
} from "./ui.js";
import { UniverseTreemap } from "./treemap.js";
import { startAnalysis } from "./analyze.js";

let ROW_H = 40;
const OVERSCAN = 12;
const CORE_METRICS = ["market_cap", "close_price", "pe_ratio", "ev_to_ebitda", "fcf_yield", "roic", "revenue_growth_1y", "debt_to_equity"];
let treemap = null;
let viewMode = "table"; // "table" | "map"

let initialized = false;
let presets = [];
let presetsById = {};
let savedModels = [];
let savedById = {};
let metricCatalog = [];
let metricsById = {};
let quantStatus = null;

let state = {
  presetId: "weighted_ranking",
  savedModelId: "",
  name: "Weighted Ranking",
  method: "weighted_percentile",
  missingPolicy: "renormalize",
  sectorNeutral: false,
  excludeSics: [],
  twoStageTopPct: null,
  secondStageMetric: null,
  factors: [],
  filters: [], // custom { field, op, value, label? }
  extraCols: ["pe_ratio", "roic", "revenue_growth_1y"],
  sortBy: "rank",
  sortDir: "asc",
  compareSortBy: "rank_delta",
  compareSortDir: "desc",
  compareMode: false,
  compareA: "preset:weighted_ranking",
  compareB: "preset:magic_formula",
  auditSymbol: null,
};

let lastScoreResp = null;
let allRows = [];
let filteredRows = [];
let compareRows = [];
let filteredCompareRows = [];
let scoreSeq = 0;
let auditSeq = 0;

function metricLabel(id) {
  return metricsById[id]?.label || id;
}

function fmtMetricVal(id, v) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const unit = metricsById[id]?.unit || "";
  if (unit === "usd" || id === "market_cap") return fmtMoney(v);
  if (unit === "pct" || unit === "percent") return fmtNum(v * 100, 1) + "%";
  if (unit === "ratio" || unit === "x") return fmtNum(v, 2) + "x";
  return fmtNum(v, 2);
}

function buildCombinedFilters() {
  const flts = [];
  const idx = $("#screener-index")?.value || "";
  if (idx) flts.push({ field: "indices", op: "eq", value: idx });
  const minMcap = parseFloat($("#screener-min-mcap")?.value);
  if (Number.isFinite(minMcap) && minMcap > 0) {
    flts.push({ field: "market_cap", op: "gte", value: minMcap * 1e9 });
  }
  for (const f of state.filters) {
    flts.push({ field: f.field, op: f.op, value: f.value });
  }
  return flts;
}

function currentModelSpec() {
  const total = state.factors.reduce((s, f) => s + Number(f.weight || 0), 0) || 1;
  const spec = {
    name: state.name || "Custom Model",
    method: state.method,
    missing_policy: state.missingPolicy,
    sector_neutral: state.sectorNeutral,
    exclude_sics: state.excludeSics || [],
    factors: state.factors.map((f) => ({
      metric_id: f.metric_id,
      weight: Math.max(0.0001, Number(f.weight || 0) / total),
      direction: f.direction || "higher",
    })),
    filters: [],
  };
  if (state.twoStageTopPct && state.secondStageMetric) {
    spec.two_stage_top_pct = state.twoStageTopPct;
    spec.second_stage_metric = state.secondStageMetric;
  }
  return spec;
}

function loadSpecIntoState(spec, { presetId = "", savedModelId = "" } = {}) {
  state.presetId = presetId;
  state.savedModelId = savedModelId;
  state.name = spec.name || "Custom Model";
  state.method = spec.method || "weighted_percentile";
  state.missingPolicy = spec.missing_policy || "renormalize";
  state.sectorNeutral = Boolean(spec.sector_neutral);
  state.excludeSics = Array.isArray(spec.exclude_sics) ? spec.exclude_sics.slice() : [];
  state.twoStageTopPct = spec.two_stage_top_pct || null;
  state.secondStageMetric = spec.second_stage_metric || null;
  state.factors = (spec.factors || []).map((f) => ({
    metric_id: f.metric_id,
    weight: Math.round(Number(f.weight) * 1000) / 10, // scaled ~0..100
    direction: f.direction || "higher",
  }));
  state.filters = (spec.filters || []).map((f) => ({ ...f }));
  syncControlsFromState();
  renderWeightsPanel();
  renderFilterChips();
}

function syncControlsFromState() {
  if ($("#screener-preset")) $("#screener-preset").value = state.presetId;
  if ($("#screener-saved")) $("#screener-saved").value = state.savedModelId;
  if ($("#screener-method")) $("#screener-method").value = state.method;
  if ($("#screener-missing")) $("#screener-missing").value = state.missingPolicy;
  if ($("#screener-sector-neutral")) $("#screener-sector-neutral").checked = state.sectorNeutral;
  if ($("#screener-delete")) $("#screener-delete").disabled = !state.savedModelId;
}

/* ── Initialization ─────────────────────────────────────────────────────── */

export async function loadScreener() {
  if (!initialized) {
    initialized = true;
    bindEvents();
    bindPhaseEEvents();
  }
  try {
    const [status, metricsResp, presetsResp, modelsResp] = await Promise.all([
      fetchJSON("/api/quant/status"),
      fetchJSON("/api/screener/metrics"),
      fetchJSON("/api/screener/presets"),
      fetchJSON("/api/screener/models"),
    ]);
    quantStatus = status;
    metricCatalog = metricsResp.items || [];
    metricsById = Object.fromEntries(metricCatalog.map((m) => [m.id, m]));
    presets = presetsResp.items || [];
    presetsById = Object.fromEntries(presets.map((p) => [p.id || slugOf(p.name), p]));
    savedModels = modelsResp || [];
    savedById = Object.fromEntries(savedModels.map((m) => [m.id, m]));

    populateDropdowns();
    renderColPicker();
  } catch (err) {
    $("#screener-meta").textContent = `Error loading screener metadata: ${err.message}`;
    return;
  }

  const snap = quantStatus?.latest_snapshot;
  const hasSnap = Boolean(snap && snap.available !== false && snap.date);
  $("#screener-no-snapshot").classList.toggle("hidden", hasSnap);
  $("#screener-shell").classList.toggle("hidden", !hasSnap);

  if (!hasSnap) {
    $("#screener-meta").textContent = "Snapshot missing — build the quant snapshot first.";
    return;
  }

  if (!state.factors.length && presets.length) {
    const initial = presetsById["weighted_ranking"] || presets[0];
    loadSpecIntoState(initial, { presetId: initial.id || "weighted_ranking" });
  } else {
    syncControlsFromState();
    renderWeightsPanel();
  }

  // Consume cross-view handoffs before scoring
  const pendingModel = sessionStorage.getItem("pending_saved_model");
  if (pendingModel && savedById[pendingModel]) {
    sessionStorage.removeItem("pending_saved_model");
    loadSpecIntoState(savedById[pendingModel], { savedModelId: pendingModel });
  }
  const pendingPeerSic = sessionStorage.getItem("pending_peer_sic");
  if (pendingPeerSic) {
    sessionStorage.removeItem("pending_peer_sic");
    state.filters = [{ field: "sic", op: "eq", value: pendingPeerSic }];
    renderFilterChips();
  }
  const pendingNl = sessionStorage.getItem("pending_nl_query");
  if (pendingNl) {
    sessionStorage.removeItem("pending_nl_query");
    const nlIn = $("#nl-search-input");
    if (nlIn) nlIn.value = pendingNl;
    await executeNlString(pendingNl);
  } else {
    await runActiveQuery();
  }

  const pendingAudit = sessionStorage.getItem("pending_audit_symbol");
  if (pendingAudit) {
    sessionStorage.removeItem("pending_audit_symbol");
    openAuditDrawer(pendingAudit);
  }
}

function slugOf(name) {
  return String(name || "").toLowerCase().replace(/[^a-z0-9]+/g, "_");
}

function populateDropdowns() {
  const presetSel = $("#screener-preset");
  presetSel.innerHTML = "";
  presetSel.append(el("option", { value: "" }, "— Custom —"));
  for (const p of presets) {
    const id = p.id || slugOf(p.name);
    presetSel.append(el("option", { value: id }, p.name));
  }

  const savedSel = $("#screener-saved");
  savedSel.innerHTML = "";
  savedSel.append(el("option", { value: "" }, "— None —"));
  for (const m of savedModels) {
    savedSel.append(el("option", { value: m.id }, m.name));
  }

  // Metric dropdowns for filter + add factor
  const scorable = metricCatalog.filter((m) => m.scorable !== false);
  for (const selId of ["#screener-filter-metric", "#screener-add-factor"]) {
    const sel = $(selId);
    sel.innerHTML = "";
    const byCat = {};
    for (const m of scorable) (byCat[m.category] ||= []).push(m);
    for (const [cat, items] of Object.entries(byCat)) {
      const grp = el("optgroup", { label: cat.replace(/_/g, " ").toUpperCase() });
      for (const m of items) grp.append(el("option", { value: m.id }, m.label));
      sel.append(grp);
    }
  }

  // Compare dropdowns
  for (const selId of ["#screener-compare-a", "#screener-compare-b"]) {
    const sel = $(selId);
    sel.innerHTML = "";
    const pGrp = el("optgroup", { label: "Presets" });
    for (const p of presets) {
      const id = p.id || slugOf(p.name);
      pGrp.append(el("option", { value: `preset:${id}` }, p.name));
    }
    sel.append(pGrp);
    if (savedModels.length) {
      const sGrp = el("optgroup", { label: "Saved Models" });
      for (const m of savedModels) sGrp.append(el("option", { value: `model:${m.id}` }, m.name));
      sel.append(sGrp);
    }
  }
  $("#screener-compare-a").value = state.compareA;
  $("#screener-compare-b").value = state.compareB;
}

function bindEvents() {
  const debouncedScore = debounce(() => runActiveQuery(), 150);

  $("#screener-preset").onchange = (e) => {
    const pid = e.target.value;
    if (!pid || !presetsById[pid]) return;
    loadSpecIntoState(presetsById[pid], { presetId: pid });
    runActiveQuery();
  };

  $("#screener-saved").onchange = (e) => {
    const mid = e.target.value;
    if (!mid || !savedById[mid]) {
      state.savedModelId = "";
      $("#screener-delete").disabled = true;
      return;
    }
    loadSpecIntoState(savedById[mid], { savedModelId: mid });
    runActiveQuery();
  };

  $("#screener-method").onchange = (e) => {
    state.method = e.target.value;
    state.presetId = "";
    state.twoStageTopPct = null;
    state.secondStageMetric = null;
    syncControlsFromState();
    runActiveQuery();
  };

  $("#screener-missing").onchange = (e) => {
    state.missingPolicy = e.target.value;
    runActiveQuery();
  };

  $("#screener-sector-neutral").onchange = (e) => {
    state.sectorNeutral = e.target.checked;
    runActiveQuery();
  };

  $("#screener-reset").onclick = () => {
    $("#screener-index").value = "";
    $("#screener-min-mcap").value = "";
    $("#screener-search").value = "";
    const def = presetsById["weighted_ranking"] || presets[0];
    if (def) loadSpecIntoState(def, { presetId: def.id || "weighted_ranking" });
    runActiveQuery();
  };

  $("#screener-save").onclick = onSaveModel;
  $("#screener-delete").onclick = onDeleteModel;

  $("#screener-index").onchange = () => runActiveQuery();
  $("#screener-min-mcap").oninput = debouncedScore;
  $("#screener-search").oninput = debounce(() => {
    applyTextFilter();
    renderWindow();
    if (viewMode === "map") renderMap();
  }, 100);

  $("#screener-filter-add").onclick = () => {
    const field = $("#screener-filter-metric").value;
    const op = $("#screener-filter-op").value;
    const val = parseFloat($("#screener-filter-val").value);
    if (!field || !Number.isFinite(val)) return;
    state.filters.push({ field, op, value: val });
    $("#screener-filter-val").value = "";
    renderFilterChips();
    runActiveQuery();
  };

  $("#screener-weights-toggle").onclick = () => {
    $("#screener-weights-panel").classList.toggle("hidden");
  };

  $("#screener-add-factor-btn").onclick = () => {
    const mid = $("#screener-add-factor").value;
    if (!mid || state.factors.some((f) => f.metric_id === mid)) return;
    const m = metricsById[mid];
    state.factors.push({
      metric_id: mid,
      weight: 10,
      direction: m?.direction === "lower" ? "lower" : "higher",
    });
    state.presetId = "";
    state.twoStageTopPct = null;
    state.secondStageMetric = null;
    syncControlsFromState();
    renderWeightsPanel();
    runActiveQuery();
  };

  $("#screener-compare-toggle").onclick = () => {
    state.compareMode = !state.compareMode;
    $("#screener-compare-toggle").classList.toggle("btn-primary", state.compareMode);
    $("#screener-compare-bar").classList.toggle("hidden", !state.compareMode);
    if (state.compareMode) closeAuditDrawer();
    runActiveQuery();
  };

  $("#screener-compare-a").onchange = (e) => {
    state.compareA = e.target.value;
    runActiveQuery();
  };
  $("#screener-compare-b").onchange = (e) => {
    state.compareB = e.target.value;
    runActiveQuery();
  };

  $("#audit-drawer-close").onclick = closeAuditDrawer;
  $("#screener-table-wrap").addEventListener("scroll", () => renderWindow(), { passive: true });

  // View toggle: Table vs Universe Map
  const setViewMode = (mode) => {
    viewMode = mode;
    $("#screener-view-table")?.classList.toggle("is-active", mode === "table");
    $("#screener-view-map")?.classList.toggle("is-active", mode === "map");
    $("#screener-table-card")?.classList.toggle("hidden", mode !== "table");
    $("#screener-map-panel")?.classList.toggle("hidden", mode !== "map");
    if (mode === "map") renderMap();
  };
  $("#screener-view-table")?.addEventListener("click", () => setViewMode("table"));
  $("#screener-view-map")?.addEventListener("click", () => setViewMode("map"));
  $("#map-group-by")?.addEventListener("change", () => renderMap());
  $("#map-size-by")?.addEventListener("change", () => renderMap());
  $("#map-color-by")?.addEventListener("change", () => renderMap());
  window.addEventListener("themechange", () => {
    if (viewMode === "map") renderMap();
  });

  // Row density toggle (Comfortable 40px / Compact 30px)
  const applyDensity = (compact) => {
    ROW_H = compact ? 30 : 40;
    $("#screener-table-card")?.classList.toggle("is-compact", compact);
    const btn = $("#screener-density");
    if (btn) btn.textContent = compact ? "Comfortable Rows" : "Compact Rows";
    renderWindow();
  };
  applyDensity(localStorage.getItem("screener_density") === "compact");
  $("#screener-density")?.addEventListener("click", () => {
    const next = ROW_H === 40;
    localStorage.setItem("screener_density", next ? "compact" : "comfortable");
    applyDensity(next);
  });

  // CSV Export
  $("#screener-export-csv")?.addEventListener("click", () => {
    const extra = activeDisplayCols();
    const headers = ["Rank", "Ticker", "Company", "Score", "F-Score", "Altman Z", "Beneish M", ...extra];
    const csvRows = filteredRows.map((r) => [
      r.rank, r.ticker, r.name, r.composite_score, r.piotroski_f, r.altman_z, r.beneish_m,
      ...extra.map((id) => r.metrics?.[id] ?? ""),
    ]);
    exportTableCsv(`screener_${slugOf(state.name)}.csv`, headers, csvRows);
  });

  // Backtest Handoff
  $("#screener-backtest-btn")?.addEventListener("click", () => {
    const handoff = {
      name: state.name,
      preset_id: state.presetId || null,
      model_id: state.savedModelId || null,
      model: currentModelSpec(),
      filters: buildCombinedFilters(),
    };
    sessionStorage.setItem("pending_backtest_handoff", JSON.stringify(handoff));
    navigate("#/backtest");
  });
}

function renderMap() {
  const canvas = $("#screener-map-canvas");
  if (!canvas) return;
  if (!treemap) {
    treemap = new UniverseTreemap(canvas, $("#map-tooltip"), $("#map-breadcrumb"), {
      onSelectSymbol: (sym) => openAuditDrawer(sym),
    });
  }
  treemap.setData(filteredRows, {
    groupBy: $("#map-group-by")?.value || "sector",
    sizeBy: $("#map-size-by")?.value || "market_cap",
    colorBy: $("#map-color-by")?.value || "composite_score",
    searchQuery: $("#screener-search")?.value || "",
  });
}

/* ── Weight sliders & column picker ─────────────────────────────────────── */

const debouncedSliderRun = debounce(() => runActiveQuery(), 150);

function renderWeightsPanel() {
  const host = $("#screener-weights-list");
  host.innerHTML = "";
  const total = state.factors.reduce((s, f) => s + Number(f.weight || 0), 0) || 1;

  state.factors.forEach((f, idx) => {
    const pct = ((Number(f.weight || 0) / total) * 100).toFixed(1) + "%";
    const row = el("div", { class: "sw-item" },
      el("div", { class: "sw-top" },
        el("span", { class: "sw-name" }, metricLabel(f.metric_id)),
        el("span", { class: "sw-pct num" }, pct),
      ),
      el("div", { class: "sw-controls" },
        (() => {
          const inp = el("input", {
            type: "range", min: "1", max: "100", step: "1",
            value: String(Math.max(1, Math.round(Number(f.weight || 10)))),
          });
          inp.oninput = (ev) => {
            state.factors[idx].weight = Number(ev.target.value);
            state.presetId = "";
            $("#screener-preset").value = "";
            // Update percentages in place without destroying slider focus
            const curTot = state.factors.reduce((s, x) => s + Number(x.weight || 0), 0) || 1;
            host.querySelectorAll(".sw-pct").forEach((lbl, i) => {
              lbl.textContent = ((Number(state.factors[i].weight || 0) / curTot) * 100).toFixed(1) + "%";
            });
            debouncedSliderRun();
          };
          return inp;
        })(),
        el("button", {
          type: "button",
          class: "btn btn-secondary btn-xs",
          title: "Toggle whether higher or lower values score better",
          onclick: () => {
            state.factors[idx].direction = f.direction === "higher" ? "lower" : "higher";
            state.presetId = "";
            syncControlsFromState();
            renderWeightsPanel();
            runActiveQuery();
          },
        }, f.direction === "higher" ? "↑ High" : "↓ Low"),
        el("button", {
          type: "button",
          class: "btn btn-ghost btn-xs btn-danger",
          disabled: state.factors.length <= 1 ? "disabled" : null,
          onclick: () => {
            if (state.factors.length <= 1) return;
            state.factors.splice(idx, 1);
            state.presetId = "";
            syncControlsFromState();
            renderWeightsPanel();
            runActiveQuery();
          },
        }, "✕"),
      ),
    );
    host.append(row);
  });
}

function renderColPicker() {
  const host = $("#screener-col-picker");
  host.innerHTML = "";
  for (const id of CORE_METRICS) {
    const lbl = el("label", { class: "screener-col-chip" },
      (() => {
        const cb = el("input", { type: "checkbox" });
        cb.checked = state.extraCols.includes(id);
        cb.onchange = () => {
          if (cb.checked && !state.extraCols.includes(id)) state.extraCols.push(id);
          else state.extraCols = state.extraCols.filter((c) => c !== id);
          renderTableHeader();
          renderWindow();
        };
        return cb;
      })(),
      el("span", {}, metricLabel(id)),
    );
    host.append(lbl);
  }
}

function renderFilterChips() {
  const host = $("#screener-filter-chips");
  host.innerHTML = "";
  const opMap = { gte: "≥", lte: "≤", gt: ">", lt: "<", eq: "=" };
  state.filters.forEach((f, idx) => {
    host.append(el("span", { class: "symbol-chip" },
      `${metricLabel(f.field)} ${opMap[f.op] || f.op} ${f.value}`,
      el("button", {
        type: "button",
        onclick: () => {
          state.filters.splice(idx, 1);
          renderFilterChips();
          runActiveQuery();
        },
      }, "×"),
    ));
  });
}

/* ── Scoring & Comparison Requests ──────────────────────────────────────── */

async function runActiveQuery() {
  if (state.compareMode) {
    await runCompare();
  } else {
    await runScore();
  }
}

async function runScore() {
  const seq = ++scoreSeq;
  const spec = currentModelSpec();
  const payload = {
    model: spec,
    filters: buildCombinedFilters(),
    missing_policy: state.missingPolicy,
    sector_neutral: state.sectorNeutral,
    columns: Array.from(new Set([...state.extraCols, ...spec.factors.map((f) => f.metric_id)])),
    sort_by: state.sortBy,
    sort_dir: state.sortDir,
    limit: 5000,
    offset: 0,
  };

  try {
    const resp = await fetchJSON("/api/screener/score", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (seq !== scoreSeq) return;
    lastScoreResp = resp;
    allRows = resp.items || [];
    applyTextFilter();

    $("#screener-meta").textContent =
      `Snapshot ${resp.snapshot_date || "latest"} · ${resp.scored_count} / ${resp.total_universe} equities scored in ${fmtNum(resp.elapsed_ms, 1)} ms`;

    renderTableHeader();
    renderWindow();
    if (viewMode === "map") renderMap();

    if (state.auditSymbol && !$("#screener-audit-drawer").classList.contains("hidden")) {
      openAuditDrawer(state.auditSymbol);
    }
  } catch (err) {
    if (seq !== scoreSeq) return;
    $("#screener-meta").textContent = `Scoring error: ${err.message}`;
  }
}

function modelRefFromChoice(choice) {
  if (!choice) return { preset_id: "weighted_ranking" };
  const [kind, id] = choice.split(":", 2);
  return kind === "model" ? { model_id: id } : { preset_id: id };
}

async function runCompare() {
  const seq = ++scoreSeq;
  try {
    const resp = await fetchJSON("/api/screener/compare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model_a: modelRefFromChoice(state.compareA),
        model_b: modelRefFromChoice(state.compareB),
        filters: buildCombinedFilters(),
        limit: 5000,
      }),
    });
    if (seq !== scoreSeq) return;
    compareRows = resp.items || [];
    applyTextFilter();

    const stats = computeCompareStats(compareRows);
    $("#screener-compare-stats").textContent =
      `${resp.total_compared} compared · Spearman ρ = ${stats.rho} · Top-20 overlap = ${stats.top20}/20`;
    $("#screener-meta").textContent =
      `Comparing ${resp.model_a} vs. ${resp.model_b} (Snapshot ${resp.snapshot_date || "latest"})`;

    renderCompareHeader();
    renderWindow();
  } catch (err) {
    if (seq !== scoreSeq) return;
    $("#screener-compare-stats").textContent = `Compare error: ${err.message}`;
  }
}

function computeCompareStats(rows) {
  const n = rows.length;
  if (n < 2) return { rho: "—", top20: 0 };
  let sumD2 = 0;
  const topA = new Set();
  const topB = new Set();
  for (const r of rows) {
    const d = (r.rank_a || 0) - (r.rank_b || 0);
    sumD2 += d * d;
    if (r.rank_a <= 20) topA.add(r.ticker);
    if (r.rank_b <= 20) topB.add(r.ticker);
  }
  const rho = 1 - (6 * sumD2) / (n * (n * n - 1));
  let overlap = 0;
  for (const t of topA) if (topB.has(t)) overlap++;
  return { rho: rho.toFixed(3), top20: overlap };
}

function scoreAccessor(key) {
  switch (key) {
    case "rank": return (r) => r.rank;
    case "ticker": return (r) => r.ticker;
    case "name": return (r) => r.name;
    case "composite_score": return (r) => r.composite_score;
    case "piotroski_f": return (r) => r.piotroski_f;
    case "altman_z": return (r) => r.altman_z;
    case "beneish_m": return (r) => r.beneish_m;
    default: return (r) => r.metrics?.[key];
  }
}

function compareAccessor(key) {
  switch (key) {
    case "ticker": return (r) => r.ticker;
    case "name": return (r) => r.name;
    case "rank_a": return (r) => r.rank_a;
    case "score_a": return (r) => r.score_a;
    case "rank_b": return (r) => r.rank_b;
    case "score_b": return (r) => r.score_b;
    case "rank_delta": return (r) => r.rank_delta;
    case "score_delta": return (r) => r.score_delta;
    default: return null;
  }
}

function applyTextFilter() {
  const q = ($("#screener-search")?.value || "").trim().toLowerCase();
  if (state.compareMode) {
    const base = q
      ? compareRows.filter((r) => r.ticker.toLowerCase().includes(q) || (r.name || "").toLowerCase().includes(q))
      : compareRows;
    const acc = compareAccessor(state.compareSortBy);
    filteredCompareRows = acc
      ? sortByAccessor(base, acc, state.compareSortDir === "asc" ? 1 : -1)
      : base;
  } else {
    const base = q
      ? allRows.filter((r) => r.ticker.toLowerCase().includes(q) || (r.name || "").toLowerCase().includes(q))
      : allRows;
    const acc = scoreAccessor(state.sortBy);
    filteredRows = acc
      ? sortByAccessor(base, acc, state.sortDir === "asc" ? 1 : -1)
      : base;
  }
  $("#screener-table-wrap").scrollTop = 0;
}

/* ── Windowed Table Rendering ───────────────────────────────────────────── */

function activeDisplayCols() {
  return state.extraCols.slice(0, 4);
}

function renderTableHeader() {
  const thead = $("#screener-table-head");
  thead.innerHTML = "";
  const extra = activeDisplayCols();
  const cols = [
    { key: "rank", label: "#" },
    { key: "ticker", label: "Symbol" },
    { key: "name", label: "Company" },
    { key: "composite_score", label: "Score" },
    { key: "piotroski_f", label: "F-Score" },
    { key: "altman_z", label: "Altman Z" },
    { key: "beneish_m", label: "Beneish M" },
    ...extra.map((id) => ({ key: id, label: metricLabel(id) })),
    { key: null, label: "Actions" },
  ];
  const tr = el("tr", {});
  for (const c of cols) {
    const th = el("th", {}, c.label);
    if (c.key) {
      th.classList.add("sortable");
      if (state.sortBy === c.key) th.classList.add(state.sortDir === "asc" ? "sort-asc" : "sort-desc");
      th.onclick = () => {
        if (state.sortBy === c.key) {
          state.sortDir = state.sortDir === "asc" ? "desc" : "asc";
        } else {
          state.sortBy = c.key;
          state.sortDir = c.key === "rank" || c.key === "ticker" || c.key === "name" ? "asc" : "desc";
        }
        applyTextFilter();
        renderTableHeader();
        renderWindow();
      };
    }
    tr.append(th);
  }
  thead.append(tr);
}

function renderCompareHeader() {
  const thead = $("#screener-table-head");
  thead.innerHTML = "";
  const cols = [
    { key: "ticker", label: "Symbol" },
    { key: "name", label: "Company" },
    { key: "rank_a", label: "Rank A" },
    { key: "score_a", label: "Score A" },
    { key: "rank_b", label: "Rank B" },
    { key: "score_b", label: "Score B" },
    { key: "rank_delta", label: "Δ Rank" },
    { key: "score_delta", label: "Δ Score" },
    { key: null, label: "Actions" },
  ];
  const tr = el("tr", {});
  for (const c of cols) {
    const th = el("th", {}, c.label);
    if (c.key) {
      th.classList.add("sortable");
      if (state.compareSortBy === c.key) {
        th.classList.add(state.compareSortDir === "asc" ? "sort-asc" : "sort-desc");
      }
      th.onclick = () => {
        if (state.compareSortBy === c.key) {
          state.compareSortDir = state.compareSortDir === "asc" ? "desc" : "asc";
        } else {
          state.compareSortBy = c.key;
          state.compareSortDir = c.key === "ticker" || c.key === "name" || c.key === "rank_a" || c.key === "rank_b" ? "asc" : "desc";
        }
        applyTextFilter();
        renderCompareHeader();
        renderWindow();
      };
    }
    tr.append(th);
  }
  thead.append(tr);
}

function renderWindow() {
  const rows = state.compareMode ? filteredCompareRows : filteredRows;
  $("#screener-empty").classList.toggle("hidden", rows.length > 0);
  const wrap = $("#screener-table-wrap");
  const tbody = $("#screener-table-body");
  tbody.innerHTML = "";
  if (!rows.length) return;

  const viewportH = wrap.clientHeight || 520;
  const scrollTop = wrap.scrollTop || 0;
  const start = Math.max(0, Math.floor(scrollTop / ROW_H) - OVERSCAN);
  const visibleCount = Math.ceil(viewportH / ROW_H) + OVERSCAN * 2;
  const end = Math.min(rows.length, start + visibleCount);

  const colSpan = state.compareMode ? 9 : 8 + activeDisplayCols().length;
  if (start > 0) {
    tbody.append(el("tr", { class: "screener-spacer" },
      el("td", { colspan: String(colSpan), style: `height:${start * ROW_H}px;padding:0;border:0` })));
  }

  for (let i = start; i < end; i++) {
    tbody.append(state.compareMode ? buildCompareRow(rows[i]) : buildScoreRow(rows[i]));
  }

  const tail = rows.length - end;
  if (tail > 0) {
    tbody.append(el("tr", { class: "screener-spacer" },
      el("td", { colspan: String(colSpan), style: `height:${tail * ROW_H}px;padding:0;border:0` })));
  }
}

function fScoreClass(v) {
  if (v == null) return "";
  return v >= 7 ? "pos" : v <= 3 ? "neg" : "";
}
function altmanClass(v) {
  if (v == null) return "";
  return v >= 2.99 ? "pos" : v < 1.81 ? "neg" : "";
}
function beneishClass(v) {
  if (v == null) return "";
  return v > -1.78 ? "neg" : "pos";
}

function buildScoreRow(r) {
  const extra = activeDisplayCols();
  const isSelected = state.auditSymbol === r.ticker && !$("#screener-audit-drawer").classList.contains("hidden");
  return el("tr", { class: isSelected ? "is-selected" : "" },
    el("td", { class: "num sticky-col-1" }, r.rank),
    el("td", { class: "sticky-col-2" }, el("a", {
      href: `#/report/${r.ticker}`,
      class: "wl-sym",
      onclick: (ev) => { ev.preventDefault(); navigate(`#/report/${r.ticker}`); },
    }, r.ticker)),
    el("td", { class: "screener-name", title: r.name }, r.name),
    el("td", { class: "num" }, el("button", {
      type: "button",
      class: "score-meter-btn",
      title: "Click for full factor breakdown & audit",
      onclick: () => openAuditDrawer(r.ticker),
    }, scoreMeter(r.composite_score))),
    el("td", { class: "num" }, r.piotroski_f != null
      ? el("span", { class: `fdot ${r.piotroski_f >= 7 ? "is-pos" : r.piotroski_f <= 3 ? "is-neg" : "is-warn"}` }, `${r.piotroski_f}/9`)
      : "—"),
    el("td", { class: "num" }, r.altman_z != null
      ? el("span", { class: `fdot ${r.altman_z >= 2.99 ? "is-pos" : r.altman_z < 1.81 ? "is-neg" : "is-warn"}` }, fmtNum(r.altman_z, 2))
      : "—"),
    el("td", { class: "num" }, r.beneish_m != null
      ? el("span", { class: `fdot ${r.beneish_m > -1.78 ? "is-neg" : "is-pos"}` }, fmtNum(r.beneish_m, 2))
      : "—"),
    ...extra.map((id) => el("td", { class: "num" }, fmtMetricVal(id, r.metrics?.[id]))),
    el("td", { class: "wl-actions" },
      r.sic ? el("button", {
        type: "button",
        class: "btn btn-ghost btn-xs",
        title: `Filter to ${sicToSector(r.sic)} peers (SIC ${r.sic})`,
        onclick: () => {
          state.filters = [{ field: "sic", op: "eq", value: r.sic }];
          renderFilterChips();
          runActiveQuery();
          toast(`Filtered to ${r.ticker} peers (${sicToSector(r.sic)})`);
        },
      }, "Peers") : null,
      el("button", {
        type: "button",
        class: "btn btn-ghost btn-xs",
        onclick: (ev) => quickWatch(r.ticker, ev.currentTarget),
      }, "+ Watch"),
      el("button", {
        type: "button",
        class: "btn btn-secondary btn-xs",
        onclick: () => quickAnalyze(r.ticker),
      }, "Analyze"),
    ),
  );
}

function buildCompareRow(r) {
  const rd = r.rank_delta || 0;
  const sd = r.score_delta || 0;
  return el("tr", {},
    el("td", {}, el("a", {
      href: `#/report/${r.ticker}`,
      class: "wl-sym",
      onclick: (ev) => { ev.preventDefault(); navigate(`#/report/${r.ticker}`); },
    }, r.ticker)),
    el("td", { class: "screener-name", title: r.name }, r.name),
    el("td", { class: "num" }, r.rank_a),
    el("td", { class: "num" }, fmtNum(r.score_a, 1)),
    el("td", { class: "num" }, r.rank_b),
    el("td", { class: "num" }, fmtNum(r.score_b, 1)),
    el("td", { class: `num ${rd > 0 ? "pos" : rd < 0 ? "neg" : ""}` }, (rd > 0 ? "+" : "") + rd),
    el("td", { class: `num ${sd > 0 ? "pos" : sd < 0 ? "neg" : ""}` }, (sd > 0 ? "+" : "") + fmtNum(sd, 1)),
    el("td", { class: "wl-actions" },
      el("button", {
        type: "button",
        class: "btn btn-ghost btn-xs",
        onclick: (ev) => quickWatch(r.ticker, ev.currentTarget),
      }, "+ Watch"),
      el("button", {
        type: "button",
        class: "btn btn-secondary btn-xs",
        onclick: () => quickAnalyze(r.ticker),
      }, "Analyze"),
    ),
  );
}

/* ── Score Audit Drawer ─────────────────────────────────────────────────── */

async function openAuditDrawer(symbol) {
  const seq = ++auditSeq;
  state.auditSymbol = symbol;
  const drawer = $("#screener-audit-drawer");
  const body = $("#audit-drawer-body");
  drawer.classList.remove("hidden");
  $("#audit-drawer-title").textContent = `${symbol} — Score Audit`;
  $("#audit-drawer-sub").textContent = "Loading factor breakdown…";
  body.innerHTML = "";
  renderWindow();

  try {
    const res = await fetchJSON(`/api/screener/score/${encodeURIComponent(symbol)}/audit`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: currentModelSpec(),
        filters: buildCombinedFilters(),
        missing_policy: state.missingPolicy,
        sector_neutral: state.sectorNeutral,
      }),
    });
    if (seq !== auditSeq) return;

    const pct = res.scored_count > 0
      ? Math.max(1, Math.round((1 - (res.rank - 1) / res.scored_count) * 100))
      : null;
    $("#audit-drawer-sub").textContent =
      `${res.model_name} · Rank #${res.rank} of ${res.scored_count}` +
      (pct != null ? ` (${pct}th pct)` : "") +
      (res.snapshot_date ? ` · ${res.snapshot_date}` : "");

    const sumPts = (res.breakdown || []).reduce((s, b) => s + Number(b.weighted_points || 0), 0);
    const f = res.forensics || {};

    body.append(
      el("div", { class: "audit-summary-row" },
        el("div", { class: "audit-stat" },
          el("div", { class: "k" }, "Composite"),
          el("div", { class: "v num" }, fmtNum(res.composite_score, 2)),
        ),
        el("div", { class: "audit-stat" },
          el("div", { class: "k" }, "Factor Sum"),
          el("div", { class: "v num" }, fmtNum(sumPts, 2)),
        ),
        el("div", { class: "audit-stat" },
          el("div", { class: "k" }, "Piotroski F"),
          el("div", { class: `v num ${fScoreClass(f.piotroski_f)}` }, f.piotroski_f != null ? `${f.piotroski_f}/9` : "—"),
        ),
        el("div", { class: "audit-stat" },
          el("div", { class: "k" }, "Altman Z"),
          el("div", { class: `v num ${altmanClass(f.altman_z)}` }, fmtNum(f.altman_z, 2)),
        ),
        el("div", { class: "audit-stat" },
          el("div", { class: "k" }, "Beneish M"),
          el("div", { class: `v num ${beneishClass(f.beneish_m)}` }, fmtNum(f.beneish_m, 2)),
        ),
      ),
    );

    const tbody = el("tbody", {});
    for (const b of res.breakdown || []) {
      tbody.append(el("tr", { title: b.formula || "" },
        el("td", {},
          el("div", { class: "audit-metric-lbl" }, b.label),
          el("div", { class: "muted", style: "font-size:11px" },
            `${b.direction === "higher" ? "↑" : "↓"} · Univ med ${fmtMetricVal(b.metric_id, b.universe_median)}`),
        ),
        el("td", { class: "num" }, fmtMetricVal(b.metric_id, b.raw_value)),
        el("td", { class: "num" }, b.normalized_score != null ? fmtNum(b.normalized_score, 1) : "Missing"),
        el("td", { class: "num" }, (b.effective_weight * 100).toFixed(1) + "%"),
        el("td", { class: "num" }, fmtNum(b.weighted_points, 2)),
      ));
    }

    body.append(
      el("div", { style: "overflow-x:auto;margin-top:12px" },
        el("table", { class: "peers audit-table" },
          el("thead", {}, el("tr", {},
            ["Factor", "Raw", "Score", "Eff. Wt", "Pts"].map((h) => el("th", {}, h)))),
          tbody,
        ),
      ),
    );
  } catch (err) {
    if (seq !== auditSeq) return;
    body.append(el("p", { class: "neg" }, `Audit unavailable: ${err.message}`));
  }
}

function closeAuditDrawer() {
  state.auditSymbol = null;
  $("#screener-audit-drawer").classList.add("hidden");
  renderWindow();
}

/* ── Saved Model CRUD & Row Quick Actions ───────────────────────────────── */

async function onSaveModel() {
  const defaultName = state.savedModelId && savedById[state.savedModelId]
    ? savedById[state.savedModelId].name
    : `${state.name} Custom`;
  const name = await promptModal({
    title: "Save Scoring Model",
    label: "Model Name",
    defaultValue: defaultName,
    confirmLabel: "Save Model",
  });
  if (!name || !name.trim()) return;

  const spec = currentModelSpec();
  const payload = {
    name: name.trim(),
    description: "",
    method: spec.method,
    sector_neutral: spec.sector_neutral,
    missing_policy: spec.missing_policy,
    factors: spec.factors,
    filters: buildCombinedFilters(),
  };

  try {
    let saved;
    if (state.savedModelId && savedById[state.savedModelId]?.name === payload.name) {
      saved = await fetchJSON(`/api/screener/models/${state.savedModelId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } else {
      saved = await fetchJSON("/api/screener/models", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    }
    savedModels = await fetchJSON("/api/screener/models");
    savedById = Object.fromEntries(savedModels.map((m) => [m.id, m]));
    populateDropdowns();
    loadSpecIntoState(saved, { savedModelId: saved.id });
    toast(`Saved model "${saved.name}"`, { type: "success" });
  } catch (err) {
    toast(err.message, { type: "error" });
  }
}

async function onDeleteModel() {
  if (!state.savedModelId) return;
  const target = savedById[state.savedModelId];
  const ok = await confirmModal({
    title: "Delete Saved Model",
    message: `Delete saved model "${target?.name || state.savedModelId}"?`,
    confirmLabel: "Delete",
    danger: true,
  });
  if (!ok) return;
  try {
    await fetchJSON(`/api/screener/models/${state.savedModelId}`, { method: "DELETE" });
    savedModels = await fetchJSON("/api/screener/models");
    savedById = Object.fromEntries(savedModels.map((m) => [m.id, m]));
    populateDropdowns();
    const def = presetsById["weighted_ranking"] || presets[0];
    if (def) loadSpecIntoState(def, { presetId: def.id || "weighted_ranking" });
    runActiveQuery();
    toast("Model deleted", { type: "info" });
  } catch (err) {
    toast(err.message, { type: "error" });
  }
}

async function quickWatch(symbol, btn) {
  try {
    await fetchJSON("/api/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, notes: "Added from Quantitative Screener" }),
    });
    if (btn) {
      btn.textContent = "✓ Watched";
      btn.disabled = true;
    }
    toast(`Added ${symbol} to watchlist`, { type: "success" });
  } catch (err) {
    toast(err.message, { type: "error" });
  }
}

function quickAnalyze(symbol) {
  navigate("#/new");
  setTimeout(() => {
    startAnalysis({ symbol, depth: "standard", asset_type: "stock", use_cache: true });
  }, 60);
}

/* ── Phase E: NL Search & Formula Sandbox ───────────────────────────────── */

function insertAtCursor(input, snippet) {
  if (!input) return;
  const start = input.selectionStart ?? input.value.length;
  const end = input.selectionEnd ?? input.value.length;
  input.value = input.value.slice(0, start) + snippet + input.value.slice(end);
  const pos = start + snippet.length;
  input.focus();
  input.setSelectionRange(pos, pos);
}

function renderFormulaQuickChips() {
  const host = $("#formula-quick-chips");
  if (!host || host.childElementCount) return;
  const tokens = [
    "roic", "fcf_yield", "pe_ratio", "ev_to_ebitda",
    "operating_margin", "revenue_growth_1y", "debt_to_equity", "return_6m",
    "clip(, 0, 1)", "log()", "sqrt()", "abs()", "min(, )", "max(, )",
  ];
  host.append(el("span", { class: "muted", style: "font-size:11.5px;margin-right:4px" }, "Insert:"));
  for (const tk of tokens) {
    host.append(
      el("button", {
        type: "button",
        class: "pill-btn",
        onclick: () => insertAtCursor($("#formula-expr"), tk),
      }, tk)
    );
  }
}

function bindPhaseEEvents() {
  const nlForm = $("#nl-search-form");
  if (nlForm) nlForm.addEventListener("submit", onNlSearchSubmit);

  const fToggle = $("#screener-formulas-toggle");
  if (fToggle) {
    fToggle.addEventListener("click", () => {
      const panel = $("#formula-panel");
      if (!panel) return;
      const opening = panel.classList.toggle("hidden") === false;
      if (opening) {
        renderFormulaQuickChips();
        refreshFormulaList();
      }
    });
  }
  const fVal = $("#formula-validate");
  if (fVal) fVal.addEventListener("click", onValidateFormula);
  const fSave = $("#formula-save");
  if (fSave) fSave.addEventListener("click", onSaveFormula);
}

async function onNlSearchSubmit(e) {
  e.preventDefault();
  const q = ($("#nl-search-input")?.value || "").trim();
  if (q) await executeNlString(q);
}

async function executeNlString(q) {
  const meta = $("#nl-search-meta");
  const chipsHost = $("#nl-search-chips");
  if (!meta || !chipsHost) return;
  meta.textContent = "Parsing query…";
  chipsHost.innerHTML = "";
  try {
    const resp = await fetchJSON("/api/screener/nl-search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q }),
    });
    const badge = resp.path === "fast_path" ? "Fast Path (0 LLM calls)" : "AI FilterAST";
    meta.textContent = `${badge} · ${resp.count} matches (${resp.latency_ms} ms)` +
      (resp.ast?.explanation ? ` — ${resp.ast.explanation}` : "");

    if (resp.ast?.preset_id && presetsById[resp.ast.preset_id]) {
      loadSpecIntoState(presetsById[resp.ast.preset_id], { presetId: resp.ast.preset_id });
    }
    const newFilters = [];
    if (resp.ast?.tickers?.length) {
      newFilters.push({ field: "ticker", op: "in", value: resp.ast.tickers });
    }
    if (resp.ast?.sectors?.length) {
      newFilters.push({ field: "sector", op: "in", value: resp.ast.sectors });
    }
    const opMap = { ">": "gt", ">=": "gte", "<": "lt", "<=": "lte", between: "between", in: "in", eq: "eq" };
    for (const c of resp.ast?.conditions || []) {
      newFilters.push({ field: c.metric_id, op: opMap[c.op] || c.op, value: c.value });
    }
    state.filters = newFilters;
    renderFilterChips();

    const chips = resp.chips || [];
    chips.forEach((ch) => {
      chipsHost.append(
        el("span", { class: "symbol-chip" },
          ch.label,
          el("button", {
            type: "button",
            title: "Remove filter",
            onclick: (ev) => {
              ev.currentTarget.closest(".symbol-chip")?.remove();
              state.filters = state.filters.filter((f) => f.field !== ch.field);
              renderFilterChips();
              runActiveQuery();
            },
          }, "×"),
        )
      );
    });

    await runActiveQuery();
  } catch (err) {
    meta.textContent = `Search failed: ${err.message}`;
  }
}

async function refreshFormulaList() {
  const host = $("#formula-list");
  if (!host) return;
  try {
    const resp = await fetchJSON("/api/formulas");
    const items = resp.items || [];
    host.innerHTML = "";
    if (!items.length) {
      host.append(el("p", { class: "muted", style: "font-size:12px" }, "No saved custom formulas yet."));
      return;
    }
    const tbl = el("table", { class: "peers" },
      el("thead", {}, el("tr", {},
        el("th", {}, "Metric ID"), el("th", {}, "Name"), el("th", {}, "Expression"), el("th", {}, "Dir"), el("th", {}, ""),
      )),
      el("tbody", {}, ...items.map((f) => el("tr", {},
        el("td", {}, el("code", {}, f.metric_id)),
        el("td", {}, f.name),
        el("td", {}, el("code", {}, f.expression)),
        el("td", {}, f.direction),
        el("td", { style: "text-align:right" },
          el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm btn-danger",
            onclick: async () => {
              await fetchJSON(`/api/formulas/${encodeURIComponent(f.id)}`, { method: "DELETE" });
              await reloadMetricCatalog();
              await refreshFormulaList();
            },
          }, "Delete"),
        ),
      ))),
    );
    host.append(tbl);
  } catch (err) {
    host.textContent = `Unable to load formulas: ${err.message}`;
  }
}

async function reloadMetricCatalog() {
  const metricsResp = await fetchJSON("/api/screener/metrics");
  metricCatalog = metricsResp.items || [];
  metricsById = Object.fromEntries(metricCatalog.map((m) => [m.id, m]));
  populateDropdowns();
  renderColPicker();
}

async function onValidateFormula() {
  const expr = ($("#formula-expr")?.value || "").trim();
  const prev = $("#formula-preview");
  if (!expr) return;
  prev.textContent = "Validating…";
  try {
    const res = await fetchJSON("/api/formulas/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ expression: expr }),
    });
    const p = res.preview;
    prev.textContent = p
      ? `Valid (${res.node_count} nodes) · Non-null: ${p.non_null}/${p.rows_evaluated} · Min ${fmtNum(p.min, 3)} / Median ${fmtNum(p.median, 3)} / Max ${fmtNum(p.max, 3)}`
      : `Valid (${res.node_count} nodes) · Metrics: ${(res.referenced_metrics || []).join(", ")}`;
  } catch (err) {
    prev.textContent = `Invalid formula: ${err.message}`;
  }
}

async function onSaveFormula() {
  const name = ($("#formula-name")?.value || "").trim();
  const expr = ($("#formula-expr")?.value || "").trim();
  const direction = $("#formula-dir")?.value || "higher";
  const prev = $("#formula-preview");
  if (!name || !expr) {
    prev.textContent = "Enter both a formula name and expression.";
    return;
  }
  try {
    const created = await fetchJSON("/api/formulas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, expression: expr, direction }),
    });
    prev.textContent = `Saved as ${created.metric_id} — now selectable in Factor Weights & Filters.`;
    $("#formula-name").value = "";
    $("#formula-expr").value = "";
    await reloadMetricCatalog();
    await refreshFormulaList();
  } catch (err) {
    prev.textContent = `Save failed: ${err.message}`;
  }
}
