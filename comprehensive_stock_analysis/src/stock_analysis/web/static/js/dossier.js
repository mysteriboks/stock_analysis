// Institutional 10-tab Equity Dossier (#/report/<SYMBOL>).
// Works instantly for every stock in the quant snapshot/universe even before an
// AI report is generated, while layering CrewAI report content seamlessly.
import {
  $,
  $$,
  badgeClass,
  el,
  fetchJSON,
  fmtCompact,
  fmtMoney,
  fmtNum,
  makeSortable,
  navigate,
  theme,
  timeAgo,
} from "./util.js";
import {
  exportTableCsv,
  forensicDots,
  scoreMeter,
  sicToSector,
  toast,
} from "./ui.js";
import { renderSankey } from "./sankey.js";
import { startAnalysis } from "./analyze.js";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "news", label: "News" },
  { id: "scoring", label: "Scoring (9)" },
  { id: "insiders", label: "Insiders & Congress" },
  { id: "institutions", label: "Institutions & 13F" },
  { id: "earnings", label: "Earnings" },
  { id: "options", label: "Options & Vol" },
  { id: "income", label: "Income Statement" },
  { id: "cashflow", label: "Cash Flow" },
  { id: "balance", label: "Balance Sheet" },
  { id: "filing_ai", label: "Filing Diff & AI Report" },
];

let activeSymbol = "";
let activeTab = "overview";
let cachedDossier = null;
let charts = [];
let priceRange = "1Y";
let showSma50 = true;
let showSma200 = true;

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

function fmtPctDec(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const pct = Number(v) * 100;
  return `${pct > 0 ? "+" : ""}${pct.toFixed(digits)}%`;
}

