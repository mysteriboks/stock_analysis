// Factor Strategy Backtester view (#/backtest).

import {
  $,
  $$,
  attachSortHeaders,
  el,
  fetchJSON,
  fmtNum,
  sortByAccessor,
  theme,
  timeAgo,
} from "./util.js";
import { exportTableCsv, toast } from "./ui.js";

const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

let initialized = false;
let pollTimer = null;
let activeCharts = [];
let currentResult = null;
let currentTrades = [];
let equityLogScale = false;
let equityShowExcess = false;
let pendingHandoff = null;

function destroyCharts() {
  for (const ch of activeCharts) {
    try {
      ch.destroy();
    } catch (_) {
      /* ignore */
    }
  }
  activeCharts = [];
}

function fmtPct(v, digits = 2) {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  const n = Number(v);
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toFixed(digits)}%`;
}

function pctClass(v) {
  if (v === null || v === undefined || Number.isNaN(v)) return "";
  return Number(v) >= 0 ? "pos" : "neg";
}

function stopPolling() {
  if (pollTimer) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function setProgress(visible, title = "", stage = "", pct = 0) {
  const card = $("#bt-progress-card");
  if (!card) return;
  card.classList.toggle("hidden", !visible);
  if (visible) {
    $("#bt-prog-title").textContent = title || "Backtest";
    $("#bt-prog-stage").textContent = stage;
    $("#bt-prog-bar").style.width = `${Math.max(4, Math.min(100, Math.round(pct * 100)))}%`;
  }
}

async function refreshPitStatus() {
  try {
    const st = await fetchJSON("/api/backtest/status");
    const noPit = $("#bt-no-pit");
    const meta = $("#bt-meta");
    if (st.ready) {
      noPit.classList.add("hidden");
      meta.textContent = `PIT store ready: ${st.pit_months} monthly partitions (${st.start_month} → ${st.end_month}).`;
    } else {
      noPit.classList.remove("hidden");
      meta.textContent =
        "Point-in-time historical simulation against SPY and 3-month T-bills.";
    }
    $("#bt-run-btn").disabled = !st.ready;
  } catch (err) {
    $("#bt-meta").textContent = `Unable to check PIT status: ${err.message}`;
  }
}

async function populateModels() {
  const sel = $("#bt-model");
  const prev = sel.value;
  sel.innerHTML = "";
  try {
    const [presetsResp, modelsResp] = await Promise.all([
      fetchJSON("/api/screener/presets"),
      fetchJSON("/api/screener/models"),
    ]);
    const presets = presetsResp.items || [];
    const models = Array.isArray(modelsResp) ? modelsResp : modelsResp.items || [];

    if (presets.length) {
      const grp = el("optgroup", { label: "Built-in Presets" });
      for (const p of presets) {
        grp.append(el("option", { value: `preset:${p.id}` }, p.name));
      }
      sel.append(grp);
    }
    if (models.length) {
      const grp = el("optgroup", { label: "Saved Custom Models" });
      for (const m of models) {
        grp.append(el("option", { value: `model:${m.id}` }, m.name));
      }
      sel.append(grp);
    }
    if (prev && [...sel.options].some((o) => o.value === prev)) {
      sel.value = prev;
    }
  } catch (err) {
    sel.append(el("option", { value: "" }, `Error loading models: ${err.message}`));
  }
}

function switchTab(tabName) {
  $$("#bt-tabs .tab").forEach((b) =>
    b.classList.toggle("is-active", b.dataset.btTab === tabName)
  );
  ["overview", "heatmap", "trades", "walkforward", "montecarlo"].forEach((t) => {
    const panel = $(`#bt-tab-${t}`);
    if (panel) panel.classList.toggle("hidden", t !== tabName);
  });
}

function makeLineChart(canvas, labels, datasets, yFormatter) {
  if (typeof Chart === "undefined") return null;
  const th = theme();
  const ch = new Chart(canvas.getContext("2d"), {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { labels: { color: th.text, boxWidth: 12 } },
      },
      scales: {
        x: {
          ticks: { color: th.faint, maxTicksLimit: 10 },
          grid: { color: th.grid },
        },
        y: {
          ticks: { color: th.faint, callback: yFormatter },
          grid: { color: th.grid },
        },
      },
    },
  });
  activeCharts.push(ch);
  return ch;
}

