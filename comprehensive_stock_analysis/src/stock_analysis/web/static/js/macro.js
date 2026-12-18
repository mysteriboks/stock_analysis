// Macro & Factor-Regime Dashboard (#/macro).
import { $, el, fetchJSON, fmtNum, navigate, theme } from "./util.js";
import { exportTableCsv, toast } from "./ui.js";

let charts = [];
let cachedData = null;
let sectorHorizon = "1m";

function destroyCharts() {
  for (const ch of charts) {
    try {
      ch.destroy();
    } catch (_) {
      /* ignore */
    }
  }
  charts = [];
}

function fmtSigned(v, suffix = "%") {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  return `${n >= 0 ? "+" : ""}${fmtNum(n, 2)}${suffix}`;
}

function valCls(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "";
  return Number(v) > 0 ? "pos" : Number(v) < 0 ? "neg" : "";
}

function regimeBadgeClass(label) {
  if (label === "Risk-On") return "badge-buy";
  if (label === "Risk-Off") return "badge-sell";
  return "badge-hold";
}

export async function loadMacro(forceRefresh = false) {
  const host = $("#macro-host");
  if (!host) return;
  const btn = $("#macro-refresh-btn");
  if (btn) {
    btn.onclick = () => loadMacro(true);
    btn.disabled = true;
  }

  destroyCharts();
  host.innerHTML = "";
  host.append(el("div", { class: "skeleton", style: "height:140px;margin-bottom:14px" }));

  try {
    const q = forceRefresh ? "?refresh=true" : "";
    cachedData = await fetchJSON(`/api/macro/dashboard${q}`);
  } catch (err) {
    host.innerHTML = "";
    host.append(el("div", { class: "panel" }, el("p", { class: "neg" }, `Failed to load macro dashboard: ${err.message}`)));
    if (btn) btn.disabled = false;
    return;
  } finally {
    if (btn) btn.disabled = false;
  }

  renderMacro(host, cachedData);
}