function fmtPct(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  return `${n > 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

function signCls(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "";
  return Number(v) >= 0 ? "pos" : "neg";
}

function scoreRingSvg(score) {
  const val = Math.max(0, Math.min(100, Number(score || 0)));
  const r = 34;
  const circ = 2 * Math.PI * r;
  const dash = (val / 100) * circ;
  const th = theme();
  const stroke = val >= 75 ? th.pos : val >= 45 ? "#d97706" : th.neg;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 88 88");
  svg.setAttribute("class", "dossier-ring-svg");
  const bg = document.createElementNS(ns, "circle");
  bg.setAttribute("cx", "44"); bg.setAttribute("cy", "44"); bg.setAttribute("r", String(r));
  bg.setAttribute("fill", "none"); bg.setAttribute("stroke", th.grid); bg.setAttribute("stroke-width", "7");
  const fg = document.createElementNS(ns, "circle");
  fg.setAttribute("cx", "44"); fg.setAttribute("cy", "44"); fg.setAttribute("r", String(r));
  fg.setAttribute("fill", "none"); fg.setAttribute("stroke", stroke); fg.setAttribute("stroke-width", "7");
  fg.setAttribute("stroke-linecap", "round");
  fg.setAttribute("stroke-dasharray", `${dash.toFixed(1)} ${circ.toFixed(1)}`);
  fg.setAttribute("transform", "rotate(-90 44 44)");
  const txt = document.createElementNS(ns, "text");
  txt.setAttribute("x", "44"); txt.setAttribute("y", "49");
  txt.setAttribute("text-anchor", "middle");
  txt.setAttribute("fill", "currentColor");
  txt.setAttribute("font-size", "22");
  txt.setAttribute("font-weight", "800");
  txt.textContent = fmtNum(val, 0);
  svg.append(bg, fg, txt);
  return svg;
}

function sectionHead(iconChar, tone, title, subtitle, badgeNode = null) {
  return el(
    "div",
    { class: "dos-sec-head" },
    el(
      "div",
      { class: "dos-sec-title-wrap" },
      el("span", { class: `dos-sec-icon tone-${tone}` }, iconChar),
      el("div", {}, el("h3", {}, title), subtitle ? el("p", { class: "panel-sub" }, subtitle) : null)
    ),
    badgeNode
  );
}

/* ── Main Entry ──────────────────────────────────────────────────────────── */

export async function renderDossier(symbol) {
  const sym = String(symbol || "").trim().toUpperCase();
  activeSymbol = sym;
  activeTab = "overview";
  $("#report-title").textContent = sym;
  $("#report-name").textContent = "Loading…";
  $("#report-frame").src = `/api/reports/${encodeURIComponent(sym)}/html`;

  const host = $("#dossier-host");
  if (!host) return;
  host.innerHTML = "";
  host.append(el("div", { class: "skeleton", style: "height:180px;margin-bottom:14px" }));
  destroyCharts();
  syncTabBar();

  try {
    cachedDossier = await fetchJSON(`/api/stock/${encodeURIComponent(sym)}/dossier?include_live=true`);
  } catch (err) {
    host.innerHTML = "";
    host.append(
      el(
        "div",
        { class: "panel" },
        el("h3", {}, `${sym} unavailable`),
        el("p", { class: "muted", style: "margin-top:8px" }, err.message),
        el(
          "button",
          {
            type: "button",
            class: "btn btn-primary btn-sm",
            onclick: () => {
              navigate("#/new");
              setTimeout(() => startAnalysis({ symbol: sym, depth: "standard", asset_type: "stock", use_cache: true }), 60);
            },
          },
          `Run AI Analysis for ${sym}`
        )
      )
    );
    return;
  }

  if (activeSymbol !== sym) return;
  const d = cachedDossier;
  $("#report-name").textContent = `${d.name || sym}${d.exchange ? ` · ${d.exchange}` : ""}`;
  const subEl = $("#dossier-taxonomy");
  if (subEl) {
    subEl.textContent = [d.sector || sicToSector(d.sic), d.industry, d.sic ? `SIC ${d.sic}` : ""]
      .filter(Boolean)
      .join(" · ");
  }

  const refresh = $("#report-refresh");
  if (refresh) {
    refresh.dataset.symbol = sym;
    refresh.dataset.asset = "auto";
  }
  const pdf = $("#report-pdf");
  if (pdf) {
    pdf.dataset.symbol = sym;
    pdf.classList.toggle("hidden", !d.has_ai_report);
  }
  const xlBtn = $("#report-excel");
  if (xlBtn) {
    xlBtn.dataset.symbol = sym;
    xlBtn.classList.toggle("hidden", !(d.has_ai_report || (d.metrics && d.metrics.current_price != null)));
    xlBtn.onclick = () => {
      window.open(`/api/reports/${encodeURIComponent(sym)}/excel`, "_blank", "noopener");
    };
  }
  const askBtn = $("#report-ask-btn");
  if (askBtn) {
    askBtn.onclick = () => openDossierQaDrawer(sym);
  }

  wireHeaderActions(d);
  rebuildTabBar();
  renderActiveTab();
}

function wireHeaderActions(d) {
  const sym = d.symbol;
  $("#report-change-stock")?.addEventListener("click", () => {
    $("#cmd-trigger")?.click();
  });
  const scrBtn = $("#report-open-screener");
  if (scrBtn) {
    scrBtn.onclick = () => {
      sessionStorage.setItem("pending_audit_symbol", sym);
      navigate("#/screener");
    };
  }
  const watchBtn = $("#report-watch-btn");
  if (watchBtn) {
    watchBtn.disabled = false;
    watchBtn.textContent = "+ Watch";
    watchBtn.onclick = async () => {
      try {
        await fetchJSON("/api/watchlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: sym, notes: `Added from ${sym} Dossier` }),
        });
        watchBtn.textContent = "✓ Watched";
        watchBtn.disabled = true;
        toast(`Added ${sym} to Watchlist`, { type: "success" });
      } catch (err) {
        toast(err.message, { type: "error" });
      }
    };
  }
}

function visibleTabs() {
  const d = cachedDossier;
  const allH = (d && (d.etf_all_holdings || d.etf_holdings)) || [];
  const isEtf = Boolean(d && (d.asset_type === "etf" || d.etf_profile || allH.length));
  if (!isEtf) return TABS;
  const label = allH.length ? `Holdings (${allH.length})` : "Holdings";
  return [TABS[0], { id: "holdings", label }, ...TABS.slice(1)];
}

function rebuildTabBar() {
  const bar = $("#dossier-tabs");
  if (!bar) return;
  bar.innerHTML = "";
  for (const t of visibleTabs()) {
    bar.append(
      el(
        "button",
        {
          type: "button",
          class: `tab ${t.id === activeTab ? "is-active" : ""}`,
          "data-dos-tab": t.id,
          onclick: () => {
            activeTab = t.id;
            syncTabBar();
            renderActiveTab();
          },
        },
        t.label
      )
    );
  }
}

export function initDossierChrome() {
  rebuildTabBar();
  window.addEventListener("themechange", () => {
    if (cachedDossier && $("#view-report")?.classList.contains("is-active")) {
      renderActiveTab();
    }
  });
}

function syncTabBar() {
  $$("#dossier-tabs .tab").forEach((b) =>
    b.classList.toggle("is-active", b.dataset.dosTab === activeTab)
  );
  const frameWrap = $("#tab-full");
  if (frameWrap) frameWrap.classList.toggle("hidden", activeTab !== "filing_ai");
}

function renderActiveTab() {
  if (!cachedDossier) return;
  destroyCharts();
  const host = $("#dossier-host");
  if (!host) return;
  host.innerHTML = "";
  const d = cachedDossier;

  if (activeTab === "overview") renderOverviewTab(host, d);
  else if (activeTab === "holdings") renderHoldingsTab(host, d);
  else if (activeTab === "news") renderNewsTab(host, d);
  else if (activeTab === "scoring") renderScoringTab(host, d);
  else if (activeTab === "insiders") renderInsidersTab(host, d);
  else if (activeTab === "institutions") renderInstitutionsTab(host, d);
  else if (activeTab === "earnings") renderEarningsTab(host, d);
  else if (activeTab === "options") renderOptionsTab(host, d);
  else if (activeTab === "income") renderStatementTab(host, d, "income");
  else if (activeTab === "cashflow") renderStatementTab(host, d, "cashflow");
  else if (activeTab === "balance") renderStatementTab(host, d, "balance");
  else if (activeTab === "filing_ai") renderFilingAndAiTab(host, d);
}

/* ── TAB 1: Overview (Research Layout) ────────────────────────────────── */

function filterBarsByRange(bars, range) {
  if (!bars.length || range === "ALL") return bars;
  const lastDateStr = String(bars[bars.length - 1].date || "").slice(0, 10);
  const lastMs = Date.parse(lastDateStr + "T00:00:00Z");
  if (Number.isNaN(lastMs)) return bars;
  if (range === "YTD") {
    const yr = lastDateStr.slice(0, 4);
    const hit = bars.filter((b) => String(b.date || "") >= `${yr}-01-01`);
    return hit.length >= 2 ? hit : bars.slice(-2);
  }
  const calDays = { "1M": 31, "3M": 92, "6M": 183, "1Y": 366, "3Y": 1096, "5Y": 1827 };
  const days = calDays[range] || 366;
  const cutoff = new Date(lastMs - days * 86400000).toISOString().slice(0, 10);
  const hit = bars.filter((b) => String(b.date || "") >= cutoff);
  return hit.length >= 2 ? hit : bars.slice(-2);
}

function renderOverviewTab(host, d) {
  const m = d.metrics || {};

  // 0. AI Recommendation Banner (when analyzed)
  const rec = d.chart_data?.recommendation;
  if (rec && rec.recommendation) {
    host.append(
      el(
        "div",
        { class: "rec-banner", style: "margin-bottom:14px" },
        el("span", { class: `rec-badge ${badgeClass(rec.recommendation)}` }, `AI: ${String(rec.recommendation).toUpperCase()}`),
        el(
          "div",
          { class: "rec-meta" },
          rec.target_price != null ? el("span", {}, el("b", {}, fmtMoney(rec.target_price)), document.createTextNode("Target")) : null,
          rec.confidence != null ? el("span", {}, el("b", {}, String(rec.confidence)), document.createTextNode("Confidence")) : null,
          rec.summary ? el("span", { class: "muted", style: "max-width:620px" }, rec.summary) : null
        )
      )
    );
  }

  // 1. About Card
  const descText = (d.description || "").trim();
  const sectorName = d.sector || sicToSector(d.sic);
  const aboutLeft = el("div", { class: "dos-about-left" });
  if (descText) {
    const p = el("p", { class: "summary-desc is-clamped" }, descText);
    aboutLeft.append(p);
    if (descText.length > 280) {
      const btn = el("button", { type: "button", class: "btn btn-ghost btn-sm" }, "Show more ∨");
      btn.onclick = () => {
        const clamped = p.classList.toggle("is-clamped");
        btn.textContent = clamped ? "Show more ∨" : "Show less ∧";
      };
      aboutLeft.append(btn);
    }
  } else {
    aboutLeft.append(
      el(
        "p",
        { class: "muted" },
        `${d.name} (${d.symbol}) · Classified under ${sectorName}${d.sic ? ` (SIC ${d.sic})` : ""}. Run an AI analysis to populate a full company business profile.`
      )
    );
  }

  const aboutRight = el(
    "div",
    { class: "dos-about-meta" },
    el("div", { class: "dos-meta-row" }, el("span", { class: "k" }, "Sector"), el("strong", {}, sectorName)),
    d.industry ? el("div", { class: "dos-meta-row" }, el("span", { class: "k" }, "Industry"), el("strong", {}, d.industry)) : null,
    d.employees ? el("div", { class: "dos-meta-row" }, el("span", { class: "k" }, "Employees"), el("strong", { class: "num" }, fmtNum(d.employees, 0))) : null,
    el(
      "button",
      {
        type: "button",
        class: "btn btn-ghost btn-sm",
        style: "margin-top:6px;padding-left:0",
        onclick: () => {
          sessionStorage.setItem("pending_nl_query", sectorName);
          navigate("#/screener");
        },
      },
      `See ${sectorName} peers on Screener →`
    )
  );

  host.append(
    el(
      "div",
      { class: "panel dos-card" },
      sectionHead("🏢", "slate", `About ${d.name}`, "Company profile & classification", el("span", { class: "chip" }, sectorName)),
      el("div", { class: "dos-about-grid" }, aboutLeft, aboutRight)
    )
  );

  // 2. Price & Chart + 52w Range + 8 Key Figures
  host.append(buildPriceOverviewCard(d, m));

  // 2b. ETF Top Holdings (when security is an ETF or has holdings data)
  const isEtf = d.asset_type === "etf" || Boolean(d.chart_data?.etf_profile);
  if (isEtf || (d.etf_holdings || []).length) {
    host.append(buildEtfHoldingsCard(d));
  }

  // 3. Scoring Model Card (Green-tinted)
  if (d.primary_audit || (d.scoring_models || []).length) {
    host.append(buildScoringSummaryCard(d));
  }

  // 4. Returns Compared Card (Amber-tinted)
  if ((d.returns_compared || []).length) {
    host.append(buildReturnsComparedCard(d));
  }

  // 5. Dividends + Latest News 2-column row
  host.append(el("div", { class: "grid-2", style: "margin-top:14px" }, buildDividendsCard(m), buildLatestNewsCard(d)));

  // 6. Peers Table with Inline Market Cap Bars
  if ((d.peers || []).length) {
    host.append(buildPeersCard(d));
  }

  // 7. Valuation & Fundamentals + Risk & Technical Trend (2-col row)
  host.append(el("div", { class: "grid-2", style: "margin-top:14px" }, buildFundamentalsCard(m), buildRiskAndTrendCard(m)));
}

function buildPriceOverviewCard(d, m) {
  const allBars = d.prices?.bars || [];
  const sub = filterBarsByRange(allBars, priceRange);
  const curPx = m.close_price ?? d.prices?.range_52w?.current ?? (sub[sub.length - 1]?.close ?? null);
  const firstPx = sub[0]?.adj_close || sub[0]?.close || curPx;
  const lastPx = sub[sub.length - 1]?.adj_close || sub[sub.length - 1]?.close || curPx;
  const chgDollar = firstPx && lastPx ? lastPx - firstPx : null;
  const chgPct = firstPx > 0 && lastPx ? ((lastPx / firstPx) - 1) * 100 : null;

  const priceCanvas = el("canvas");
  const volCanvas = el("canvas");

  const tfBar = el("div", { class: "quick-pills" });
  for (const tf of ["1M", "3M", "6M", "YTD", "1Y", "3Y", "5Y"]) {
    tfBar.append(
      el(
        "button",
        {
          type: "button",
          class: `pill-btn ${priceRange === tf ? "is-active" : ""}`,
          onclick: () => {
            priceRange = tf;
            renderActiveTab();
          },
        },
        tf
      )
    );
  }

  const sma50Chk = el("input", { type: "checkbox" });
  sma50Chk.checked = showSma50;
  sma50Chk.onchange = () => {
    showSma50 = sma50Chk.checked;
    renderActiveTab();
  };
  const sma200Chk = el("input", { type: "checkbox" });
  sma200Chk.checked = showSma200;
  sma200Chk.onchange = () => {
    showSma200 = sma200Chk.checked;
    renderActiveTab();
  };

  // 52-week range slider widget
  const r52 = d.prices?.range_52w || {};
  let rangeNode = null;
  if (r52.low != null && r52.high != null && r52.high > r52.low && r52.current != null) {
    const pctPos = Math.max(0, Math.min(100, ((r52.current - r52.low) / (r52.high - r52.low)) * 100));
    rangeNode = el(
      "div",
      { class: "dos-52w-box" },
      el(
        "div",
        { class: "dos-52w-labels num" },
        el("span", {}, `52w Low ${fmtMoney(r52.low)}`),
        el("span", { class: "muted" }, `${fmtNum(Math.abs(r52.pct_below_high || 0), 1)}% below high · +${fmtNum(r52.pct_above_low || 0, 1)}% above low`),
        el("span", {}, `52w High ${fmtMoney(r52.high)}`)
      ),
      el(
        "div",
        { class: "dos-52w-track" },
        el("div", { class: "dos-52w-fill", style: `width:${pctPos.toFixed(1)}%` }),
        el("div", { class: "dos-52w-dot", style: `left:${pctPos.toFixed(1)}%`, title: fmtMoney(r52.current) })
      )
    );
  }

  const keyGrid = el(
    "div",
    { class: "tiles", style: "margin-top:14px" },
    ...[
      ["Price", curPx != null ? fmtMoney(curPx) : "—"],
      ["Market cap", m.market_cap != null ? fmtMoney(m.market_cap) : "—"],
      ["Traded / day (20d)", m.median_dollar_volume_20d != null ? fmtMoney(m.median_dollar_volume_20d) : "—"],
      ["Beta", fmtNum(m.beta, 2)],
      ["Price as of", d.prices?.as_of || d.snapshot_date || "—"],
      ["Financials through", m.latest_filing_date || d.snapshot_date || "—"],
      ["Net Insider Buy (90d)", d.insiders?.summary?.net_90d_usd ? fmtMoney(d.insiders.summary.net_90d_usd) : "—"],
      ["6M Momentum", fmtPctDec(m.return_6m)],
    ].map(([k, v]) => el("div", { class: "tile" }, el("div", { class: "k" }, k), el("div", { class: "v num" }, v)))
  );

  const hasVol = sub.some((b) => (b.volume || 0) > 0);
  const card = el(
    "div",
    { class: "panel dos-card" },
    sectionHead(
      "📈",
      "blue",
      "Price & Chart",
      d.prices?.as_of ? `Split-adjusted daily closes through ${d.prices.as_of}` : "Historical price series",
      el("span", { class: "chip num" }, `${fmtMoney(curPx)}`)
    ),
    el(
      "div",
      { class: "dos-price-hero" },
      el("span", { class: "dos-price-big num" }, fmtMoney(curPx)),
      chgPct != null
        ? el(
            "span",
            { class: `rec-badge ${chgPct >= 0 ? "badge-buy" : "badge-sell"} num` },
            `${chgPct >= 0 ? "▲" : "▼"} ${chgDollar >= 0 ? "+" : ""}${fmtMoney(chgDollar)} (${fmtPct(chgPct)}) · ${priceRange}`
          )
        : null
    ),
    el(
      "div",
      { class: "dos-price-controls" },
      tfBar,
      el(
        "div",
        { style: "display:flex;gap:12px;align-items:center" },
        el("label", { class: "check", style: "font-size:12.5px" }, sma50Chk, "50d SMA"),
        el("label", { class: "check", style: "font-size:12.5px" }, sma200Chk, "200d SMA")
      )
    ),
    sub.length
      ? el("div", { class: "dos-price-chart-box" }, priceCanvas)
      : el("p", { class: "muted", style: "padding:12px 0" }, "No historical price bars available yet."),
    hasVol ? el("div", { class: "dos-vol-chart-box" }, volCanvas) : null,
    rangeNode,
    keyGrid
  );

  if (sub.length && typeof Chart !== "undefined") {
    const th = theme();
    const isUp = (chgPct ?? 0) >= 0;
    const lineCol = isUp ? th.pos : th.neg;
    const datasets = [
      {
        label: d.symbol,
        data: sub.map((b) => b.close),
        borderColor: lineCol,
        backgroundColor: lineCol + "22",
        fill: true,
        borderWidth: 2,
        pointRadius: 0,
        tension: 0.12,
      },
    ];
    if (showSma50) {
      datasets.push({
        label: "50d SMA",
        data: sub.map((b) => b.sma50),
        borderColor: "#f59e0b",
        borderWidth: 1.4,
        pointRadius: 0,
      });
    }
    if (showSma200) {
      datasets.push({
        label: "200d SMA",
        data: sub.map((b) => b.sma200),
        borderColor: th.faint,
        borderDash: [4, 4],
        borderWidth: 1.4,
        pointRadius: 0,
      });
    }
    charts.push(
      new Chart(priceCanvas.getContext("2d"), {
        type: "line",
        data: { labels: sub.map((b) => b.date), datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          interaction: { mode: "index", intersect: false },
          plugins: { legend: { labels: { color: th.text, boxWidth: 11 } } },
          scales: {
            x: { ticks: { display: !hasVol ? true : false, color: th.faint, maxTicksLimit: 8 }, grid: { display: false } },
            y: { ticks: { color: th.faint, callback: (v) => `$${fmtNum(v, 0)}` }, grid: { color: th.grid } },
          },
        },
      })
    );

    if (hasVol) {
      const volColors = sub.map((b, i) => {
        const prev = i > 0 ? sub[i - 1].close : b.open;
        return (b.close || 0) >= (prev || 0) ? th.pos + "99" : th.neg + "99";
      });
      charts.push(
        new Chart(volCanvas.getContext("2d"), {
          type: "bar",
          data: {
            labels: sub.map((b) => b.date),
            datasets: [{ label: "Volume", data: sub.map((b) => b.volume), backgroundColor: volColors }],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
              x: { ticks: { color: th.faint, maxTicksLimit: 8 }, grid: { display: false } },
              y: { ticks: { color: th.faint, callback: (v) => fmtCompact(v) }, grid: { color: th.grid } },
            },
          },
        })
      );
    }
  }
  return card;
}

function buildScoringSummaryCard(d) {
  const audit = d.primary_audit || {};
  const models = d.scoring_models || [];
  const mainScore = audit.composite_score ?? models[0]?.score ?? 0;

  const isReportScored = d.scoring_source === "report_metrics";
  const subTxt = isReportScored
    ? `Scored on available report metrics vs. ${audit.scored_count || models[0]?.scored_count || 0} tracked equities`
    : `${audit.model_name || "Weighted Ranking"} · cross-sectional rank across tracked equities`;

  return el(
    "div",
    { class: "panel dos-card dos-tint-green" },
    sectionHead(
      "🎯",
      "green",
      "Scoring Model",
      subTxt,
      el(
        "button",
        {
          type: "button",
          class: "btn btn-secondary btn-sm",
          onclick: () => {
            activeTab = "scoring";
            syncTabBar();
            renderActiveTab();
          },
        },
        "See All 9 Models →"
      )
    ),
    el(
      "div",
      { class: "dos-scoring-grid" },
      el(
        "div",
        { class: "dos-ring-box" },
        scoreRingSvg(mainScore),
        el(
          "div",
          {},
          el("div", { class: "dos-rank-big num" }, audit.rank ? `Rank #${audit.rank} of ${audit.scored_count}` : "Ranked"),
          el("p", { class: "muted", style: "margin:4px 0 0;font-size:12.5px" }, `${audit.model_name || "Weighted Ranking"} · Snapshot ${d.snapshot_date || "latest"}`)
        )
      ),
      el(
        "div",
        { class: "dos-mini-models" },
        ...models.slice(0, 9).map((sm) =>
          el(
            "button",
            {
              type: "button",
              class: "dos-mini-model-tile",
              onclick: () => {
                activeTab = "scoring";
                syncTabBar();
                renderActiveTab();
              },
            },
            el("span", { class: "dos-mm-name" }, sm.name),
            el("span", { class: "dos-mm-val num" }, `${fmtNum(sm.score, 0)} (#${sm.rank})`)
          )
        )
      )
    )
  );
}