function renderOverview(res) {
  destroyCharts();
  const root = $("#bt-tab-overview");
  root.innerHTML = "";
  const m = res.metrics || {};

  const kpis = [
    ["CAGR", fmtPct(m.cagr_pct), pctClass(m.cagr_pct)],
    ["SPY CAGR", fmtPct(m.spy_cagr_pct), pctClass(m.spy_cagr_pct)],
    ["Excess CAGR", fmtPct(m.excess_cagr_pct), pctClass(m.excess_cagr_pct)],
    ["Total Return", fmtPct(m.total_return_pct), pctClass(m.total_return_pct)],
    ["Sharpe", fmtNum(m.sharpe_ratio, 2), ""],
    ["Sortino", fmtNum(m.sortino_ratio, 2), ""],
    ["Max Drawdown", fmtPct(m.max_drawdown_pct), "neg"],
    ["Calmar", fmtNum(m.calmar_ratio, 2), ""],
    ["Monthly Win Rate", `${fmtNum(m.monthly_win_rate_pct, 1)}%`, ""],
    ["Annual Turnover", `${fmtNum(m.annual_turnover_pct, 1)}%`, ""],
    ["Total Tx Cost", `${fmtNum(m.total_tx_cost_pct, 2)}%`, ""],
    ["Months", String(m.months ?? 0), ""],
  ];

  const tiles = el(
    "div",
    { class: "tiles bt-tiles" },
    ...kpis.map(([label, val, cls]) =>
      el(
        "div",
        { class: "tile" },
        el("div", { class: "tile-label" }, label),
        el("div", { class: `tile-val ${cls}` }, val)
      )
    )
  );
  root.append(tiles);

  const eqCanvas = el("canvas");
  const ddCanvas = el("canvas");
  const excessBtn = el(
    "button",
    {
      type: "button",
      class: equityShowExcess ? "btn btn-primary btn-sm" : "btn btn-ghost btn-sm",
      onclick: () => {
        equityShowExcess = !equityShowExcess;
        renderOverview(res);
      },
    },
    "Excess (Strat − SPY)"
  );
  const scaleBtn = el(
    "button",
    {
      type: "button",
      class: "btn btn-ghost btn-sm",
      onclick: () => {
        equityLogScale = !equityLogScale;
        renderOverview(res);
      },
    },
    equityLogScale ? "Scale: Log" : "Scale: Linear"
  );
  const chartsGrid = el(
    "div",
    { class: "bt-charts-grid" },
    el(
      "div",
      { class: "panel bt-chart-panel" },
      el(
        "div",
        { class: "panel-head" },
        el("h3", {}, "Equity Curve (Base = 100)"),
        el("div", { style: "display:flex;gap:6px;align-items:center" }, excessBtn, scaleBtn)
      ),
      el("div", { class: "bt-chart-box" }, eqCanvas)
    ),
    el(
      "div",
      { class: "panel bt-chart-panel" },
      el("h3", {}, "Drawdown (%)"),
      el("div", { class: "bt-chart-box" }, ddCanvas)
    )
  );
  root.append(chartsGrid);

  const th = theme();
  const eq = m.equity_curve || [];
  const bm = m.benchmark_curve || [];
  if (eq.length && typeof Chart !== "undefined") {
    const datasets = [
      {
        label: res.model_name || "Strategy",
        data: eq.map((p) => p.value),
        borderColor: th.accent,
        backgroundColor: th.accent + "22",
        borderWidth: 2,
        pointRadius: 0,
        tension: 0.15,
      },
      {
        label: "SPY",
        data: bm.map((p) => p.value),
        borderColor: th.faint,
        borderDash: [5, 4],
        borderWidth: 1.75,
        pointRadius: 0,
        tension: 0.15,
      },
    ];
    const scales = {
      x: { ticks: { color: th.faint, maxTicksLimit: 10 }, grid: { color: th.grid } },
      y: {
        type: equityLogScale ? "logarithmic" : "linear",
        ticks: { color: th.faint, callback: (v) => fmtNum(v, 0) },
        grid: { color: th.grid },
      },
    };
    if (equityShowExcess && bm.length) {
      const bmByDate = new Map(bm.map((p) => [p.date, p.value]));
      const excessData = eq.map((p) =>
        bmByDate.has(p.date) ? Number((p.value - bmByDate.get(p.date)).toFixed(2)) : null
      );
      datasets.push({
        label: "Excess (Strat − SPY)",
        data: excessData,
        yAxisID: "y1",
        borderColor: th.pos,
        backgroundColor: th.pos + "1a",
        fill: true,
        borderWidth: 1.5,
        pointRadius: 0,
        tension: 0.15,
      });
      scales.y1 = {
        position: "right",
        grid: { drawOnChartArea: false },
        ticks: {
          color: th.pos,
          callback: (v) => (v > 0 ? `+${fmtNum(v, 0)}` : fmtNum(v, 0)),
        },
      };
    }
    const ch = new Chart(eqCanvas.getContext("2d"), {
      type: "line",
      data: {
        labels: eq.map((p) => p.date),
        datasets,
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: { legend: { labels: { color: th.text, boxWidth: 12 } } },
        scales,
      },
    });
    activeCharts.push(ch);
  }

  const dd = m.drawdown_curve || [];
  if (dd.length) {
    makeLineChart(
      ddCanvas,
      dd.map((p) => p.date),
      [
        {
          label: "Drawdown %",
          data: dd.map((p) => p.value),
          borderColor: th.neg,
          backgroundColor: th.neg + "26",
          fill: true,
          borderWidth: 1.5,
          pointRadius: 0,
          tension: 0.1,
        },
      ],
      (v) => `${v}%`
    );
  }

  const annual = m.annual_returns || [];
  if (annual.length) {
    const annCanvas = el("canvas");
    const tbl = el(
      "table",
      { class: "peers" },
      el(
        "thead",
        {},
        el(
          "tr",
          {},
          el("th", {}, "Year"),
          el("th", {}, "Strategy"),
          el("th", {}, "SPY"),
          el("th", {}, "Excess")
        )
      ),
      el(
        "tbody",
        {},
        ...annual.map((r) =>
          el(
            "tr",
            {},
            el("td", {}, String(r.year)),
            el("td", { class: pctClass(r.portfolio_pct) }, fmtPct(r.portfolio_pct)),
            el("td", { class: pctClass(r.spy_pct) }, fmtPct(r.spy_pct)),
            el("td", { class: pctClass(r.excess_pct) }, fmtPct(r.excess_pct))
          )
        )
      )
    );
    root.append(
      el(
        "div",
        { class: "bt-charts-grid", style: "margin-top:16px" },
        el(
          "div",
          { class: "panel bt-chart-panel" },
          el("h3", {}, "Annual Returns Comparison (%)"),
          el("div", { class: "bt-chart-box" }, annCanvas)
        ),
        el(
          "div",
          { class: "panel" },
          el("h3", {}, "Annual Returns"),
          el("div", { style: "overflow-x:auto;margin-top:10px" }, tbl)
        )
      )
    );
    if (typeof Chart !== "undefined") {
      const barCh = new Chart(annCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: annual.map((r) => String(r.year)),
          datasets: [
            {
              label: res.model_name || "Strategy",
              data: annual.map((r) => r.portfolio_pct),
              backgroundColor: th.accent,
            },
            {
              label: "SPY",
              data: annual.map((r) => r.spy_pct),
              backgroundColor: th.faint + "88",
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: th.text } } },
          scales: {
            x: { ticks: { color: th.faint }, grid: { color: th.grid } },
            y: { ticks: { color: th.faint, callback: (v) => `${v}%` }, grid: { color: th.grid } },
          },
        },
      });
      activeCharts.push(barCh);
    }
  }
}