function renderMacro(host, d) {
  destroyCharts();
  host.innerHTML = "";
  const reg = d.regime || {};
  const yc = d.yield_curve || {};
  const fx = d.commodities_fx || {};
  const spy = d.benchmark_spy || {};

  // Regime banner
  host.append(
    el("div", { class: "panel", style: "margin-bottom:16px" },
      el("div", { class: "panel-toolbar" },
        el("div", { style: "display:flex;align-items:center;gap:12px;flex-wrap:wrap" },
          el("span", { class: `rec-badge ${regimeBadgeClass(reg.label)}` }, `Regime: ${reg.label || "Neutral"}`),
          el("span", { class: "muted", style: "font-size:13px" }, reg.rationale || ""),
        ),
        el("span", { class: "muted", style: "font-size:12px" }, d.as_of ? `As of ${d.as_of.replace("T", " ").slice(0, 16)}` : ""),
      ),
      el("div", { class: "tiles", style: "margin-top:12px" },
        el("div", { class: "tile" },
          el("div", { class: "k" }, "SPY (1M / YTD)"),
          el("div", { class: `v num ${valCls(spy.ret_1m_pct)}` },
            `${fmtSigned(spy.ret_1m_pct)} / ${fmtSigned(spy.ret_ytd_pct)}`),
        ),
        el("div", { class: "tile" },
          el("div", { class: "k" }, "10Y Treasury"),
          el("div", { class: "v num" }, yc.ten_year != null ? `${fmtNum(yc.ten_year, 2)}%` : "—"),
        ),
        el("div", { class: "tile" },
          el("div", { class: "k" }, yc.spread_10y_2y != null ? "10Y − 2Y Spread" : "10Y − 3M Spread"),
          el("div", { class: `v num ${valCls(yc.spread_10y_2y ?? yc.spread_10y_3m)}` },
            fmtSigned(yc.spread_10y_2y ?? yc.spread_10y_3m),
            yc.curve_status && yc.curve_status !== "unknown"
              ? el("span", { class: "muted", style: "font-size:11px;margin-left:6px" }, `(${yc.curve_status})`)
              : null),
        ),
        el("div", { class: "tile" },
          el("div", { class: "k" }, "VIX (1Y %ile)"),
          el("div", { class: "v num" },
            reg.vix != null
              ? `${fmtNum(reg.vix, 1)}${reg.vix_1y_pct != null ? ` (${fmtNum(reg.vix_1y_pct, 0)}%)` : ""}`
              : "—"),
        ),
        el("div", { class: "tile" },
          el("div", { class: "k" }, "HYG / LQD (20D)"),
          el("div", { class: `v num ${valCls(reg.hyg_lqd_20d_pct)}` }, fmtSigned(reg.hyg_lqd_20d_pct)),
        ),
        el("div", { class: "tile" },
          el("div", { class: "k" }, "DXY / WTI / Gold"),
          el("div", { class: "v num", style: "font-size:13.5px" },
            `${fx.dxy != null ? fmtNum(fx.dxy, 1) : "—"} · $${fx.wti != null ? fmtNum(fx.wti, 1) : "—"} · $${fx.gold != null ? fmtNum(fx.gold, 0) : "—"}`),
        ),
      ),
    )
  );

  // Middle row: Yield Curve + Sector Rotation Bar Chart
  const ycCanvas = el("canvas");
  const secCanvas = el("canvas");

  const horizonToggle = el("div", { class: "seg-toggle", role: "group", "aria-label": "Sector Horizon" },
    ...[["1m", "1M"], ["3m", "3M"], ["ytd", "YTD"]].map(([key, lbl]) =>
      el("button", {
        type: "button",
        class: `seg-btn ${sectorHorizon === key ? "is-active" : ""}`,
        onclick: () => {
          sectorHorizon = key;
          renderMacro(host, d);
        },
      }, lbl)
    )
  );

  const midGrid = el("div", { class: "grid-2" },
    el("div", { class: "panel" },
      el("div", { class: "panel-head" }, el("h3", {}, "US Treasury Yield Curve")),
      el("p", { class: "panel-sub" }, "3M T-Bill, 2Y Note, and 10Y Treasury yields."),
      el("div", { style: "position:relative;height:250px;margin-top:10px" }, ycCanvas),
    ),
    el("div", { class: "panel" },
      el("div", { class: "panel-toolbar" },
        el("div", {},
          el("h3", {}, "Sector Rotation (Excess Return vs. SPY)"),
          el("p", { class: "panel-sub" }, "11 SPDR sector ETFs ranked by relative strength."),
        ),
        horizonToggle,
      ),
      el("div", { style: "position:relative;height:260px;margin-top:10px" }, secCanvas),
    ),
  );
  host.append(midGrid);

  const th = theme();
  if (typeof Chart !== "undefined") {
    const pts = (yc.points || []).filter((p) => p.yield_pct != null);
    if (pts.length) {
      charts.push(new Chart(ycCanvas.getContext("2d"), {
        type: "line",
        data: {
          labels: pts.map((p) => p.tenor),
          datasets: [{
            label: "Yield %",
            data: pts.map((p) => p.yield_pct),
            borderColor: th.accent,
            backgroundColor: th.accent + "24",
            fill: true,
            borderWidth: 2.2,
            pointRadius: 5,
            tension: 0.2,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { ticks: { color: th.faint }, grid: { display: false } },
            y: { ticks: { color: th.faint, callback: (v) => `${fmtNum(v, 2)}%` }, grid: { color: th.grid } },
          },
        },
      }));
    }

    const field = `excess_${sectorHorizon}_pct`;
    const secs = (d.sectors || [])
      .filter((s) => s[field] != null)
      .slice()
      .sort((a, b) => Number(b[field]) - Number(a[field]));
    if (secs.length) {
      charts.push(new Chart(secCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: secs.map((s) => `${s.symbol} · ${s.name}`),
          datasets: [{
            label: `Excess Return (${sectorHorizon.toUpperCase()})`,
            data: secs.map((s) => s[field]),
            backgroundColor: secs.map((s) => (Number(s[field]) >= 0 ? th.pos + "cc" : th.neg + "cc")),
            borderRadius: 4,
          }],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { ticks: { color: th.faint, callback: (v) => fmtSigned(v) }, grid: { color: th.grid } },
            y: { ticks: { color: th.text, font: { size: 11 } }, grid: { display: false } },
          },
        },
      }));
    }
  }

  // Factor Leadership + Full Sector Table
  const fl = d.factor_leadership || {};
  const factorRows = fl.factors || [];
  const factorCard = el("div", { class: "panel", style: "margin-top:16px" },
    el("div", { class: "panel-toolbar" },
      el("div", {},
        el("h3", {}, "Quant Factor Regime Leadership (Top Q5 − Bottom Q1)"),
        el("p", { class: "panel-sub" }, fl.snapshot_date
          ? `Derived from quant snapshot ${fl.snapshot_date}. Click any factor to open Screener.`
          : "Build a daily quant snapshot (`python -m stock_analysis.quant build-snapshot`) to populate factor spreads."),
      ),
    ),
    factorRows.length
      ? el("div", { style: "overflow-x:auto;margin-top:10px" },
        el("table", { class: "peers" },
          el("thead", {}, el("tr", {}, ["Style Factor", "1M Q5−Q1 Spread", "3M Q5−Q1 Spread", "Universe", ""].map((h) => el("th", {}, h)))),
          el("tbody", {}, ...factorRows.map((f) => el("tr", {},
            el("td", {}, el("strong", {}, f.label)),
            el("td", { class: `num ${valCls(f.spread_1m_pct)}` }, fmtSigned(f.spread_1m_pct)),
            el("td", { class: `num ${valCls(f.spread_3m_pct)}` }, fmtSigned(f.spread_3m_pct)),
            el("td", { class: "num muted" }, String(f.universe_count || "—")),
            el("td", { class: "wl-actions" },
              el("button", {
                type: "button",
                class: "btn btn-ghost btn-sm",
                onclick: () => {
                  const presetMap = {
                    value_score: "magic_formula",
                    quality_score: "quality_compounders",
                    momentum_score: "momentum",
                    low_vol_score: "low_volatility",
                    growth_score: "garp",
                    composite_score: "weighted_ranking",
                  };
                  sessionStorage.setItem("pending_preset_id", presetMap[f.id] || "weighted_ranking");
                  navigate("#/screener");
                },
              }, "Screen →")),
          )))
        ))
      : el("p", { class: "muted", style: "margin-top:8px" }, "Factor spread matrix unavailable until a snapshot is built."),
  );
  host.append(factorCard);

  const secsAll = d.sectors || [];
  if (secsAll.length) {
    const expBtn = el("button", {
      type: "button",
      class: "btn btn-ghost btn-sm",
      onclick: () => {
        exportTableCsv(
          "sector_rotation.csv",
          ["Symbol", "Sector", "Price", "1M %", "3M %", "6M %", "YTD %", "1M vs SPY %", "3M vs SPY %", "YTD vs SPY %"],
          secsAll.map((s) => [s.symbol, s.name, s.price, s.ret_1m_pct, s.ret_3m_pct, s.ret_6m_pct, s.ret_ytd_pct, s.excess_1m_pct, s.excess_3m_pct, s.excess_ytd_pct])
        );
        toast("Exported sector_rotation.csv", { type: "success" });
      },
    }, "Export CSV");

    host.append(
      el("div", { class: "panel", style: "margin-top:16px" },
        el("div", { class: "panel-toolbar" },
          el("h3", {}, "11-Sector Scorecard"),
          expBtn,
        ),
        el("div", { style: "overflow-x:auto;margin-top:10px" },
          el("table", { class: "peers" },
            el("thead", {}, el("tr", {},
              ["ETF", "Sector", "Price", "1M", "3M", "6M", "YTD", "1M vs SPY"].map((h) => el("th", {}, h)))),
            el("tbody", {}, ...secsAll.map((s) => el("tr", { class: "clickable", onclick: () => navigate(`#/report/${s.symbol}`) },
              el("td", {}, el("span", { class: "wl-sym" }, s.symbol)),
              el("td", {}, s.name),
              el("td", { class: "num" }, s.price != null ? `$${fmtNum(s.price, 2)}` : "—"),
              el("td", { class: `num ${valCls(s.ret_1m_pct)}` }, fmtSigned(s.ret_1m_pct)),
              el("td", { class: `num ${valCls(s.ret_3m_pct)}` }, fmtSigned(s.ret_3m_pct)),
              el("td", { class: `num ${valCls(s.ret_6m_pct)}` }, fmtSigned(s.ret_6m_pct)),
              el("td", { class: `num ${valCls(s.ret_ytd_pct)}` }, fmtSigned(s.ret_ytd_pct)),
              el("td", { class: `num ${valCls(s.excess_1m_pct)}` }, fmtSigned(s.excess_1m_pct)),
            )))
          )
        )
      )
    );
  }
}