function buildReturnsComparedCard(d) {
  const rows = d.returns_compared || [];
  const oneYr = rows.find((r) => r.horizon === "1Y");
  const canvas = el("canvas");
  const tbl = el(
    "table",
    { class: "peers" },
    el("thead", {}, el("tr", {}, el("th", {}, "Horizon"), el("th", {}, d.symbol), el("th", {}, "SPY"), el("th", {}, "Spread"))),
    el(
      "tbody",
      {},
      ...rows.map((r) =>
        el(
          "tr",
          {},
          el("td", {}, r.horizon),
          el("td", { class: `num ${signCls(r.stock_pct)}` }, fmtPct(r.stock_pct)),
          el("td", { class: `num ${signCls(r.spy_pct)}` }, fmtPct(r.spy_pct)),
          el("td", { class: `num ${signCls(r.spread_pts)}` }, r.spread_pts != null ? `${r.spread_pts > 0 ? "+" : ""}${fmtNum(r.spread_pts, 1)} pts` : "—")
        )
      )
    )
  );

  const card = el(
    "div",
    { class: "panel dos-card dos-tint-amber" },
    sectionHead(
      "📊",
      "amber",
      "Returns Compared",
      "Total adjusted returns vs. S&P 500 (SPY)",
      oneYr ? el("span", { class: "chip num" }, `1Y ${fmtPct(oneYr.stock_pct)} vs ${fmtPct(oneYr.spy_pct)}`) : null
    ),
    el(
      "div",
      { class: "grid-2" },
      el("div", { style: "position:relative;height:240px" }, canvas),
      el("div", { style: "overflow-x:auto" }, tbl)
    )
  );

  if (rows.length && typeof Chart !== "undefined") {
    const th = theme();
    charts.push(
      new Chart(canvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: rows.map((r) => r.horizon),
          datasets: [
            { label: d.symbol, data: rows.map((r) => r.stock_pct), backgroundColor: "#047857" },
            { label: "SPY", data: rows.map((r) => r.spy_pct), backgroundColor: "#d97706" },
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
      })
    );
  }
  return card;
}

function kvRow(label, value, badgeText = null, badgeTone = "") {
  return el(
    "div",
    { class: "rc-row" },
    el("span", { class: "lbl" }, label),
    el(
      "span",
      { style: "display:inline-flex;align-items:center;gap:6px" },
      badgeText ? el("span", { class: `rec-badge ${badgeTone}` }, badgeText) : null,
      el("strong", { class: "num" }, value)
    )
  );
}

function buildDividendsCard(m) {
  return el(
    "div",
    { class: "panel" },
    sectionHead("💵", "magenta", "Dividends", "Yield, payout safety & FCF cover", el("span", { class: "chip num" }, `Yield ${fmtPctDec(m.dividend_yield)}`)),
    kvRow("Dividend yield (TTM)", fmtPctDec(m.dividend_yield, 2)),
    kvRow("Payout ratio", fmtPctDec(m.payout_ratio, 1)),
    kvRow("Free cash flow yield", fmtPctDec(m.fcf_yield, 2)),
    kvRow("Shareholder yield", fmtPctDec(m.shareholder_yield, 2))
  );
}

function formatNewsDate(published) {
  if (!published) return "";
  const rel = timeAgo(published);
  if (rel) return rel;
  const parsed = new Date(published);
  if (!Number.isNaN(parsed.getTime())) {
    return parsed.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }
  return published;
}

function buildLatestNewsCard(d) {
  const items = (d.news || []).slice(0, 3);
  return el(
    "div",
    { class: "panel" },
    sectionHead(
      "📰",
      "blue",
      "Latest News",
      `${(d.news || []).length} headlines available`,
      el(
        "button",
        {
          type: "button",
          class: "btn btn-ghost btn-sm",
          onclick: () => {
            activeTab = "news";
            syncTabBar();
            renderActiveTab();
          },
        },
        "See all news →"
      )
    ),
    items.length
      ? el(
          "div",
          { class: "dos-news-list" },
          ...items.map((n) => {
            const tag = n.link ? "a" : "div";
            const attrs = n.link
              ? { href: n.link, target: "_blank", rel: "noopener noreferrer", class: "dos-news-item" }
              : { class: "dos-news-item" };
            const when = formatNewsDate(n.published);
            return el(
              tag,
              attrs,
              el("div", { class: "dos-news-title" }, n.title),
              el(
                "div",
                { class: "dos-news-meta" },
                el(
                  "span",
                  { class: "dos-news-meta-left" },
                  n.source ? el("span", { class: "dos-news-source" }, n.source) : null,
                  when ? el("span", { class: "muted" }, when) : null
                ),
                n.link ? el("span", { class: "dos-news-ext" }, "↗") : null
              )
            );
          })
        )
      : el("p", { class: "muted" }, "No live headlines fetched. Click the News tab to view headlines.")
  );
}

function buildEtfHoldingsCard(d) {
  const allHoldings = (d.etf_all_holdings && d.etf_all_holdings.length)
    ? d.etf_all_holdings
    : (d.etf_holdings && d.etf_holdings.length)
      ? d.etf_holdings
      : ((d.chart_data?.etf_profile?.top_holdings || []).map((h) => {
          const hp = h["Holding Percent"];
          const wp = h.weight_pct;
          const w = typeof hp === "number" ? Number((Math.abs(hp) <= 1 ? hp * 100 : hp).toFixed(2))
            : (typeof wp === "number" ? Number(wp.toFixed(2)) : null);
          return { symbol: h.Symbol || h.symbol || "", name: h.Name || h.name || "", weight_pct: w };
        }).filter((h) => h.symbol || h.name));

  const holdings = allHoldings.slice(0, 10);
  const weights = holdings.map((h) => h.weight_pct).filter((w) => typeof w === "number" && w > 0);
  const totalWeight = weights.reduce((a, b) => a + b, 0);
  const maxWeight = Math.max(...weights, 1);

  const badge = holdings.length
    ? el(
        "div",
        { style: "display:flex;align-items:center;gap:8px;flex-wrap:wrap" },
        el(
          "span",
          { class: "chip num" },
          totalWeight > 0
            ? `Top ${holdings.length}${allHoldings.length > holdings.length ? ` of ${allHoldings.length}` : ""} · ${totalWeight.toFixed(1)}% of fund`
            : `Top ${holdings.length}`
        ),
        allHoldings.length > holdings.length || allHoldings.length > 0
          ? el(
              "button",
              {
                type: "button",
                class: "btn btn-ghost btn-sm",
                onclick: () => {
                  activeTab = "holdings";
                  syncTabBar();
                  renderActiveTab();
                },
              },
              `View all ${allHoldings.length} holdings →`
            )
          : null
      )
    : null;

  if (!holdings.length) {
    return el(
      "div",
      { class: "panel dos-card" },
      sectionHead("🧺", "blue", "Top Holdings", "Constituents & portfolio concentration"),
      el("p", { class: "muted" }, "Top holdings data was not reported by the market-data provider for this ETF.")
    );
  }

  return el(
    "div",
    { class: "panel dos-card" },
    sectionHead("🧺", "blue", "Top Holdings", "Largest underlying positions & portfolio weight", badge),
    el(
      "div",
      { style: "overflow-x:auto" },
      el(
        "table",
        { class: "peers" },
        el(
          "thead",
          {},
          el("tr", {}, el("th", {}, "#"), el("th", {}, "Symbol"), el("th", {}, "Holding"), el("th", {}, "Weight"))
        ),
        el(
          "tbody",
          {},
          ...holdings.map((h, idx) => {
            const sym = String(h.symbol || "").trim();
            const navigable = /^[A-Z][A-Z0-9.-]{0,9}$/.test(sym);
            const pctW = typeof h.weight_pct === "number" && h.weight_pct > 0
              ? Math.max(4, Math.min(100, (h.weight_pct / maxWeight) * 100))
              : 0;
            const symCell = navigable
              ? el("a", { href: `#/report/${encodeURIComponent(sym)}`, class: "wl-sym", style: "text-decoration:none" }, sym)
              : el("strong", { class: "wl-sym" }, sym || "—");
            const weightCell = typeof h.weight_pct === "number"
              ? el(
                  "div",
                  { class: "dos-minibar-cell" },
                  el("div", { class: "dos-minibar-track" }, el("div", { class: "dos-minibar-fill", style: `width:${pctW.toFixed(0)}%` })),
                  el("span", { class: "num" }, `${h.weight_pct.toFixed(2)}%`)
                )
              : el("span", { class: "muted" }, "—");
            return el(
              "tr",
              navigable ? { class: "clickable", onclick: () => navigate(`#/report/${encodeURIComponent(sym)}`) } : {},
              el("td", { class: "num muted" }, String(idx + 1)),
              el("td", {}, symCell),
              el("td", {}, h.name || "—"),
              el("td", {}, weightCell)
            );
          })
        )
      )
    )
  );
}