function heatCellClass(val) {
  if (val === null || val === undefined) return "bt-heat-empty";
  if (val >= 5) return "bt-heat-pos-3";
  if (val >= 2) return "bt-heat-pos-2";
  if (val > 0) return "bt-heat-pos-1";
  if (val <= -5) return "bt-heat-neg-3";
  if (val <= -2) return "bt-heat-neg-2";
  if (val < 0) return "bt-heat-neg-1";
  return "";
}

function renderHeatmap(res) {
  const root = $("#bt-tab-heatmap");
  root.innerHTML = "";
  const grid = (res.metrics && res.metrics.monthly_returns) || {};
  const years = Object.keys(grid).sort();
  if (!years.length) {
    root.append(el("div", { class: "empty-state" }, "No monthly return data."));
    return;
  }
  const tbl = el(
    "table",
    { class: "peers bt-heat-table" },
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        el("th", {}, "Year"),
        ...MONTHS.map((m) => el("th", {}, m)),
        el("th", {}, "YTD")
      )
    ),
    el(
      "tbody",
      {},
      ...years.map((yr) => {
        const row = grid[yr] || {};
        return el(
          "tr",
          {},
          el("td", { class: "bt-heat-year" }, yr),
          ...MONTHS.map((m) => {
            const v = row[m];
            return el(
              "td",
              { class: `bt-heat ${heatCellClass(v)}` },
              v === undefined ? "—" : fmtPct(v, 1)
            );
          }),
          el(
            "td",
            { class: `bt-heat bt-heat-ytd ${pctClass(row.YTD)}` },
            row.YTD === undefined ? "—" : fmtPct(row.YTD, 1)
          )
        );
      })
    )
  );
  root.append(
    el(
      "div",
      { class: "panel" },
      el("h3", {}, "Monthly Returns Heatmap (%)"),
      el("div", { style: "overflow-x:auto;margin-top:10px" }, tbl)
    )
  );
}