function renderHoldingsTab(host, d) {
  const allHoldings = (d.etf_all_holdings && d.etf_all_holdings.length)
    ? d.etf_all_holdings
    : (d.etf_holdings || []);
  const srcLabel = d.etf_holdings_source === "sec_nport" ? "SEC Form N-PORT" : (d.etf_holdings_source || "Market Data");
  const subParts = [`${allHoldings.length} positions`, d.etf_holdings_as_of ? `As of ${d.etf_holdings_as_of}` : "", srcLabel].filter(Boolean);

  if (!allHoldings.length) {
    host.append(
      el(
        "div",
        { class: "panel dos-card" },
        sectionHead("🧺", "blue", `${d.symbol} Full Holdings Schedule`, "Complete underlying constituents"),
        el("p", { class: "muted" }, "Full holdings data is not available for this ETF yet.")
      )
    );
    return;
  }

  let searchTerm = "";
  let catFilter = "ALL";
  const categories = ["ALL", ...new Set(allHoldings.map((h) => h.asset_category).filter(Boolean))];
  const maxWeight = Math.max(...allHoldings.map((h) => Number(h.weight_pct || 0)), 1);

  const searchInput = el("input", {
    type: "search",
    class: "filter-input",
    placeholder: "Filter by ticker, company, or CUSIP…",
    style: "max-width:300px",
  });
  const pillsBar = el("div", { class: "quick-pills" });
  const tbody = el("tbody", {});
  const countBadge = el("span", { class: "chip num" }, "");

  const renderRows = () => {
    const q = searchTerm.trim().toLowerCase();
    const filtered = allHoldings.filter((h) => {
      if (catFilter !== "ALL" && h.asset_category !== catFilter) return false;
      if (!q) return true;
      return (
        String(h.symbol || "").toLowerCase().includes(q) ||
        String(h.name || "").toLowerCase().includes(q) ||
        String(h.cusip || "").toLowerCase().includes(q)
      );
    });
    const sumW = filtered.reduce((acc, h) => acc + (typeof h.weight_pct === "number" ? h.weight_pct : 0), 0);
    countBadge.textContent = `${filtered.length} of ${allHoldings.length} · ${sumW.toFixed(1)}% weight`;

    tbody.innerHTML = "";
    for (let i = 0; i < filtered.length; i += 1) {
      const h = filtered[i];
      const sym = String(h.symbol || "").trim();
      const navigable = /^[A-Z][A-Z0-9.-]{0,9}$/.test(sym);
      const pctW = typeof h.weight_pct === "number" && h.weight_pct > 0
        ? Math.max(3, Math.min(100, (h.weight_pct / maxWeight) * 100))
        : 0;
      const symCell = navigable
        ? el("a", { href: `#/report/${encodeURIComponent(sym)}`, class: "wl-sym", style: "text-decoration:none" }, sym)
        : el("strong", { class: "wl-sym" }, sym || "—");
      const weightCell = typeof h.weight_pct === "number"
        ? el(
            "div",
            { class: "dos-minibar-cell" },
            el("div", { class: "dos-minibar-track" }, el("div", { class: "dos-minibar-fill", style: `width:${pctW.toFixed(0)}%` })),
            el("span", { class: "num" }, `${h.weight_pct.toFixed(2)}%`)
          )
        : el("span", { class: "muted" }, "—");
      tbody.append(
        el(
          "tr",
          navigable ? { class: "clickable", onclick: () => navigate(`#/report/${encodeURIComponent(sym)}`) } : {},
          el("td", { class: "num muted" }, String(i + 1)),
          el("td", {}, symCell),
          el("td", {}, h.name || "—"),
          el("td", { class: "muted" }, h.asset_category || "—"),
          el("td", {}, weightCell),
          el("td", { class: "num" }, typeof h.value_usd === "number" ? fmtMoney(h.value_usd) : "—")
        )
      );
    }
  };

  const renderPills = () => {
    pillsBar.innerHTML = "";
    for (const c of categories) {
      pillsBar.append(
        el(
          "button",
          {
            type: "button",
            class: `pill-btn ${catFilter === c ? "is-active" : ""}`,
            onclick: () => {
              catFilter = c;
              renderPills();
              renderRows();
            },
          },
          c === "ALL" ? "All assets" : c
        )
      );
    }
  };

  searchInput.addEventListener("input", () => {
    searchTerm = searchInput.value || "";
    renderRows();
  });

  const exportBtn = el(
    "button",
    {
      type: "button",
      class: "btn btn-secondary btn-sm",
      onclick: () => {
        exportTableCsv(
          `${d.symbol}_holdings.csv`,
          ["Rank", "Symbol", "Holding", "Category", "CUSIP", "Weight (%)", "Market Value (USD)"],
          allHoldings.map((h, i) => [
            i + 1,
            h.symbol || "",
            h.name || "",
            h.asset_category || "",
            h.cusip || "",
            h.weight_pct ?? "",
            h.value_usd ?? "",
          ])
        );
      },
    },
    "Export CSV"
  );

  renderPills();
  renderRows();

  host.append(
    el(
      "div",
      { class: "panel dos-card" },
      sectionHead(
        "🧺",
        "blue",
        `${d.symbol} Full Holdings Schedule`,
        subParts.join(" · "),
        el("div", { style: "display:flex;align-items:center;gap:8px;flex-wrap:wrap" }, countBadge, exportBtn)
      ),
      el(
        "div",
        { style: "display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:14px" },
        searchInput,
        categories.length > 2 ? pillsBar : null
      ),
      el(
        "div",
        { style: "overflow-x:auto" },
        el(
          "table",
          { class: "peers" },
          el(
            "thead",
            {},
            el(
              "tr",
              {},
              el("th", {}, "#"),
              el("th", {}, "Symbol"),
              el("th", {}, "Holding"),
              el("th", {}, "Category"),
              el("th", {}, "Weight"),
              el("th", {}, "Market Value")
            )
          ),
          tbody
        )
      )
    )
  );
}

function buildPeersCard(d) {
  const peers = d.peers || [];
  const maxMcap = Math.max(...peers.map((p) => Number(p.market_cap || 0)), 1);
  return el(
    "div",
    { class: "panel dos-card" },
    sectionHead(
      "👥",
      "magenta",
      "Peers & Similar Companies",
      `Closest equities in SIC ${d.sic || sicToSector(d.sic)}`,
      el(
        "button",
        {
          type: "button",
          class: "btn btn-secondary btn-sm",
          onclick: () => {
            if (d.sic) sessionStorage.setItem("pending_peer_sic", d.sic);
            navigate("#/screener");
          },
        },
        `Compare all ${peers.length} in Screener →`
      )
    ),
    el(
      "div",
      { style: "overflow-x:auto" },
      el(
        "table",
        { class: "peers" },
        el(
          "thead",
          {},
          el("tr", {}, el("th", {}, "Company"), el("th", {}, "Market Cap"), el("th", {}, "P/E"), el("th", {}, "Rev Growth"), el("th", {}, "1Y Return"), el("th", {}, "Div Yield"))
        ),
        el(
          "tbody",
          {},
          ...peers.map((p) => {
            const pctW = Math.max(4, Math.min(100, (Number(p.market_cap || 0) / maxMcap) * 100));
            return el(
              "tr",
              {
                class: `clickable ${p.is_target ? "dos-peer-target" : ""}`,
                onclick: () => {
                  if (!p.is_target) navigate(`#/report/${encodeURIComponent(p.ticker)}`);
                },
              },
              el(
                "td",
                {},
                el("strong", { class: "wl-sym" }, p.ticker),
                p.is_target ? el("span", { class: "rec-badge badge-buy", style: "margin-left:6px" }, "This stock") : null,
                el("div", { class: "muted home-sub-name" }, p.name)
              ),
              el(
                "td",
                {},
                el(
                  "div",
                  { class: "dos-minibar-cell" },
                  el("div", { class: "dos-minibar-track" }, el("div", { class: "dos-minibar-fill", style: `width:${pctW.toFixed(0)}%` })),
                  el("span", { class: "num" }, fmtMoney(p.market_cap))
                )
              ),
              el("td", { class: "num" }, fmtNum(p.pe_ratio, 1) + (p.pe_ratio != null ? "×" : "")),
              el("td", { class: `num ${signCls(p.revenue_growth_1y)}` }, fmtPctDec(p.revenue_growth_1y, 1)),
              el("td", { class: `num ${signCls(p.return_12m)}` }, fmtPctDec(p.return_12m, 1)),
              el("td", { class: "num" }, fmtPctDec(p.dividend_yield, 2))
            );
          })
        )
      )
    )
  );
}

function buildFundamentalsCard(m) {
  return el(
    "div",
    { class: "panel" },
    sectionHead("📐", "purple", "Valuation & Fundamentals", "TTM valuation, profitability & growth", el("span", { class: "chip num" }, `P/E ${fmtNum(m.pe_ratio, 1)}× · ROIC ${fmtPctDec(m.roic)}`)),
    el("div", { class: "dos-group-sub" }, "Valuation"),
    kvRow("P/E (TTM)", m.pe_ratio != null ? `${fmtNum(m.pe_ratio, 1)}×` : "—"),
    kvRow("EV / EBITDA", m.ev_to_ebitda != null ? `${fmtNum(m.ev_to_ebitda, 1)}×` : "—"),
    kvRow("Price / Book", m.pb_ratio != null ? `${fmtNum(m.pb_ratio, 1)}×` : "—"),
    kvRow("Price / Sales", m.ps_ratio != null ? `${fmtNum(m.ps_ratio, 1)}×` : "—"),
    kvRow("FCF Yield", fmtPctDec(m.fcf_yield, 2)),
    el("div", { class: "dos-group-sub" }, "Profitability"),
    kvRow("Return on Equity (ROE)", fmtPctDec(m.roe, 1)),
    kvRow("Return on Invested Capital (ROIC)", fmtPctDec(m.roic, 1)),
    kvRow("Gross Margin", fmtPctDec(m.gross_margin, 1)),
    kvRow("Operating Margin", fmtPctDec(m.operating_margin, 1)),
    el("div", { class: "dos-group-sub" }, "Growth"),
    kvRow("Revenue Growth (1Y)", fmtPctDec(m.revenue_growth_1y, 1)),
    kvRow("Operating Income Growth (1Y)", fmtPctDec(m.operating_income_growth_1y, 1))
  );
}

function buildRiskAndTrendCard(m) {
  const f = m.piotroski_f;
  const z = m.altman_z;
  const bm = m.beneish_m;

  const techGroups = [
    ["Trend", [["Price vs 50d SMA", fmtPctDec(m.price_to_sma50, 1)], ["Price vs 200d SMA", fmtPctDec(m.price_to_sma200, 1)]]],
    ["Momentum", [["1M Return", fmtPctDec(m.return_1m, 1)], ["3M Return", fmtPctDec(m.return_3m, 1)], ["6M Return", fmtPctDec(m.return_6m, 1)], ["12M Return", fmtPctDec(m.return_12m, 1)]]],
    ["Position in Range", [["From 52w High", fmtPctDec(m.pct_from_52w_high, 1)], ["From 52w Low", fmtPctDec(m.pct_from_52w_low, 1)]]],
    ["Volatility", [["Volatility (60d)", fmtPctDec(m.volatility_60d, 1)], ["Volatility (1Y)", fmtPctDec(m.volatility_1y, 1)]]],
  ];

  const acc = el("div", { class: "dos-accordions" });
  techGroups.forEach(([title, rows], idx) => {
    const body = el("div", { class: idx === 0 ? "" : "hidden" }, ...rows.map(([k, v]) => kvRow(k, v)));
    const toggle = el("button", {
      type: "button",
      class: "btn btn-ghost btn-xs",
      onclick: () => {
        const hidden = body.classList.toggle("hidden");
        toggle.textContent = hidden ? "Show" : "Hide";
      },
    }, idx === 0 ? "Hide" : "Show");
    acc.append(
      el(
        "div",
        { class: "dos-acc-item" },
        el("div", { class: "dos-acc-head" }, el("strong", { style: "font-size:13px" }, title), toggle),
        body
      )
    );
  });

  return el(
    "div",
    { class: "panel" },
    sectionHead("🛡️", "teal", "Risk & Technical Trend", "Accounting forensics, leverage & technical readings", f != null ? el("span", { class: "chip num" }, `F-Score ${f}/9`) : null),
    f != null ? kvRow("Piotroski F-Score", `${f}/9`, f >= 7 ? "Strong" : f <= 3 ? "Weak" : "Mid", f >= 7 ? "badge-buy" : f <= 3 ? "badge-sell" : "badge-neutral") : null,
    z != null ? kvRow("Altman Z-Score", fmtNum(z, 2), z > 2.99 ? "Safe zone" : z < 1.81 ? "Distress" : "Grey", z > 2.99 ? "badge-buy" : z < 1.81 ? "badge-sell" : "badge-neutral") : null,
    bm != null ? kvRow("Beneish M-Score", fmtNum(bm, 2), bm > -1.78 ? "Flagged" : "No red flag", bm > -1.78 ? "badge-sell" : "badge-buy") : null,
    kvRow("Debt / Equity", m.debt_to_equity != null ? `${fmtNum(m.debt_to_equity, 2)}×` : "—"),
    kvRow("Current Ratio", m.current_ratio != null ? `${fmtNum(m.current_ratio, 2)}×` : "—"),
    kvRow("Interest Coverage", m.interest_coverage != null ? `${fmtNum(m.interest_coverage, 1)}×` : "—"),
    el("div", { class: "dos-group-sub", style: "margin-top:14px" }, "Technical Trend"),
    acc
  );
}

/* ── TAB 2: News ─────────────────────────────────────────────────────────── */

function renderNewsTab(host, d) {
  const items = d.news || [];
  const filterIn = el("input", {
    type: "search",
    class: "filter-input dos-news-search",
    placeholder: "Filter headlines or sources…",
  });
  let selectedSource = "";
  const chipsBar = el("div", { class: "quick-pills dos-news-sources" });
  const list = el("div", { class: "dos-news-list" });

  // Count top publishers so quick-filter pills keep clean alignment
  const srcCounts = new Map();
  for (const n of items) {
    if (n.source) srcCounts.set(n.source, (srcCounts.get(n.source) || 0) + 1);
  }
  const topSources = [...srcCounts.entries()]
    .sort((a, b) => b[1] - a[1])
    .slice(0, 6)
    .map(([s]) => s);

  const renderChips = () => {
    chipsBar.innerHTML = "";
    if (!topSources.length) return;
    chipsBar.append(
      el(
        "button",
        {
          type: "button",
          class: `pill-btn ${selectedSource === "" ? "is-active" : ""}`,
          onclick: () => {
            selectedSource = "";
            renderChips();
            draw();
          },
        },
        `All (${items.length})`
      ),
      ...topSources.map((src) =>
        el(
          "button",
          {
            type: "button",
            class: `pill-btn ${selectedSource === src ? "is-active" : ""}`,
            onclick: () => {
              selectedSource = selectedSource === src ? "" : src;
              renderChips();
              draw();
            },
          },
          `${src} (${srcCounts.get(src)})`
        )
      )
    );
  };

  const draw = () => {
    const q = filterIn.value.trim().toLowerCase();
    const filtered = items.filter((n) => {
      if (selectedSource && n.source !== selectedSource) return false;
      if (!q) return true;
      return (
        (n.title || "").toLowerCase().includes(q) ||
        (n.source || "").toLowerCase().includes(q) ||
        (n.summary || "").toLowerCase().includes(q)
      );
    });
    list.innerHTML = "";
    if (!filtered.length) {
      list.append(el("div", { class: "empty-state" }, "No matching news articles found."));
      return;
    }
    for (const n of filtered) {
      const tag = n.link ? "a" : "div";
      const attrs = n.link
        ? { href: n.link, target: "_blank", rel: "noopener noreferrer", class: "dos-news-card" }
        : { class: "dos-news-card" };
      const when = formatNewsDate(n.published);
      list.append(
        el(
          tag,
          attrs,
          el(
            "div",
            { class: "dos-news-meta" },
            el(
              "span",
              { class: "dos-news-meta-left" },
              n.source ? el("span", { class: "dos-news-source" }, n.source) : null,
              when ? el("span", { class: "muted" }, when) : null
            ),
            n.link ? el("span", { class: "dos-news-ext" }, "Read article ↗") : null
          ),
          el("div", { class: "dos-news-title" }, n.title),
          n.summary ? el("p", { class: "dos-news-summary" }, n.summary) : null
        )
      );
    }
  };
  filterIn.oninput = draw;
  renderChips();
  draw();

  host.append(
    el(
      "div",
      { class: "panel" },
      sectionHead("📰", "blue", `${d.symbol} News Feed`, `${items.length} recent headlines from free RSS feeds`, filterIn),
      topSources.length ? chipsBar : null,
      list
    )
  );
}

/* ── TAB 3: Scoring (All 9 Models + Audit + Factor Radar) ────────────────── */

function renderScoringTab(host, d) {
  const models = d.scoring_models || [];
  const audit = d.primary_audit;

  if (!models.length && !audit) {
    host.append(el("div", { class: "empty-state" }, `${d.symbol} is not in the current quant scoring snapshot.`));
    return;
  }

  const totalCount = models[0]?.scored_count || audit?.scored_count || 0;
  const subTxt =
    d.scoring_source === "report_metrics"
      ? `Scored on available report metrics vs. ${totalCount} tracked equities`
      : `Cross-sectional score (0–100) and rank across ${totalCount} equities`;

  host.append(
    el(
      "div",
      { class: "panel dos-card" },
      sectionHead(
        "🎯",
        "green",
        `All 9 Scoring Models for ${d.symbol}`,
        subTxt,
        el(
          "button",
          {
            type: "button",
            class: "btn btn-primary btn-sm",
            onclick: () => {
              sessionStorage.setItem("pending_backtest_handoff", JSON.stringify({ name: "Weighted Ranking", preset_id: "weighted_ranking" }));
              navigate("#/backtest");
            },
          },
          "Backtest Models →"
        )
      ),
      el(
        "div",
        { class: "dos-9models-grid" },
        ...models.map((sm) =>
          el(
            "div",
            { class: "dos-9model-card" },
            el("div", { class: "dos-mm-name" }, sm.name),
            el("div", { style: "margin:8px 0" }, scoreMeter(sm.score)),
            el("div", { class: "muted num", style: "font-size:12px" }, `Rank #${sm.rank} / ${sm.scored_count}`)
          )
        )
      )
    )
  );

  if (audit && (audit.breakdown || []).length) {
    const radarCanvas = el("canvas");
    const tbl = el(
      "table",
      { class: "peers" },
      el("thead", {}, el("tr", {}, el("th", {}, "Factor"), el("th", {}, "Raw"), el("th", {}, "Percentile"), el("th", {}, "Weight"), el("th", {}, "Points"))),
      el(
        "tbody",
        {},
        ...audit.breakdown.map((b) =>
          el(
            "tr",
            { title: b.formula || "" },
            el("td", {}, el("strong", {}, b.label)),
            el("td", { class: "num" }, b.raw_value != null ? fmtNum(b.raw_value, 3) : "—"),
            el("td", {}, scoreMeter(b.normalized_score)),
            el("td", { class: "num" }, `${(b.effective_weight * 100).toFixed(1)}%`),
            el("td", { class: "num" }, fmtNum(b.weighted_points, 2))
          )
        )
      )
    );
    host.append(
      el(
        "div",
        { class: "grid-2", style: "margin-top:14px" },
        el("div", { class: "panel" }, el("h3", {}, "Factor Profile Radar"), el("div", { style: "position:relative;height:300px;margin-top:10px" }, radarCanvas)),
        el("div", { class: "panel" }, el("h3", {}, `${audit.model_name} Breakdown`), el("div", { style: "overflow-x:auto;margin-top:10px" }, tbl))
      )
    );
    if (typeof Chart !== "undefined") {
      const th = theme();
      charts.push(
        new Chart(radarCanvas.getContext("2d"), {
          type: "radar",
          data: {
            labels: audit.breakdown.map((b) => b.label.slice(0, 18)),
            datasets: [
              { label: d.symbol, data: audit.breakdown.map((b) => b.normalized_score ?? 50), borderColor: th.accent, backgroundColor: th.accent + "28", borderWidth: 2 },
              { label: "Median (50)", data: audit.breakdown.map(() => 50), borderColor: th.faint, borderDash: [4, 4], backgroundColor: "transparent", borderWidth: 1, pointRadius: 0 },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: { r: { min: 0, max: 100, ticks: { stepSize: 25, color: th.faint, backdropColor: "transparent" }, grid: { color: th.grid }, pointLabels: { color: th.text, font: { size: 11 } } } },
            plugins: { legend: { labels: { color: th.text } } },
          },
        })
      );
    }
  }
}

/* ── TAB 4: Insiders & Congress ──────────────────────────────────────────── */

function renderInsidersTab(host, d) {
  const ins = d.insiders || { summary: {}, trades: [] };
  const sum = ins.summary || {};
  const trades = ins.trades || [];
  const congress = d.congress || [];

  host.append(
    el(
      "div",
      { class: "tiles" },
      el("div", { class: "tile" }, el("div", { class: "k" }, "Net Insider Buying (90d)"), el("div", { class: `v num ${signCls(sum.net_90d_usd)}` }, fmtMoney(sum.net_90d_usd))),
      el("div", { class: "tile" }, el("div", { class: "k" }, "% of Market Cap (90d)"), el("div", { class: "v num" }, sum.net_90d_pct_mcap != null ? `${fmtNum(sum.net_90d_pct_mcap, 3)}%` : "—")),
      el("div", { class: "tile" }, el("div", { class: "k" }, "Distinct Buyers (90d)"), el("div", { class: "v num" }, String(sum.buyers_90d || 0))),
      el("div", { class: "tile" }, el("div", { class: "k" }, "Congress Trades (Synced)"), el("div", { class: "v num" }, String(congress.length)))
    )
  );

  // Diverging monthly bought/sold chart
  const flow = sum.monthly_flow || [];
  if (flow.length && typeof Chart !== "undefined") {
    const flowCanvas = el("canvas");
    host.append(
      el(
        "div",
        { class: "panel", style: "margin-top:14px" },
        sectionHead("🧾", "blue", "Dollars Bought & Sold by Month", "Open-market Form 4 purchases (+) vs sales (−)"),
        el("div", { style: "position:relative;height:220px" }, flowCanvas)
      )
    );
    const th = theme();
    charts.push(
      new Chart(flowCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: flow.map((f) => f.month),
          datasets: [
            { label: "Bought ($)", data: flow.map((f) => f.bought), backgroundColor: th.pos },
            { label: "Sold ($)", data: flow.map((f) => -f.sold), backgroundColor: th.neg },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: th.text } } },
          scales: {
            x: { stacked: true, ticks: { color: th.faint }, grid: { color: th.grid } },
            y: { stacked: true, ticks: { color: th.faint, callback: (v) => fmtMoney(v) }, grid: { color: th.grid } },
          },
        },
      })
    );
  }

  // Form 4 table
  const tbody = el("tbody");
  const thead = el("thead", {}, el("tr", {}, el("th", {}, "Date"), el("th", {}, "Insider"), el("th", {}, "Role"), el("th", {}, "Code"), el("th", {}, "Shares"), el("th", {}, "Value"), el("th", {}, "Filing")));
  makeSortable(thead, tbody, trades, (r) => {
    const cls = r.tx_code === "P" ? "badge-buy" : r.tx_code === "S" ? "badge-sell" : "badge-neutral";
    return el(
      "tr",
      {},
      el("td", { class: "num" }, r.tx_date),
      el("td", {}, r.insider_name),
      el("td", {}, r.role_bucket),
      el("td", {}, el("span", { class: `rec-badge ${cls}` }, r.tx_code)),
      el("td", { class: "num" }, fmtNum(r.shares, 0)),
      el("td", { class: "num" }, r.usd_value != null ? fmtMoney(r.usd_value) : "—"),
      el("td", {}, r.edgar_url ? el("a", { href: r.edgar_url, target: "_blank", rel: "noopener" }, "SEC Form 4 ↗") : "—")
    );
  }, [(r) => r.tx_date, (r) => r.insider_name, (r) => r.role_bucket, (r) => r.tx_code, (r) => r.shares, (r) => r.usd_value, null]);

  host.append(
    el(
      "div",
      { class: "panel", style: "margin-top:14px" },
      el("div", { class: "panel-head" }, el("h3", {}, `Company Insider Filings (${trades.length})`)),
      trades.length ? el("div", { style: "overflow-x:auto" }, el("table", { class: "peers" }, thead, tbody)) : el("p", { class: "muted" }, "No Form 4 filings synced for this ticker yet.")
    )
  );
}

/* ── TAB 5: Institutions & 13F ───────────────────────────────────────────── */