function renderTrades(res) {
  const root = $("#bt-tab-trades");
  root.innerHTML = "";
  currentTrades = res.trades || [];
  if (!currentTrades.length) {
    root.append(el("div", { class: "empty-state" }, "No trades recorded."));
    return;
  }

  let exitMode = "all";
  let sortAcc = null;
  let sortDir = 1;

  const filterInput = el("input", {
    type: "search",
    class: "filter-input",
    placeholder: "Filter by ticker…",
    style: "max-width:200px",
  });
  const countLabel = el("span", { class: "muted" });
  const exportBtn = el(
    "button",
    {
      type: "button",
      class: "btn btn-ghost btn-sm",
      onclick: () => {
        exportTableCsv(
          "backtest_trades.csv",
          ["Entry Month", "Exit Month", "Ticker", "Rank", "Score", "Weight %", "Return %", "Exit Reason"],
          currentTrades.map((t) => [
            t.month, t.exit_month, t.ticker, t.rank, t.composite_score,
            ((t.weight || 0) * 100).toFixed(2), t.return_pct, t.exit_reason || "rebalance",
          ])
        );
      },
    },
    "Export CSV"
  );

  const thead = el(
    "thead",
    {},
    el(
      "tr",
      {},
      el("th", {}, "Entry Month"),
      el("th", {}, "Exit Month"),
      el("th", {}, "Ticker"),
      el("th", {}, "Rank"),
      el("th", {}, "Score"),
      el("th", {}, "Weight"),
      el("th", {}, "Return"),
      el("th", {}, "Exit Reason")
    )
  );
  const tbody = el("tbody");
  const tbl = el("table", { class: "peers" }, thead, tbody);

  const drawRows = () => {
    const q = filterInput.value.trim().toUpperCase();
    let filtered = q
      ? currentTrades.filter((t) => String(t.ticker || "").toUpperCase().includes(q))
      : currentTrades;
    if (exitMode === "rebalance") {
      filtered = filtered.filter((t) => (t.exit_reason || "rebalance") === "rebalance");
    } else if (exitMode === "delist") {
      filtered = filtered.filter((t) => String(t.exit_reason || "").startsWith("delist"));
    }
    if (sortAcc) filtered = sortByAccessor(filtered, sortAcc, sortDir);

    const shown = filtered.slice(0, 500);
    countLabel.textContent =
      filtered.length > 500
        ? `Showing first 500 of ${filtered.length} trades`
        : `${filtered.length} trades`;
    tbody.innerHTML = "";
    for (const t of shown) {
      tbody.append(
        el(
          "tr",
          {},
          el("td", {}, t.month || "—"),
          el("td", {}, t.exit_month || "—"),
          el("td", {}, el("strong", {}, t.ticker || "—")),
          el("td", {}, String(t.rank ?? "—")),
          el("td", {}, fmtNum(t.composite_score, 1)),
          el("td", {}, `${fmtNum((t.weight || 0) * 100, 2)}%`),
          el("td", { class: pctClass(t.return_pct) }, fmtPct(t.return_pct)),
          el("td", {}, t.exit_reason || "rebalance")
        )
      );
    }
  };

  attachSortHeaders(
    thead,
    [
      (t) => t.month,
      (t) => t.exit_month,
      (t) => t.ticker,
      (t) => t.rank,
      (t) => t.composite_score,
      (t) => t.weight,
      (t) => t.return_pct,
      (t) => t.exit_reason || "rebalance",
    ],
    (acc, dir) => {
      sortAcc = acc;
      sortDir = dir;
      drawRows();
    }
  );
  filterInput.addEventListener("input", drawRows);

  const pills = el("div", { class: "quick-pills" });
  for (const [m, lbl] of [["all", "All"], ["rebalance", "Rebalance"], ["delist", "Delistings"]]) {
    pills.append(
      el(
        "button",
        {
          type: "button",
          class: `pill-btn ${exitMode === m ? "is-active" : ""}`,
          onclick: (ev) => {
            exitMode = m;
            pills.querySelectorAll(".pill-btn").forEach((b) => b.classList.remove("is-active"));
            ev.currentTarget.classList.add("is-active");
            drawRows();
          },
        },
        lbl
      )
    );
  }
  drawRows();

  root.append(
    el(
      "div",
      { class: "panel" },
      el(
        "div",
        {
          style:
            "display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap",
        },
        el("h3", {}, "Rebalance Trade Log"),
        el("div", { style: "display:flex;align-items:center;gap:10px;flex-wrap:wrap" }, pills, countLabel, filterInput, exportBtn)
      ),
      el("div", { style: "overflow-x:auto;margin-top:10px" }, tbl)
    )
  );
}

function renderWalkForward(res) {
  const root = $("#bt-tab-walkforward");
  root.innerHTML = "";
  const wf = res.walk_forward;
  if (!wf) {
    root.append(
      el(
        "div",
        { class: "empty-state" },
        "Walk-Forward Validation was not enabled for this run."
      )
    );
    return;
  }
  if (!wf.available) {
    root.append(
      el("div", { class: "panel" }, el("p", { class: "muted" }, wf.reason || "Walk-forward unavailable."))
    );
    return;
  }

  const tiles = el(
    "div",
    { class: "tiles bt-tiles" },
    ...[
      ["Avg IS Sharpe", fmtNum(wf.avg_is_sharpe, 2), ""],
      ["Stitched OOS Sharpe", fmtNum(wf.oos_sharpe, 2), ""],
      ["OOS CAGR", fmtPct(wf.oos_cagr_pct), pctClass(wf.oos_cagr_pct)],
      [
        "Degradation Ratio (OOS/IS)",
        wf.degradation_ratio === null || wf.degradation_ratio === undefined
          ? "—"
          : fmtNum(wf.degradation_ratio, 2),
        "",
      ],
    ].map(([l, v, c]) =>
      el(
        "div",
        { class: "tile" },
        el("div", { class: "tile-label" }, l),
        el("div", { class: `tile-val ${c}` }, v)
      )
    )
  );
  root.append(tiles);

  const canvas = el("canvas");
  root.append(
    el(
      "div",
      { class: "panel bt-chart-panel", style: "margin-top:14px" },
      el("h3", {}, "Stitched Out-of-Sample Equity vs SPY"),
      el("div", { class: "bt-chart-box" }, canvas)
    )
  );
  const th = theme();
  const eq = wf.oos_equity_curve || [];
  const bm = wf.oos_benchmark_curve || [];
  if (eq.length) {
    makeLineChart(
      canvas,
      eq.map((p) => p.date),
      [
        {
          label: "OOS Strategy",
          data: eq.map((p) => p.value),
          borderColor: th.accent,
          borderWidth: 2,
          pointRadius: 0,
        },
        {
          label: "SPY",
          data: bm.map((p) => p.value),
          borderColor: th.faint,
          borderDash: [5, 4],
          borderWidth: 1.5,
          pointRadius: 0,
        },
      ],
      (v) => fmtNum(v, 0)
    );
  }

  const tbl = el(
    "table",
    { class: "peers" },
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        el("th", {}, "In-Sample Window"),
        el("th", {}, "OOS Window"),
        el("th", {}, "Selected Top N"),
        el("th", {}, "IS Sharpe"),
        el("th", {}, "OOS Sharpe"),
        el("th", {}, "OOS CAGR"),
        el("th", {}, "OOS Max DD")
      )
    ),
    el(
      "tbody",
      {},
      ...(wf.windows || []).map((w) =>
        el(
          "tr",
          {},
          el("td", {}, w.is_range),
          el("td", {}, w.oos_range),
          el("td", {}, String(w.chosen_top_n)),
          el("td", {}, fmtNum(w.is_sharpe, 2)),
          el("td", {}, fmtNum(w.oos_sharpe, 2)),
          el("td", { class: pctClass(w.oos_cagr_pct) }, fmtPct(w.oos_cagr_pct)),
          el("td", { class: "neg" }, fmtPct(w.oos_max_dd_pct))
        )
      )
    )
  );
  root.append(
    el(
      "div",
      { class: "panel", style: "margin-top:14px" },
      el("h3", {}, "Rolling Walk-Forward Windows"),
      el("div", { style: "overflow-x:auto;margin-top:10px" }, tbl)
    )
  );
}