function renderInstitutionsTab(host, d) {
  const inst = d.institutions || [];
  host.append(
    el(
      "div",
      { class: "panel" },
      el(
        "div",
        { class: "panel-toolbar" },
        sectionHead("🏛️", "indigo", "Super Investors (13F-HR)", `Tracked institutional managers holding ${d.symbol}`),
        el("a", { href: "#/disclosures", class: "btn btn-secondary btn-sm" }, "All Super Investors →")
      ),
      inst.length
        ? el(
            "div",
            { style: "overflow-x:auto;margin-top:10px" },
            el(
              "table",
              { class: "peers" },
              el("thead", {}, el("tr", {}, el("th", {}, "Manager"), el("th", {}, "Report Date"), el("th", {}, "Action"), el("th", {}, "Weight %"), el("th", {}, "Shares"), el("th", {}, "Value"), el("th", {}, "QoQ Δ"))),
              el(
                "tbody",
                {},
                ...inst.map((h) => {
                  const cls = h.action === "new" || h.action === "add" ? "badge-buy" : h.action === "trim" || h.action === "exit" ? "badge-sell" : "badge-neutral";
                  return el(
                    "tr",
                    {},
                    el("td", {}, el("strong", {}, h.manager_name)),
                    el("td", { class: "num" }, h.report_date),
                    el("td", {}, el("span", { class: `rec-badge ${cls}` }, String(h.action || "").toUpperCase())),
                    el("td", { class: "num" }, `${fmtNum(h.weight_pct, 2)}%`),
                    el("td", { class: "num" }, fmtNum(h.shares, 0)),
                    el("td", { class: "num" }, fmtMoney(h.value_usd)),
                    el("td", { class: `num ${signCls(h.qoq_share_change_pct)}` }, h.qoq_share_change_pct != null ? fmtPct(h.qoq_share_change_pct, 1) : "—")
                  );
                })
              )
            )
          )
        : el("p", { class: "muted", style: "margin-top:10px" }, `None of the tracked 13F super investors reported ${d.symbol} in their latest synced filing.`)
    )
  );
}

/* ── TAB 6: Earnings & Price Reactions ───────────────────────────────────── */

function renderEarningsTab(host, d) {
  const earn = d.earnings || {};
  if (!earn.available || !(earn.reports || []).length) {
    host.append(el("div", { class: "empty-state" }, "Earnings surprise history is currently unavailable for this symbol."));
    return;
  }

  const sum = earn.summary || {};
  const lat = earn.latest;
  const up = earn.upcoming;

  host.append(
    el(
      "div",
      { class: "tiles" },
      el("div", { class: "tile" }, el("div", { class: "k" }, "Latest EPS Surprise"), el("div", { class: `v num ${signCls(lat?.surprise_pct)}` }, lat?.surprise_pct != null ? fmtPct(lat.surprise_pct, 1) : "—")),
      el("div", { class: "tile" }, el("div", { class: "k" }, "Beat Estimate"), el("div", { class: "v num" }, `${sum.beat_count || 0} / ${sum.count || 0}`)),
      el("div", { class: "tile" }, el("div", { class: "k" }, "Typical Move"), el("div", { class: "v num" }, sum.typical_move_pct != null ? `±${fmtNum(sum.typical_move_pct, 1)}%` : "—")),
      el("div", { class: "tile" }, el("div", { class: "k" }, "Next Report"), el("div", { class: "v num" }, up?.date || "TBD"))
    )
  );

  const past = (earn.reports || []).filter((r) => r.eps_actual != null).slice(0, 16).reverse();
  const moveCanvas = el("canvas");
  const scatCanvas = el("canvas");
  const epsCanvas = el("canvas");

  host.append(
    el(
      "div",
      { class: "grid-2", style: "margin-top:14px" },
      el("div", { class: "panel" }, el("h3", {}, "Report-Day Price Move (%)"), el("div", { style: "position:relative;height:240px;margin-top:10px" }, moveCanvas)),
      el("div", { class: "panel" }, el("h3", {}, "EPS Surprise vs. Report-Day Move"), el("div", { style: "position:relative;height:240px;margin-top:10px" }, scatCanvas))
    ),
    el("div", { class: "panel", style: "margin-top:14px" }, el("h3", {}, "EPS Actual vs. Consensus Estimate"), el("div", { style: "position:relative;height:230px;margin-top:10px" }, epsCanvas))
  );

  if (typeof Chart !== "undefined" && past.length) {
    const th = theme();
    charts.push(
      new Chart(moveCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: past.map((r) => r.date),
          datasets: [{
            label: "Report-Day Move %",
            data: past.map((r) => r.report_day_move_pct),
            backgroundColor: past.map((r) => (r.report_day_move_pct || 0) >= 0 ? th.pos : th.neg),
          }],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: { x: { ticks: { color: th.faint }, grid: { color: th.grid } }, y: { ticks: { color: th.faint, callback: (v) => `${v}%` }, grid: { color: th.grid } } },
        },
      })
    );

    const pts = past.filter((r) => r.surprise_pct != null && r.report_day_move_pct != null).map((r) => ({ x: r.surprise_pct, y: r.report_day_move_pct, d: r.date }));
    charts.push(
      new Chart(scatCanvas.getContext("2d"), {
        type: "scatter",
        data: {
          datasets: [{
            label: "Reports",
            data: pts,
            backgroundColor: pts.map((p) => (p.y >= 0 ? th.pos : th.neg)),
            pointRadius: 5,
          }],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            x: { title: { display: true, text: "EPS Surprise %", color: th.faint }, ticks: { color: th.faint }, grid: { color: th.grid } },
            y: { title: { display: true, text: "Day Move %", color: th.faint }, ticks: { color: th.faint }, grid: { color: th.grid } },
          },
        },
      })
    );

    charts.push(
      new Chart(epsCanvas.getContext("2d"), {
        type: "line",
        data: {
          labels: past.map((r) => r.date),
          datasets: [
            { label: "Actual EPS", data: past.map((r) => r.eps_actual), borderColor: th.accent, backgroundColor: th.accent, borderWidth: 2, pointRadius: 4 },
            { label: "Estimate EPS", data: past.map((r) => r.eps_estimate), borderColor: th.faint, borderDash: [4, 4], borderWidth: 1.5, pointRadius: 3 },
          ],
        },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend: { labels: { color: th.text } } },
          scales: { x: { ticks: { color: th.faint }, grid: { color: th.grid } }, y: { ticks: { color: th.faint, callback: (v) => `$${v}` }, grid: { color: th.grid } } },
        },
      })
    );
  }

  // Report-by-report table
  host.append(
    el(
      "div",
      { class: "panel", style: "margin-top:14px" },
      el("h3", {}, "Report-by-Report Reactions"),
      el(
        "div",
        { style: "overflow-x:auto;margin-top:10px" },
        el(
          "table",
          { class: "peers" },
          el("thead", {}, el("tr", {}, el("th", {}, "Date"), el("th", {}, "Actual"), el("th", {}, "Est"), el("th", {}, "Surprise"), el("th", {}, "Open Gap"), el("th", {}, "Day Move"), el("th", {}, "Next 5d"), el("th", {}, "Next 20d"), el("th", {}, "Vol"))),
          el(
            "tbody",
            {},
            ...earn.reports.slice(0, 20).map((r) =>
              el(
                "tr",
                {},
                el("td", { class: "num" }, r.date),
                el("td", { class: "num" }, r.eps_actual != null ? `$${fmtNum(r.eps_actual, 2)}` : "—"),
                el("td", { class: "num" }, r.eps_estimate != null ? `$${fmtNum(r.eps_estimate, 2)}` : "—"),
                el("td", { class: `num ${signCls(r.surprise_pct)}` }, fmtPct(r.surprise_pct, 1)),
                el("td", { class: `num ${signCls(r.gap_open_pct)}` }, fmtPct(r.gap_open_pct, 1)),
                el("td", { class: `num ${signCls(r.report_day_move_pct)}` }, fmtPct(r.report_day_move_pct, 1)),
                el("td", { class: `num ${signCls(r.next_5d_pct)}` }, fmtPct(r.next_5d_pct, 1)),
                el("td", { class: `num ${signCls(r.next_20d_pct)}` }, fmtPct(r.next_20d_pct, 1)),
                el("td", { class: "num" }, r.volume_vs_normal != null ? `${fmtNum(r.volume_vs_normal, 1)}×` : "—")
              )
            )
          )
        )
      )
    )
  );
}

/* ── TABS 7, 8, 9: Multi-Year Statements + Pure-SVG Sankey ───────────────── */