function renderMonteCarlo(res) {
  const root = $("#bt-tab-montecarlo");
  root.innerHTML = "";
  const mc = res.monte_carlo;
  if (!mc) {
    root.append(
      el(
        "div",
        { class: "empty-state" },
        "Monte Carlo bootstrap was not enabled for this run."
      )
    );
    return;
  }
  if (!mc.available) {
    root.append(
      el("div", { class: "panel" }, el("p", { class: "muted" }, mc.reason || "Monte Carlo unavailable."))
    );
    return;
  }

  const cagrP = mc.cagr_percentiles || {};
  const mddP = mc.max_drawdown_percentiles || {};
  const tiles = el(
    "div",
    { class: "tiles bt-tiles" },
    ...[
      ["Prob. Beat SPY", `${fmtNum(mc.prob_beat_spy_pct, 1)}%`, pctClass((mc.prob_beat_spy_pct || 0) - 50)],
      ["Median CAGR (p50)", fmtPct(cagrP.p50), pctClass(cagrP.p50)],
      ["Downside CAGR (p5)", fmtPct(cagrP.p5), pctClass(cagrP.p5)],
      ["Upside CAGR (p95)", fmtPct(cagrP.p95), pctClass(cagrP.p95)],
      ["Median Max DD (p50)", fmtPct(mddP.p50), "neg"],
      ["Tail Max DD (p5)", fmtPct(mddP.p5), "neg"],
    ].map(([l, v, c]) =>
      el(
        "div",
        { class: "tile" },
        el("div", { class: "tile-label" }, l),
        el("div", { class: `tile-val ${c}` }, v)
      )
    )
  );
  root.append(tiles);

  const tbl = el(
    "table",
    { class: "peers" },
    el(
      "thead",
      {},
      el(
        "tr",
        {},
        el("th", {}, "Metric"),
        el("th", {}, "5th pct"),
        el("th", {}, "25th pct"),
        el("th", {}, "50th pct"),
        el("th", {}, "75th pct"),
        el("th", {}, "95th pct")
      )
    ),
    el(
      "tbody",
      {},
      el(
        "tr",
        {},
        el("td", {}, "Annualized Return (CAGR)"),
        ...["p5", "p25", "p50", "p75", "p95"].map((k) =>
          el("td", { class: pctClass(cagrP[k]) }, fmtPct(cagrP[k]))
        )
      ),
      el(
        "tr",
        {},
        el("td", {}, "Max Drawdown"),
        ...["p5", "p25", "p50", "p75", "p95"].map((k) =>
          el("td", { class: "neg" }, fmtPct(mddP[k]))
        )
      )
    )
  );
  const mcCanvas = el("canvas");
  root.append(
    el(
      "div",
      { class: "bt-charts-grid", style: "margin-top:14px" },
      el(
        "div",
        { class: "panel bt-chart-panel" },
        el("h3", {}, "Bootstrap Distribution (5th – 95th Percentile)"),
        el("div", { class: "bt-chart-box" }, mcCanvas)
      ),
      el(
        "div",
        { class: "panel" },
        el(
          "h3",
          {},
          `Circular Block-Bootstrap Percentiles (${mc.simulations} sims, ${mc.block_size}-month blocks, seed ${mc.seed})`
        ),
        el("div", { style: "overflow-x:auto;margin-top:10px" }, tbl)
      )
    )
  );
  if (typeof Chart !== "undefined") {
    const th = theme();
    const keys = ["p5", "p25", "p50", "p75", "p95"];
    const mcCh = new Chart(mcCanvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: ["5th pct", "25th pct", "50th pct (Med)", "75th pct", "95th pct"],
        datasets: [
          {
            label: "CAGR %",
            data: keys.map((k) => cagrP[k]),
            backgroundColor: th.accent,
          },
          {
            label: "Max Drawdown %",
            data: keys.map((k) => mddP[k]),
            backgroundColor: th.neg + "aa",
          },
        ],
      },
      options: {
        indexAxis: "y",
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: th.text } } },
        scales: {
          x: { ticks: { color: th.faint, callback: (v) => `${v}%` }, grid: { color: th.grid } },
          y: { ticks: { color: th.faint }, grid: { color: th.grid } },
        },
      },
    });
    activeCharts.push(mcCh);
  }
}