function renderStatementTab(host, d, kind) {
  const stmts = d.statements || {};
  const rows =
    kind === "income"
      ? stmts.income_statement || []
      : kind === "cashflow"
      ? stmts.cash_flow || []
      : stmts.balance_sheet || [];

  if (!rows.length) {
    host.append(el("div", { class: "empty-state" }, "Multi-year SEC XBRL statement data is not yet available for this symbol."));
    return;
  }

  let selectedYear = rows[rows.length - 1].year;
  let tableMode = "amounts"; // "amounts" | "pct" | "change"

  const yrSelect = el(
    "select",
    {},
    ...rows.slice().reverse().map((r) => el("option", { value: String(r.year) }, `FY ${r.year}`))
  );
  yrSelect.value = String(selectedYear);

  const sankeyBox = el("div", { class: "dos-sankey-box" });
  const chartBoxA = el("canvas");
  const chartBoxB = el("canvas");
  const tableHost = el("div", { style: "overflow-x:auto;margin-top:12px" });

  const drawSankeyForYear = () => {
    const r = rows.find((x) => x.year === selectedYear) || rows[rows.length - 1];
    if (kind === "income") {
      const rev = r.revenue || 0;
      const gp = r.gross_profit ?? Math.max(0, rev - (r.cost_of_revenue || 0));
      renderSankey(sankeyBox, {
        leftTitle: "Top Line",
        rightTitle: "Costs & Earnings",
        hubLabel: `FY ${r.year} Revenue`,
        hubSub: fmtMoney(rev),
        baseValue: rev,
        leftNodes: [
          { label: "Gross Profit", value: gp, tone: "pos" },
          { label: "Cost of Revenue", value: r.cost_of_revenue, tone: "neg" },
        ],
        rightNodes: [
          { label: "Net Income", value: r.net_income, tone: "pos" },
          { label: "R&D Expense", value: r.rd_expense, tone: "warn" },
          { label: "SG&A Expense", value: r.sga_expense, tone: "neg" },
          { label: "Income Tax", value: r.income_tax, tone: "neutral" },
        ],
        footnote: `SEC EDGAR XBRL FY${r.year} reported figures. Percentages shown relative to Revenue.`,
      });
    } else if (kind === "cashflow") {
      const ocf = r.operating_cash_flow || 0;
      renderSankey(sankeyBox, {
        leftTitle: "Cash In",
        rightTitle: "Cash Out",
        hubLabel: d.symbol,
        hubSub: `FY ${r.year} OCF ${fmtMoney(ocf)}`,
        baseValue: Math.max(Math.abs(ocf), 1),
        leftNodes: [
          { label: "Operating Cash Flow", value: ocf, tone: "pos" },
          { label: "D&A (Non-Cash Addback)", value: r.depreciation_amortization, tone: "accent" },
        ],
        rightNodes: [
          { label: "Free Cash Flow", value: r.free_cash_flow, tone: "pos" },
          { label: "Capital Spending", value: Math.abs(r.capex || 0), tone: "warn" },
          { label: "Share Buybacks", value: Math.abs(r.share_repurchases || 0), tone: "neg" },
          { label: "Dividends Paid", value: Math.abs(r.dividends_paid || 0), tone: "neutral" },
        ],
        footnote: `Free cash flow = Operating cash flow minus capital spending (FY ${r.year}).`,
      });
    } else {
      const ta = r.total_assets || 0;
      renderSankey(sankeyBox, {
        leftTitle: "What It Owns",
        rightTitle: "What It Owes",
        hubLabel: d.symbol,
        hubSub: `Total Assets ${fmtMoney(ta)}`,
        baseValue: Math.max(ta, 1),
        leftNodes: [
          { label: "Cash & ST Investments", value: r.cash_and_st, tone: "pos" },
          { label: "Receivables", value: r.accounts_receivable, tone: "accent" },
          { label: "Inventory", value: r.inventory, tone: "neutral" },
          { label: "Property & Equipment", value: r.ppe_net, tone: "warn" },
          { label: "Goodwill & Intangibles", value: r.goodwill_intangibles, tone: "neutral" },
        ],
        rightNodes: [
          { label: "Shareholders' Equity", value: r.stockholders_equity, tone: "pos" },
          { label: "Total Debt", value: r.total_debt, tone: "neg" },
          { label: "Payables", value: r.accounts_payable, tone: "warn" },
          { label: "Total Liabilities", value: r.total_liabilities, tone: "neg" },
        ],
        footnote: `End of fiscal ${r.year}. Assets on one side; liabilities & shareholders' equity on the other.`,
      });
    }
  };

  const fields =
    kind === "income"
      ? [
          ["revenue", "Revenue"],
          ["cost_of_revenue", "Cost of Revenue"],
          ["gross_profit", "Gross Profit"],
          ["rd_expense", "R&D Expense"],
          ["sga_expense", "SG&A Expense"],
          ["operating_income", "Operating Income"],
          ["interest_expense", "Interest Expense"],
          ["income_tax", "Income Tax"],
          ["net_income", "Net Income"],
          ["eps_diluted", "Diluted EPS ($)"],
        ]
      : kind === "cashflow"
      ? [
          ["operating_cash_flow", "Operating Cash Flow"],
          ["capex", "Capital Spending"],
          ["free_cash_flow", "Free Cash Flow"],
          ["depreciation_amortization", "Depreciation & Amort."],
          ["share_repurchases", "Share Buybacks"],
          ["dividends_paid", "Dividends Paid"],
          ["shares_outstanding", "Shares Outstanding"],
        ]
      : [
          ["total_assets", "Total Assets"],
          ["cash_and_st", "Cash & ST Investments"],
          ["accounts_receivable", "Receivables"],
          ["inventory", "Inventory"],
          ["current_assets", "Current Assets"],
          ["ppe_net", "Property & Equipment"],
          ["goodwill_intangibles", "Goodwill & Intangibles"],
          ["accounts_payable", "Accounts Payable"],
          ["current_liabilities", "Current Liabilities"],
          ["total_debt", "Total Debt"],
          ["total_liabilities", "Total Liabilities"],
          ["stockholders_equity", "Shareholders' Equity"],
          ["net_cash", "Net Cash"],
          ["working_capital", "Working Capital"],
          ["current_ratio", "Current Ratio (×)"],
          ["debt_to_equity", "Debt / Equity (×)"],
        ];

  const incByYear = Object.fromEntries((stmts.income_statement || []).map((x) => [x.year, x]));

  const drawTable = () => {
    tableHost.innerHTML = "";
    const tbl = el(
      "table",
      { class: "peers" },
      el("thead", {}, el("tr", {}, el("th", {}, "Fiscal Year"), ...rows.map((r) => el("th", { class: "num" }, String(r.year))))),
      el(
        "tbody",
        {},
        ...fields.map(([key, label]) =>
          el(
            "tr",
            {},
            el("td", {}, el("strong", {}, label)),
            ...rows.map((r, i) => {
              const v = r[key];
              if (tableMode === "change") {
                if (i === 0 || v == null || rows[i - 1][key] == null || rows[i - 1][key] === 0) {
                  return el("td", { class: "num muted" }, "—");
                }
                const pct = ((v / Math.abs(rows[i - 1][key])) - 1) * 100;
                return el("td", { class: `num ${signCls(pct)}` }, fmtPct(pct, 1));
              }
              if (tableMode === "pct") {
                const denom =
                  kind === "balance" ? r.total_assets : incByYear[r.year]?.revenue;
                if (v == null || !denom || key.includes("ratio") || key.includes("eps") || key.includes("shares")) {
                  return el("td", { class: "num muted" }, "—");
                }
                return el("td", { class: "num" }, `${((v / denom) * 100).toFixed(1)}%`);
              }
              if (v == null) return el("td", { class: "num muted" }, "—");
              if (key === "eps_diluted") return el("td", { class: "num" }, `$${fmtNum(v, 2)}`);
              if (key === "current_ratio" || key === "debt_to_equity") return el("td", { class: "num" }, `${fmtNum(v, 2)}×`);
              if (key === "shares_outstanding") return el("td", { class: "num" }, fmtCompact(v));
              return el("td", { class: "num" }, fmtMoney(v));
            })
          )
        )
      )
    );
    tableHost.append(tbl);
  };

  yrSelect.onchange = () => {
    selectedYear = Number(yrSelect.value);
    drawSankeyForYear();
  };

  const modeSeg = el("div", { class: "seg-toggle" });
  const pctLbl = kind === "balance" ? "% of assets" : "% of revenue";
  for (const [mKey, mLbl] of [["amounts", "Amounts"], ["pct", pctLbl], ["change", "YoY Change"]]) {
    modeSeg.append(
      el(
        "button",
        {
          type: "button",
          class: `seg-btn ${tableMode === mKey ? "is-active" : ""}`,
          onclick: (ev) => {
            tableMode = mKey;
            modeSeg.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("is-active"));
            ev.currentTarget.classList.add("is-active");
            drawTable();
          },
        },
        mLbl
      )
    );
  }

  const csvBtn = el(
    "button",
    {
      type: "button",
      class: "btn btn-ghost btn-sm",
      onclick: () => {
        exportTableCsv(
          `${d.symbol}_${kind}.csv`,
          ["Line Item", ...rows.map((r) => `FY ${r.year}`)],
          fields.map(([k, lbl]) => [lbl, ...rows.map((r) => r[k] ?? "")])
        );
      },
    },
    "Download CSV"
  );

  const titleMap = {
    income: ["Income Statement Flow", "Revenue to net income waterfall"],
    cashflow: ["Cash In, Cash Out", "Operating cash flow, capex & shareholder returns"],
    balance: ["What It Owns, What It Owes", "Assets on one side; debt, liabilities & equity on the other"],
  };
  const [sTitle, sSub] = titleMap[kind];

  host.append(
    el(
      "div",
      { class: "panel" },
      el("div", { class: "panel-toolbar" }, sectionHead("🔁", "green", sTitle, sSub), el("div", { class: "field" }, yrSelect)),
      sankeyBox
    ),
    el(
      "div",
      { class: "grid-2", style: "margin-top:14px" },
      el("div", { class: "panel" }, el("h3", {}, kind === "income" ? "Revenue & Operating Income" : kind === "cashflow" ? "OCF, CapEx & Free Cash Flow" : "Cash vs. Total Debt"), el("div", { style: "position:relative;height:230px;margin-top:10px" }, chartBoxA)),
      el("div", { class: "panel" }, el("h3", {}, kind === "income" ? "Net Income" : kind === "cashflow" ? "Buybacks & Dividends" : "Assets, Liabilities & Equity"), el("div", { style: "position:relative;height:230px;margin-top:10px" }, chartBoxB))
    ),
    el(
      "div",
      { class: "panel", style: "margin-top:14px" },
      el("div", { class: "panel-toolbar" }, el("h3", {}, "Year-by-Year Breakdown"), el("div", { style: "display:flex;gap:10px;align-items:center;flex-wrap:wrap" }, modeSeg, csvBtn)),
      tableHost
    )
  );

  drawSankeyForYear();
  drawTable();

  if (typeof Chart !== "undefined") {
    const th = theme();
    const labels = rows.map((r) => String(r.year));
    const mkBar = (ctx, ds) =>
      charts.push(
        new Chart(ctx.getContext("2d"), {
          type: "bar",
          data: { labels, datasets: ds },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { labels: { color: th.text } } },
            scales: {
              x: { ticks: { color: th.faint }, grid: { color: th.grid } },
              y: { ticks: { color: th.faint, callback: (v) => fmtMoney(v) }, grid: { color: th.grid } },
            },
          },
        })
      );

    if (kind === "income") {
      mkBar(chartBoxA, [
        { label: "Revenue", data: rows.map((r) => r.revenue), backgroundColor: th.accent },
        { label: "Operating Income", data: rows.map((r) => r.operating_income), backgroundColor: th.pos },
      ]);
      mkBar(chartBoxB, [{ label: "Net Income", data: rows.map((r) => r.net_income), backgroundColor: "#059669" }]);
    } else if (kind === "cashflow") {
      mkBar(chartBoxA, [
        { label: "Operating CF", data: rows.map((r) => r.operating_cash_flow), backgroundColor: th.accent },
        { label: "CapEx", data: rows.map((r) => r.capex), backgroundColor: "#d97706" },
        { label: "Free Cash Flow", data: rows.map((r) => r.free_cash_flow), backgroundColor: th.pos },
      ]);
      mkBar(chartBoxB, [
        { label: "Share Buybacks", data: rows.map((r) => Math.abs(r.share_repurchases || 0)), backgroundColor: "#9333ea" },
        { label: "Dividends", data: rows.map((r) => Math.abs(r.dividends_paid || 0)), backgroundColor: "#14b8a6" },
      ]);
    } else {
      mkBar(chartBoxA, [
        { label: "Cash & ST Inv", data: rows.map((r) => r.cash_and_st), backgroundColor: "#0d9488" },
        { label: "Total Debt", data: rows.map((r) => r.total_debt), backgroundColor: "#c2410c" },
      ]);
      mkBar(chartBoxB, [
        { label: "Total Assets", data: rows.map((r) => r.total_assets), backgroundColor: th.accent },
        { label: "Total Liabilities", data: rows.map((r) => r.total_liabilities), backgroundColor: "#b45309" },
        { label: "Equity", data: rows.map((r) => r.stockholders_equity), backgroundColor: th.pos },
      ]);
    }
  }
}

/* ── TAB 10: SEC Filing Diff & Full CrewAI Report ────────────────────────── */