function renderResult(res) {
  currentResult = res;
  destroyCharts();
  $("#bt-results").classList.remove("hidden");

  const banner = $("#bt-bias-banner");
  const cov = res.coverage || {};
  if (cov.survivorship_biased) {
    banner.classList.remove("hidden");
    banner.textContent =
      cov.note ||
      `Survivorship bias disclosure: ${cov.delisted_securities ?? 0} delisted securities in PIT universe (${cov.pit_start || "?"} → ${cov.pit_end || "?"}).`;
  } else {
    banner.classList.add("hidden");
  }

  renderOverview(res);
  renderHeatmap(res);
  renderTrades(res);
  renderWalkForward(res);
  renderMonteCarlo(res);
  switchTab("overview");
}

async function openRun(runId) {
  try {
    const data = await fetchJSON(`/api/backtest/${encodeURIComponent(runId)}`);
    if (data.status === "completed" && data.result) {
      setProgress(false);
      renderResult(data.result);
    } else if (data.status === "failed") {
      setProgress(true, data.model_name, `Failed: ${data.error || "Unknown error"}`, 1);
    } else {
      startPolling(runId, data.model_name);
    }
  } catch (err) {
    setProgress(true, "Backtest", `Error: ${err.message}`, 1);
  }
}

function startPolling(runId, title) {
  stopPolling();
  setProgress(true, title || "Backtest", "Running simulation…", 0.1);
  const poll = async () => {
    try {
      const st = await fetchJSON(`/api/backtest/${encodeURIComponent(runId)}`);
      if (st.status === "completed") {
        stopPolling();
        setProgress(false);
        if (st.result) renderResult(st.result);
        refreshRunsList();
      } else if (st.status === "failed") {
        stopPolling();
        setProgress(true, st.model_name, `Failed: ${st.error || "Unknown error"}`, 1);
        refreshRunsList();
      } else {
        const pct = Number(st.progress || 0);
        setProgress(
          true,
          st.model_name,
          st.status === "queued" ? "Queued…" : `Simulating (${Math.round(pct * 100)}%)…`,
          pct
        );
      }
    } catch (err) {
      stopPolling();
      setProgress(true, title || "Backtest", `Polling error: ${err.message}`, 1);
    }
  };
  poll();
  pollTimer = setInterval(poll, 1000);
}