function highlightKeywords(sentence, keywords) {
  const wrap = el("span", {});
  const kws = (keywords || []).filter(Boolean).sort((a, b) => b.length - a.length);
  if (!kws.length) {
    wrap.textContent = sentence;
    return wrap;
  }
  const escaped = kws.map((k) => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const rx = new RegExp(`(${escaped.join("|")})`, "ig");
  const parts = String(sentence).split(rx);
  parts.forEach((part, idx) => {
    if (idx % 2 === 1) wrap.append(el("mark", { class: "fdiff-mark" }, part));
    else wrap.append(document.createTextNode(part));
  });
  return wrap;
}

function renderFilingAndAiTab(host, d) {
  const sym = d.symbol;
  const fBody = el("div", { style: "margin-top:10px" }, el("p", { class: "muted" }, "Compare Item 1A (Risk Factors) and Item 7 (MD&A) against the prior SEC filing for newly added red flags."));
  const loadDiff = async (formType, summarize = false) => {
    fBody.innerHTML = "";
    fBody.append(el("p", { class: "muted" }, `Loading ${formType} diff from SEC EDGAR…`));
    try {
      const data = await fetchJSON(`/api/filing-diff/${encodeURIComponent(sym)}?form_type=${encodeURIComponent(formType)}&summarize=${summarize}`);
      fBody.innerHTML = "";
      const lvl = data.risk_delta_level || "low";
      const cls = lvl === "high" ? "badge-sell" : lvl === "elevated" ? "badge-neutral" : "badge-buy";
      const metaRow = el(
        "div",
        { class: "freshness-row", style: "margin-bottom:10px" },
        el("span", { class: `rec-badge ${cls}` }, `Risk Delta: ${lvl.toUpperCase()}`),
        el("span", { class: "chip" }, `${data.prior_filing?.filing_date || "?"} → ${data.latest_filing?.filing_date || "?"}`),
        el("span", { class: "chip" }, `Item 1A +${data.item_1a?.added_count || 0} / -${data.item_1a?.removed_count || 0}`),
        el("span", { class: "chip" }, `Item 7 +${data.item_7?.added_count || 0} / -${data.item_7?.removed_count || 0}`),
        data.prior_filing?.url ? el("a", { href: data.prior_filing.url, target: "_blank", rel: "noopener", class: "chip" }, `Prior ${formType} ↗`) : null,
        data.latest_filing?.url ? el("a", { href: data.latest_filing.url, target: "_blank", rel: "noopener", class: "chip" }, `Latest ${formType} ↗`) : null
      );
      fBody.append(metaRow);
      if (data.ai_summary?.summary) {
        fBody.append(el("p", { style: "margin:8px 0 12px" }, el("strong", {}, "AI Summary: "), data.ai_summary.summary));
      }
      const hits = data.red_flags || [];
      if (!hits.length) {
        fBody.append(el("p", { class: "muted" }, "No red-flag keywords matched in newly added sentences."));
        return;
      }
      for (const h of hits.slice(0, 20)) {
        fBody.append(
          el("div", { class: "fdiff-hit" }, el("span", { class: `rec-badge ${h.severity === "high" ? "badge-sell" : "badge-neutral"}` }, h.label), " ", el("span", { class: "muted" }, `(${h.section}) `), highlightKeywords(h.sentence, h.matched_keywords))
        );
      }
    } catch (err) {
      fBody.innerHTML = "";
      fBody.append(el("p", { class: "muted" }, `Filing diff unavailable: ${err.message}`));
    }
  };

  host.append(
    el(
      "div",
      { class: "panel", style: "margin-bottom:14px" },
      el(
        "div",
        { class: "panel-toolbar" },
        sectionHead("🔍", "slate", "SEC Filing Diff & Red Flags", "Item 1A & Item 7 sentence diff across consecutive filings"),
        el(
          "div",
          { style: "display:flex;gap:8px;flex-wrap:wrap" },
          el("button", { type: "button", class: "btn btn-secondary btn-sm", onclick: () => loadDiff("10-K", false) }, "Diff 10-K"),
          el("button", { type: "button", class: "btn btn-secondary btn-sm", onclick: () => loadDiff("10-Q", false) }, "Diff 10-Q"),
          el("button", { type: "button", class: "btn btn-ghost btn-sm", onclick: () => loadDiff("10-K", true) }, "Summarize 10-K (AI)")
        )
      ),
      fBody
    )
  );

  if (!d.has_ai_report) {
    host.append(
      el(
        "div",
        { class: "panel" },
        el("h3", {}, "Multi-Agent AI Investment Report"),
        el("p", { class: "panel-sub" }, `No CrewAI deep report has been generated for ${sym} yet. Run a live analysis to add qualitative thesis, valuation scenarios, and full PDF export.`),
        el(
          "button",
          {
            type: "button",
            class: "btn btn-primary btn-sm",
            onclick: () => {
              navigate("#/new");
              setTimeout(() => startAnalysis({ symbol: sym, depth: "standard", asset_type: "stock", use_cache: true }), 60);
            },
          },
          `Run AI Analysis for ${sym}`
        )
      )
    );
  }
}

/* ── Options & Volatility Tab (Phase F.4) ────────────────────────────────── */

async function renderOptionsTab(host, d) {
  const sym = d.symbol;
  host.append(el("div", { class: "skeleton", style: "height:140px;margin-bottom:14px" }));

  let opt;
  try {
    opt = await fetchJSON(`/api/stock/${encodeURIComponent(sym)}/options`);
  } catch (err) {
    host.innerHTML = "";
    host.append(el("div", { class: "panel" }, el("p", { class: "neg" }, `Options analytics unavailable: ${err.message}`)));
    return;
  }
  if (activeSymbol !== sym || activeTab !== "options") return;
  host.innerHTML = "";

  const rv = opt.realized_vol || {};
  host.append(
    el("div", { class: "tiles", style: "margin-bottom:16px" },
      el("div", { class: "tile" },
        el("div", { class: "k" }, "ATM Implied Vol"),
        el("div", { class: "v num" }, opt.atm_iv_pct != null ? `${fmtNum(opt.atm_iv_pct, 1)}%` : "—"),
      ),
      el("div", { class: "tile" },
        el("div", { class: "k" }, "30D Realized Vol"),
        el("div", { class: "v num" }, rv.rv_30d_pct != null ? `${fmtNum(rv.rv_30d_pct, 1)}%` : "—"),
      ),
      el("div", { class: "tile" },
        el("div", { class: "k" }, "IV / RV Ratio"),
        el("div", { class: "v num" }, opt.iv_rv_ratio != null ? `${fmtNum(opt.iv_rv_ratio, 2)}x` : "—"),
      ),
      el("div", { class: "tile" },
        el("div", { class: "k" }, opt.near_expiration ? `Straddle Move (${opt.near_expiration})` : "Implied Move"),
        el("div", { class: "v num" }, opt.straddle_implied_move_pct != null ? `±${fmtNum(opt.straddle_implied_move_pct, 2)}%` : "—"),
      ),
      el("div", { class: "tile" },
        el("div", { class: "k" }, "Put / Call OI"),
        el("div", { class: "v num" }, opt.put_call_oi_ratio != null ? `${fmtNum(opt.put_call_oi_ratio, 2)}x` : "—"),
      ),
    )
  );

  if (!opt.available) {
    host.append(
      el("div", { class: "panel" },
        sectionHead("⚡", "slate", "Listed Options Unavailable", opt.reason || "No listed options chain found for this security."),
        el("p", { class: "muted", style: "margin-top:8px" },
          `Historical Volatility: 30D ${rv.rv_30d_pct != null ? fmtNum(rv.rv_30d_pct, 1) + "%" : "—"} · 60D ${rv.rv_60d_pct != null ? fmtNum(rv.rv_60d_pct, 1) + "%" : "—"} · 90D ${rv.rv_90d_pct != null ? fmtNum(rv.rv_90d_pct, 1) + "%" : "—"}`)
      )
    );
    return;
  }

  const strikes = opt.strike_profile || [];
  if (strikes.length && typeof Chart !== "undefined") {
    const oiCanvas = el("canvas");
    host.append(
      el("div", { class: "panel", style: "margin-bottom:16px" },
        sectionHead("📊", "cyan", `Open Interest by Strike (${opt.near_expiration})`, `Spot $${fmtNum(opt.spot, 2)} · Call OI ${fmtNum(opt.total_call_oi, 0)} vs Put OI ${fmtNum(opt.total_put_oi, 0)}`),
        el("div", { style: "position:relative;height:240px;margin-top:10px" }, oiCanvas),
      )
    );
    const th = theme();
    charts.push(new Chart(oiCanvas.getContext("2d"), {
      type: "bar",
      data: {
        labels: strikes.map((s) => `$${fmtNum(s.strike, 1)}`),
        datasets: [
          { label: "Call OI", data: strikes.map((s) => s.call_oi), backgroundColor: th.pos + "cc" },
          { label: "Put OI", data: strikes.map((s) => s.put_oi), backgroundColor: th.neg + "cc" },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: th.text, boxWidth: 12 } } },
        scales: {
          x: { ticks: { color: th.faint }, grid: { display: false } },
          y: { ticks: { color: th.faint }, grid: { color: th.grid } },
        },
      },
    }));
  }

  const calls = opt.covered_calls || [];
  const puts = opt.protective_puts || [];
  host.append(
    el("div", { class: "grid-2" },
      el("div", { class: "panel" },
        sectionHead("🛡", "green", `Covered Call Scenarios (${opt.monthly_expiration || ""} · ${opt.monthly_dte || 0}d)`, "Income yield and max upside vs. current spot"),
        calls.length
          ? el("table", { class: "peers", style: "margin-top:10px" },
            el("thead", {}, el("tr", {}, ["Tier", "Strike", "Mid", "Yield", "Ann. Yield", "Max Up"].map((h) => el("th", {}, h)))),
            el("tbody", {}, ...calls.map((c) => el("tr", {},
              el("td", {}, el("strong", {}, c.label)),
              el("td", { class: "num" }, fmtMoney(c.strike)),
              el("td", { class: "num" }, fmtMoney(c.mid)),
              el("td", { class: "num pos" }, `${fmtNum(c.premium_yield_pct, 2)}%`),
              el("td", { class: "num pos" }, `${fmtNum(c.annualized_yield_pct, 1)}%`),
              el("td", { class: "num" }, `${fmtNum(c.max_upside_pct, 2)}%`),
            ))))
          : el("p", { class: "muted", style: "margin-top:8px" }, "No covered-call strikes available."),
      ),
      el("div", { class: "panel" },
        sectionHead("☂", "amber", `Protective Put Scenarios (${opt.monthly_expiration || ""} · ${opt.monthly_dte || 0}d)`, "Downside hedge cost and floor"),
        puts.length
          ? el("table", { class: "peers", style: "margin-top:10px" },
            el("thead", {}, el("tr", {}, ["Tier", "Strike", "Mid", "Cost", "Floor Loss", "Breakeven"].map((h) => el("th", {}, h)))),
            el("tbody", {}, ...puts.map((p) => el("tr", {},
              el("td", {}, el("strong", {}, p.label)),
              el("td", { class: "num" }, fmtMoney(p.strike)),
              el("td", { class: "num" }, fmtMoney(p.mid)),
              el("td", { class: "num neg" }, `${fmtNum(p.cost_pct, 2)}%`),
              el("td", { class: "num neg" }, `${fmtNum(p.max_loss_pct, 2)}%`),
              el("td", { class: "num" }, fmtMoney(p.breakeven)),
            ))))
          : el("p", { class: "muted", style: "margin-top:8px" }, "No protective-put strikes available."),
      ),
    )
  );
}

/* ── Ask the Dossier Q&A Drawer (Phase H.1) ──────────────────────────────── */

let qaHistory = [];

async function openDossierQaDrawer(sym) {
  const drawer = $("#dossier-qa-drawer");
  if (!drawer) return;
  drawer.classList.remove("hidden");
  $("#qa-drawer-title").textContent = `Ask the ${sym} Dossier`;
  $("#qa-drawer-close").onclick = () => drawer.classList.add("hidden");

  const chips = $("#qa-starter-chips");
  const msgs = $("#qa-messages");
  const form = $("#qa-form");
  const input = $("#qa-input");

  chips.innerHTML = "";
  const starters = [
    "Summarize the bull vs. bear case",
    "What are the biggest risks in the filings?",
    "Are insiders or institutions buying?",
    "How does valuation compare to peers?",
  ];
  for (const q of starters) {
    chips.append(
      el("button", {
        type: "button",
        class: "chip",
        onclick: () => {
          input.value = q;
          form.dispatchEvent(new Event("submit"));
        },
      }, q)
    );
  }

  qaHistory = [];
  msgs.innerHTML = "";
  try {
    const hist = await fetchJSON(`/api/stock/${encodeURIComponent(sym)}/qa-history?limit=6`);
    const items = (hist.items || []).slice().reverse();
    for (const h of items) {
      appendQaTurn(msgs, h.question, h.answer, h.citations || []);
    }
  } catch (_) { /* history optional */ }

  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const q = (input.value || "").trim();
    if (!q) return;
    const submitBtn = $("#qa-submit");
    input.disabled = true;
    submitBtn.disabled = true;
    try {
      const res = await fetchJSON(`/api/stock/${encodeURIComponent(sym)}/ask`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, history: qaHistory.slice(-4) }),
      });
      input.value = "";
      qaHistory.push({ role: "user", content: q }, { role: "assistant", content: res.answer_markdown });
      appendQaTurn(msgs, q, res.answer_markdown, res.citations || [], res.insufficient_data);
    } catch (err) {
      toast(err.message, { type: "error" });
    } finally {
      input.disabled = false;
      submitBtn.disabled = false;
      input.focus();
    }
  };
}

function appendQaTurn(container, question, answer, citations = [], insufficient = false) {
  container.append(el("div", { class: "qa-msg is-q" }, question));
  const citeWrap = citations.length
    ? el("div", { class: "qa-cites" }, ...citations.map((c) =>
      el("button", {
        type: "button",
        class: "chip",
        title: c.excerpt || c.label,
        onclick: () => {
          if (c.tab) {
            activeTab = c.tab;
            syncTabBar();
            renderActiveTab();
          }
        },
      }, `[${c.evidence_id}] ${c.label || c.tab || "Source"}`)
    ))
    : null;
  const note = insufficient
    ? el("div", { class: "muted", style: "font-size:11.5px;margin-top:6px" }, "Note: Local dossier lacked full coverage for part of this question.")
    : null;
  container.append(el("div", { class: "qa-msg" }, el("div", { style: "white-space:pre-wrap" }, answer), citeWrap, note));
  container.scrollTop = container.scrollHeight;
}