async function refreshRunsList() {
  const tbody = $("#bt-runs-body");
  const empty = $("#bt-runs-empty");
  try {
    const resp = await fetchJSON("/api/backtests?limit=25");
    const items = resp.items || [];
    tbody.innerHTML = "";
    empty.classList.toggle("hidden", items.length > 0);
    for (const r of items) {
      const s = r.summary || {};
      const badgeCls =
        r.status === "completed"
          ? "badge-buy"
          : r.status === "failed"
          ? "badge-sell"
          : "badge-neutral";
      const actions = el(
        "td",
        { style: "white-space:nowrap;text-align:right" },
        el(
          "button",
          {
            type: "button",
            class: "btn btn-secondary btn-sm",
            onclick: () => openRun(r.id),
          },
          "Open"
        ),
        " ",
        el(
          "button",
          {
            type: "button",
            class: "btn btn-ghost btn-sm",
            disabled: r.status === "queued" || r.status === "running" ? "true" : null,
            onclick: async () => {
              try {
                await fetchJSON(`/api/backtest/${encodeURIComponent(r.id)}`, {
                  method: "DELETE",
                });
                toast("Backtest run deleted", { type: "info" });
                refreshRunsList();
              } catch (err) {
                toast(`Delete failed: ${err.message}`, { type: "error" });
              }
            },
          },
          "Delete"
        )
      );
      tbody.append(
        el(
          "tr",
          {},
          el("td", {}, el("strong", {}, r.model_name || "—")),
          el("td", {}, el("span", { class: `rec-badge ${badgeCls}` }, r.status)),
          el("td", { class: pctClass(s.cagr_pct) }, s.cagr_pct !== undefined ? fmtPct(s.cagr_pct) : "—"),
          el("td", { class: pctClass(s.spy_cagr_pct) }, s.spy_cagr_pct !== undefined ? fmtPct(s.spy_cagr_pct) : "—"),
          el("td", {}, s.sharpe_ratio !== undefined ? fmtNum(s.sharpe_ratio, 2) : "—"),
          el("td", { class: "neg" }, s.max_drawdown_pct !== undefined ? fmtPct(s.max_drawdown_pct) : "—"),
          el("td", { class: "muted" }, timeAgo(r.created_at) || r.created_at || "—"),
          actions
        )
      );
    }
  } catch (err) {
    tbody.innerHTML = "";
    empty.classList.remove("hidden");
    empty.textContent = `Unable to load backtest history: ${err.message}`;
  }
}

async function onSubmit(e) {
  e.preventDefault();
  const selVal = $("#bt-model").value || "";
  if (!selVal && !pendingHandoff) return;

  const payload = {
    lookback_years: Number($("#bt-lookback").value || 10),
    top_n: Number($("#bt-topn").value || 20),
    rebalance_timing: $("#bt-timing").value || "month_end_close",
    tx_cost_bps: Number($("#bt-cost").value || 10),
    reinvest_dividends: $("#bt-div").checked,
    run_walk_forward: $("#bt-wf").checked,
    run_monte_carlo: $("#bt-mc").checked,
  };
  if (pendingHandoff && selVal === "__handoff__") {
    if (pendingHandoff.model) payload.model = pendingHandoff.model;
    else if (pendingHandoff.model_id) payload.model_id = pendingHandoff.model_id;
    else if (pendingHandoff.preset_id) payload.preset_id = pendingHandoff.preset_id;
    if (Array.isArray(pendingHandoff.filters) && pendingHandoff.filters.length) {
      payload.filters = pendingHandoff.filters;
    }
  } else if (selVal.startsWith("preset:")) {
    payload.preset_id = selVal.slice("preset:".length);
  } else if (selVal.startsWith("model:")) {
    payload.model_id = selVal.slice("model:".length);
  }

  try {
    const resp = await fetchJSON("/api/backtest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    startPolling(resp.id, resp.model_name);
    refreshRunsList();
  } catch (err) {
    setProgress(true, "Backtest", `Submission failed: ${err.message}`, 1);
  }
}

function bindEvents() {
  $("#bt-form").addEventListener("submit", onSubmit);
  $$("#bt-tabs .tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.btTab));
  });
  window.addEventListener("themechange", () => {
    if (currentResult) renderResult(currentResult);
  });
}

function applyPendingHandoff() {
  const raw = sessionStorage.getItem("pending_backtest_handoff");
  if (!raw) return;
  sessionStorage.removeItem("pending_backtest_handoff");
  try {
    pendingHandoff = JSON.parse(raw);
    const sel = $("#bt-model");
    if (sel && pendingHandoff) {
      const opt = el("option", { value: "__handoff__" }, `Screener: ${pendingHandoff.name || "Custom Model"}`);
      sel.prepend(opt);
      sel.value = "__handoff__";
      toast(`Loaded "${pendingHandoff.name || "Screener model"}" — click Run Backtest`, { type: "info" });
    }
  } catch (_) {
    pendingHandoff = null;
  }
}

export async function loadBacktest() {
  if (!initialized) {
    initialized = true;
    bindEvents();
  }
  await Promise.all([refreshPitStatus(), populateModels(), refreshRunsList()]);
  applyPendingHandoff();
}
