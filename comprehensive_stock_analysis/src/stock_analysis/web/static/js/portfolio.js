// Portfolio view: transactions ledger, live-priced positions, value/benchmark
// charts, allocation donut, and an "advisor vs position" panel.
import { $, el, fetchJSON, fmtNum, fmtMoney, badgeClass, theme, navigate, makeSortable } from "./util.js";
import { toast } from "./ui.js";

let charts = [];
let recBySymbol = {};
let xraySelection = "preset:weighted_ranking";
let activeAccount = null;

function destroyCharts() {
  charts.forEach((c) => { try { c.destroy(); } catch (_) {} });
  charts = [];
}

function acctQuery(prefix = "?") {
  return activeAccount ? `${prefix}account=${encodeURIComponent(activeAccount)}` : "";
}

export async function loadPortfolio() {
  $("#tx-form").onsubmit = onAddTransaction;
  $("#tx-import-form").onsubmit = onImportCsv;
  $("#portfolio-refresh").onclick = onRefresh;
  await Promise.all([loadAccountsBar(), loadTransactions(), loadDashboard()]);
}

async function loadAccountsBar() {
  const bar = $("#portfolio-account-pills");
  if (!bar) return;
  let accts = [];
  try {
    const res = await fetchJSON("/api/portfolio/accounts");
    accts = res.accounts || [];
  } catch (_) {
    accts = [];
  }
  if (!accts.length) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }
  if (activeAccount && !accts.some((a) => a.account === activeAccount)) {
    activeAccount = null;
  }
  bar.classList.remove("hidden");
  bar.innerHTML = "";
  const makePill = (label, acctVal) => el("button", {
    type: "button",
    class: `seg-btn ${activeAccount === acctVal ? "is-active" : ""}`,
    onclick: async () => {
      activeAccount = acctVal;
      await Promise.all([loadAccountsBar(), loadTransactions(), loadDashboard()]);
    },
  }, label);

  const grp = el("div", { class: "seg-toggle", role: "group", "aria-label": "Account Filter" },
    makePill("All Accounts", null),
    ...accts.map((a) => makePill(`${a.account} (${a.tx_count})`, a.account)),
  );
  bar.append(grp);
}

async function onRefresh() {
  const btn = $("#portfolio-refresh");
  btn.disabled = true;
  try {
    await Promise.all([loadAccountsBar(), loadDashboard()]);
  } finally {
    btn.disabled = false;
  }
}

/* ── Transactions ──────────────────────────────────────────────────────── */

async function loadTransactions() {
  let items = [];
  try {
    items = await fetchJSON(`/api/portfolio/transactions${acctQuery("?")}`);
  } catch (_) { items = []; }
  $("#tx-empty").classList.toggle("hidden", items.length > 0);
  const thead = $("#tx-body").closest("table").querySelector("thead");
  makeSortable(thead, $("#tx-body"), items.slice().reverse(), txRow, [
    (t) => t.date, (t) => t.account || "Taxable", (t) => t.symbol, (t) => t.side, (t) => t.qty, (t) => t.price, (t) => t.fees, null,
  ]);
}

function txRow(t) {
  const tr = el("tr", {});
  tr.append(el("td", {}, t.date));
  tr.append(el("td", {}, el("span", { class: "chip" }, t.account || "Taxable")));
  tr.append(el("td", {}, el("div", { class: "wl-sym" }, t.symbol)));
  tr.append(el("td", {}, el("span", { class: "rec-badge " + (t.side === "buy" ? "badge-buy" : "badge-sell") }, t.side.toUpperCase())));
  tr.append(el("td", { class: "num" }, fmtNum(t.qty, 4)));
  tr.append(el("td", { class: "num" }, fmtMoney(t.price)));
  tr.append(el("td", { class: "num" }, fmtMoney(t.fees)));
  tr.append(el("td", { class: "wl-actions" },
    el("button", { class: "btn btn-ghost btn-sm btn-danger", onclick: () => onDeleteTransaction(t.id) }, "Delete")));
  return tr;
}

async function onAddTransaction(ev) {
  ev.preventDefault();
  const payload = {
    symbol: $("#tx-symbol").value.trim().toUpperCase(),
    account: ($("#tx-account")?.value || "").trim() || "Taxable",
    account_type: $("#tx-account-type")?.value || "taxable",
    side: $("#tx-side").value,
    qty: Number($("#tx-qty").value),
    price: Number($("#tx-price").value),
    fees: Number($("#tx-fees").value) || 0,
    date: $("#tx-date").value,
    note: $("#tx-note").value.trim(),
  };
  try {
    await fetchJSON("/api/portfolio/transactions", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    $("#tx-symbol").value = ""; $("#tx-qty").value = ""; $("#tx-price").value = "";
    $("#tx-fees").value = ""; $("#tx-note").value = "";
    await Promise.all([loadAccountsBar(), loadTransactions(), loadDashboard()]);
  } catch (err) {
    toast(err.message, { type: "error" });
  }
}

async function onDeleteTransaction(id) {
  try {
    await fetchJSON(`/api/portfolio/transactions/${id}`, { method: "DELETE" });
  } catch (_) { /* 204 has no body */ }
  await Promise.all([loadAccountsBar(), loadTransactions(), loadDashboard()]);
}

async function onImportCsv(ev) {
  ev.preventDefault();
  const status = $("#tx-import-status");
  const csv = $("#tx-import-text").value;
  if (!csv.trim()) return;
  try {
    const result = await fetchJSON("/api/portfolio/transactions/import", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ csv }),
    });
    status.textContent = `Imported ${result.imported} transaction(s).`;
    status.className = "muted pos";
    $("#tx-import-text").value = "";
    await Promise.all([loadAccountsBar(), loadTransactions(), loadDashboard()]);
  } catch (err) {
    status.textContent = err.message;
    status.className = "muted neg";
  }
}

/* ── Dashboard: positions, totals, charts ─────────────────────────────────── */

async function loadDashboard() {
  const host = $("#portfolio-dashboard");
  destroyCharts();
  let data;
  try {
    data = await fetchJSON(`/api/portfolio/dashboard${acctQuery("?")}`);
  } catch (_) {
    host.innerHTML = "";
    host.append(el("div", { class: "panel" }, el("p", { class: "muted" }, "Could not load portfolio data.")));
    return;
  }

  $("#portfolio-empty").classList.toggle("hidden", data.positions.length > 0);
  host.innerHTML = "";
  if (!data.positions.length) {
    $("#portfolio-lookthrough")?.classList.add("hidden");
    $("#portfolio-xray")?.classList.add("hidden");
    $("#portfolio-tlh")?.classList.add("hidden");
    return;
  }

  // Recommendations for the "advisor vs position" panel — best-effort.
  try {
    const hist = await fetchJSON("/api/history");
    recBySymbol = Object.fromEntries((hist.items || []).map((it) => [it.symbol, it]));
  } catch (_) { recBySymbol = {}; }

  host.append(totalsRow(data));
  const grid = el("div", { class: "grid-2" });
  host.append(grid);
  if (data.value_series.length > 1) grid.append(chartPanel("Portfolio value", valueChart, data.value_series));
  if (data.benchmark_comparison) grid.append(chartPanel(`vs ${data.benchmark_symbol}`, benchmarkChart, data.benchmark_comparison));
  host.append(allocationAndTable(data));
  host.append(advisorVsPositionPanel(data.positions));
  loadLookthroughPanel();
  loadPortfolioXray();
}

async function loadPortfolioXray() {
  const xrayHost = $("#portfolio-xray");
  if (!xrayHost) return;

  let presets = [];
  let models = [];
  try {
    const [pResp, mResp] = await Promise.all([
      fetchJSON("/api/screener/presets"),
      fetchJSON("/api/screener/models"),
    ]);
    presets = pResp.items || [];
    models = mResp || [];
  } catch (_) {
    xrayHost.classList.add("hidden");
    return;
  }

  const sel = el("select", { id: "xray-model-select", style: "width:auto;min-width:210px" });
  const pGrp = el("optgroup", { label: "Presets" });
  for (const p of presets) {
    const pid = p.id || String(p.name || "").toLowerCase().replace(/[^a-z0-9]+/g, "_");
    pGrp.append(el("option", { value: `preset:${pid}` }, p.name));
  }
  sel.append(pGrp);
  if (models.length) {
    const mGrp = el("optgroup", { label: "Saved Models" });
    for (const m of models) mGrp.append(el("option", { value: `model:${m.id}` }, m.name));
    sel.append(mGrp);
  }
  sel.value = xraySelection;
  sel.onchange = () => {
    xraySelection = sel.value;
    renderXrayBody(xrayHost, bodyHost);
  };

  const bodyHost = el("div", {});
  xrayHost.innerHTML = "";
  xrayHost.classList.remove("hidden");
  xrayHost.append(
    el("div", { class: "panel" },
      el("div", { class: "panel-toolbar" },
        el("div", {},
          el("h3", {}, "Factor X-Ray"),
          el("p", { class: "panel-sub" }, "Holdings-weighted factor score, category tilts vs. universe median (50.0), and forensic health."),
        ),
        sel,
      ),
      bodyHost,
    ),
  );
  await renderXrayBody(xrayHost, bodyHost);
  await renderTlhPanel();
}

let tlhMinUsd = 250;
let tlhMinPct = 5;

async function loadLookthroughPanel(refreshEtfs = false) {
  const host = $("#portfolio-lookthrough");
  if (!host) return;
  try {
    const data = await fetchJSON("/api/portfolio/lookthrough", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ account: activeAccount, refresh_etfs: refreshEtfs }),
    });
    const etfs = data.etf_positions || [];
    const cons = data.constituents || [];
    if (!cons.length) {
      host.classList.add("hidden");
      return;
    }
    host.classList.remove("hidden");
    host.innerHTML = "";

    const top15 = cons.slice(0, 15);
    const barCanvas = el("canvas");
    const warns = data.concentration_warnings || [];
    const pairs = (data.overlap_matrix || {}).pairs || [];

    const warnChips = warns.map((w) =>
      el("span", { class: "rec-badge badge-sell" }, `⚠ ${w.symbol} ${fmtNum(w.total_pct, 1)}% (> ${fmtNum(w.threshold_pct, 0)}%)`)
    );

    const refreshBtn = el("button", {
      type: "button",
      class: "btn btn-ghost btn-sm",
      onclick: () => loadLookthroughPanel(true),
    }, "Refresh SEC N-PORT Holdings");

    const overlapNode = pairs.length
      ? el("div", { style: "margin-top:14px" },
        el("h4", { style: "font-size:13px;margin-bottom:6px" }, "Pairwise ETF Holding Overlap"),
        el("table", { class: "peers" },
          el("thead", {}, el("tr", {}, ["ETF Pair", "Overlap Weight", "Shared Tickers", "Top Overlapping"].map((h) => el("th", {}, h)))),
          el("tbody", {}, ...pairs.map((p) => el("tr", {},
            el("td", {}, el("strong", {}, `${p.a} × ${p.b}`)),
            el("td", { class: "num" }, `${fmtNum(p.overlap_pct, 1)}%`),
            el("td", { class: "num" }, String(p.shared_count)),
            el("td", { class: "muted" }, (p.top_shared || []).join(", ") || "—"),
          ))),
        ),
      )
      : null;

    host.append(
      el("div", { class: "panel" },
        el("div", { class: "panel-toolbar" },
          el("div", {},
            el("h3", {}, "ETF Look-Through & True Exposure"),
            el("p", { class: "panel-sub" }, etfs.length
              ? `Unpacks ${etfs.map((e) => `${e.symbol} (${e.holdings_count})`).join(", ")} combined with direct equity positions.`
              : "Effective single-stock look-through weights across all held positions."),
          ),
          refreshBtn,
        ),
        el("div", { class: "freshness-row", style: "margin-top:8px" },
          el("span", { class: "chip" }, `Effective Positions: ${data.effective_holdings_count}`),
          el("span", { class: "chip" }, `ETFs Unpacked: ${etfs.length}`),
          ...warnChips,
        ),
        el("div", { style: "position:relative;height:280px;margin-top:12px" }, barCanvas),
        overlapNode,
      ),
    );

    if (typeof Chart !== "undefined") {
      const th = theme();
      charts.push(new Chart(barCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: top15.map((c) => c.symbol),
          datasets: [
            {
              label: "Direct %",
              data: top15.map((c) => c.direct_pct),
              backgroundColor: th.accent,
            },
            {
              label: "Via ETF %",
              data: top15.map((c) => c.indirect_pct),
              backgroundColor: "#f59e0b",
            },
          ],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { position: "top", labels: { color: th.text, boxWidth: 12 } } },
          scales: {
            x: { stacked: true, ticks: { color: th.faint, callback: (v) => `${v}%` }, grid: { color: th.grid } },
            y: { stacked: true, ticks: { color: th.text }, grid: { display: false } },
          },
        },
      }));
    }
  } catch (_) {
    host.classList.add("hidden");
  }
}

async function renderTlhPanel() {
  const host = $("#portfolio-tlh");
  if (!host) return;
  try {
    const params = new URLSearchParams({
      min_loss_usd: String(tlhMinUsd),
      min_loss_pct: String(tlhMinPct),
    });
    if (activeAccount) params.set("account", activeAccount);
    const data = await fetchJSON(`/api/portfolio/tlh?${params}`);
    const cands = data.candidates || [];
    const stLoss = cands.filter((c) => c.term === "short_term").reduce((s, c) => s + Math.abs(c.unrealized_loss || 0), 0);
    const ltLoss = cands.filter((c) => c.term === "long_term").reduce((s, c) => s + Math.abs(c.unrealized_loss || 0), 0);

    const usdIn = el("input", { type: "number", min: "0", step: "50", value: String(tlhMinUsd), class: "tlh-thresh-in" });
    const pctIn = el("input", { type: "number", min: "0", step: "1", value: String(tlhMinPct), class: "tlh-thresh-in" });
    const applyBtn = el("button", {
      type: "button",
      class: "btn btn-secondary btn-sm",
      onclick: () => {
        tlhMinUsd = Math.max(0, Number(usdIn.value || 0));
        tlhMinPct = Math.max(0, Number(pctIn.value || 0));
        renderTlhPanel();
      },
    }, "Apply");

    host.classList.remove("hidden");
    host.innerHTML = "";
    const washBadge = (c) => {
      if (!c.wash_sale_risk) return el("span", { class: "muted" }, "Clear");
      if (c.wash_sale_scope === "cross_account_ira_permanent") {
        return el("span", { class: "rec-badge badge-sell", title: c.wash_sale_reason || "" }, "⛔ Permanent Disallowance (IRA ±30d)");
      }
      if (c.wash_sale_scope === "cross_account_taxable") {
        return el("span", { class: "rec-badge badge-sell", title: c.wash_sale_reason || "" }, "⚠ Cross-Account Wash Risk");
      }
      return el("span", { class: "rec-badge badge-sell", title: c.wash_sale_reason || "" }, "⚠ ±30d Wash Risk");
    };

    const body = cands.length
      ? el("div", { style: "overflow-x:auto;margin-top:12px" },
        el("table", { class: "peers" },
          el("thead", {}, el("tr", {},
            ["Symbol", "Account", "Lot Date", "Qty", "Cost", "Price", "Unrealized Loss", "Term", "Wash-Sale Risk"].map((h) => el("th", {}, h)))),
          el("tbody", {}, ...cands.map((c) => el("tr", {},
            el("td", {}, el("strong", {}, c.symbol)),
            el("td", {}, el("span", { class: "chip" }, c.account || "Taxable")),
            el("td", {}, c.lot_date),
            el("td", { class: "num" }, fmtNum(c.qty, 4)),
            el("td", { class: "num" }, fmtMoney(c.cost_basis)),
            el("td", { class: "num" }, fmtMoney(c.current_price)),
            el("td", { class: "num neg" }, `${fmtMoney(c.unrealized_loss)} (${fmtNum(c.unrealized_loss_pct, 1)}%)`),
            el("td", {}, c.term === "long_term" ? "Long-Term" : "Short-Term"),
            el("td", {}, washBadge(c)),
          ))),
        ))
      : el("p", { class: "muted", style: "margin-top:10px" },
        `No open taxable lots currently exceed -$${fmtNum(data.min_loss_usd, 0)} and -${fmtNum(data.min_loss_pct, 0)}% loss.`);

    host.append(
      el("div", { class: "panel" },
        el("div", { class: "panel-toolbar" },
          el("div", {},
            el("h3", {}, "Tax-Loss Harvesting Candidates"),
            el("p", { class: "panel-sub" }, "Informational FIFO lot estimate only — not tax advice; consult a tax professional before executing wash-sale-sensitive trades."),
          ),
          el("div", { class: "tlh-controls" },
            el("label", { class: "muted", style: "font-size:12px" }, "Min $ ", usdIn),
            el("label", { class: "muted", style: "font-size:12px" }, "Min % ", pctIn),
            applyBtn,
          ),
        ),
        el("div", { class: "freshness-row", style: "margin-top:8px" },
          el("span", { class: "chip" }, `Total Harvestable: ${fmtMoney(data.total_harvestable_loss)}`),
          el("span", { class: "chip" }, `Short-Term: ${fmtMoney(stLoss)}`),
          el("span", { class: "chip" }, `Long-Term: ${fmtMoney(ltLoss)}`),
          data.wash_sale_flagged_count > 0
            ? el("span", { class: "rec-badge badge-sell" }, `${data.wash_sale_flagged_count} Wash-Sale Risk`)
            : null,
        ),
        body,
      ),
    );
  } catch (_) {
    host.classList.add("hidden");
  }
}

async function renderXrayBody(xrayHost, bodyHost) {
  bodyHost.innerHTML = "";
  bodyHost.append(el("p", { class: "muted", style: "margin-top:10px" }, "Scoring holdings…"));
  const [kind, id] = (xraySelection || "preset:weighted_ranking").split(":", 2);
  const payload = {
    ...(kind === "model" ? { model_id: id } : { preset_id: id || "weighted_ranking" }),
    ...(activeAccount ? { account: activeAccount } : {}),
  };

  let data;
  try {
    data = await fetchJSON("/api/portfolio/xray", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    bodyHost.innerHTML = "";
    bodyHost.append(el("p", { class: "muted", style: "margin-top:10px" },
      err.status === 404
        ? "No quant snapshot available yet — build a snapshot to inspect factor X-Ray."
        : `Factor X-Ray unavailable: ${err.message}`));
    return;
  }

  bodyHost.innerHTML = "";
  const inUniv = (data.positions || []).filter((p) => p.in_universe);
  const driftDelta = data.drift?.portfolio_score_delta;
  const driftBadge = driftDelta != null
    ? el("span", { class: `num ${driftDelta >= 0 ? "pos" : "neg"}`, style: "font-size:12px;margin-left:6px" },
      `(${driftDelta >= 0 ? "+" : ""}${fmtNum(driftDelta, 1)} vs prior)`)
    : null;
  bodyHost.append(
    el("div", { class: "tiles", style: "margin-top:14px" },
      el("div", { class: "tile" },
        el("div", { class: "k" }, "Portfolio Composite"),
        el("div", { class: "v num" },
          data.portfolio_score != null ? `${fmtNum(data.portfolio_score, 1)} / 100` : "—",
          driftBadge),
      ),
      el("div", { class: "tile" },
        el("div", { class: "k" }, "Holdings Scored"),
        el("div", { class: "v num" }, `${inUniv.length} / ${(data.positions || []).length}`),
      ),
      el("div", { class: "tile" },
        el("div", { class: "k" }, "Snapshot"),
        el("div", { class: "v" }, data.snapshot_date || "—"),
      ),
    ),
  );

  const cats = Object.entries(data.category_exposure || {});
  const catDeltas = data.drift?.category_deltas || {};
  if (cats.length) {
    const tilts = el("div", { class: "xray-tilts", style: "margin-top:14px" });
    for (const [cat, info] of cats) {
      const tilt = Number(info.tilt || 0);
      const pct = Math.max(0, Math.min(100, Number(info.portfolio_score || 50)));
      const d = catDeltas[cat];
      const deltaNode = d != null && Math.abs(d) >= 0.05
        ? el("span", { class: `xray-drift-pill num ${d >= 0 ? "pos" : "neg"}` }, `${d >= 0 ? "+" : ""}${fmtNum(d, 1)}Δ`)
        : null;
      tilts.append(
        el("div", { class: "xray-tilt-row" },
          el("span", { class: "xray-cat" }, cat.replace(/_/g, " ")),
          el("div", { class: "xray-bar-track" },
            el("div", { class: "xray-bar-mid" }),
            el("div", { class: `xray-bar-fill ${tilt >= 0 ? "is-pos" : "is-neg"}`, style: `width:${pct}%` }),
          ),
          el("span", { class: `xray-val num ${tilt >= 0 ? "pos" : "neg"}` },
            `${fmtNum(info.portfolio_score, 1)} (${tilt >= 0 ? "+" : ""}${fmtNum(tilt, 1)})`),
          deltaNode,
        ),
      );
    }
    bodyHost.append(tilts);
  }

  // Factor drift trend chart from saved xray_snapshots
  if (data.model_id && typeof Chart !== "undefined") {
    try {
      const hist = await fetchJSON(`/api/portfolio/xray/history?model_id=${encodeURIComponent(data.model_id)}&limit=15`);
      const items = (hist.items || []).slice().reverse();
      if (items.length >= 2) {
        const driftCanvas = el("canvas");
        bodyHost.append(
          el("div", { style: "margin-top:14px" },
            el("div", { class: "muted", style: "font-size:12px;margin-bottom:6px" }, "Factor Score Drift Over Snapshots"),
            el("div", { style: "position:relative;height:140px" }, driftCanvas),
          )
        );
        const th = theme();
        charts.push(new Chart(driftCanvas.getContext("2d"), {
          type: "line",
          data: {
            labels: items.map((s) => (s.created_at || "").slice(0, 10)),
            datasets: [{
              label: "Portfolio Composite",
              data: items.map((s) => s.portfolio_score),
              borderColor: th.accent,
              backgroundColor: th.accent + "22",
              fill: true,
              borderWidth: 2,
              tension: 0.2,
            }],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
              x: { ticks: { color: th.faint }, grid: { color: th.grid } },
              y: { min: 0, max: 100, ticks: { color: th.faint }, grid: { color: th.grid } },
            },
          },
        }));
      }
    } catch (_) { /* history optional */ }
  }

  const thead = el("thead", {}, el("tr", {},
    ["Symbol", "Weight", "Score", "Univ. Rank", "Piotroski F", "Altman Z", "Beneish M"].map((h) => el("th", {}, h))));
  const tbody = el("tbody", {});
  const renderXrayRow = (p) => el("tr", { class: "clickable", onclick: () => navigate(`#/report/${p.symbol}`) },
    el("td", {}, el("span", { class: "wl-sym" }, p.symbol)),
    el("td", { class: "num" }, p.in_universe ? fmtNum(p.weight * 100, 1) + "%" : "—"),
    el("td", { class: "num" }, p.in_universe ? fmtNum(p.composite_score, 1) : "Not in snapshot"),
    el("td", { class: "num" }, p.rank != null ? `#${p.rank} / ${data.scored_count}` : "—"),
    el("td", { class: "num" }, p.piotroski_f != null ? `${p.piotroski_f}/9` : "—"),
    el("td", { class: "num" }, fmtNum(p.altman_z, 2)),
    el("td", { class: "num" }, fmtNum(p.beneish_m, 2)),
  );
  makeSortable(thead, tbody, data.positions || [], renderXrayRow, [
    (p) => p.symbol,
    (p) => p.weight,
    (p) => p.composite_score,
    (p) => p.rank,
    (p) => p.piotroski_f,
    (p) => p.altman_z,
    (p) => p.beneish_m,
  ]);
  bodyHost.append(
    el("div", { style: "margin-top:14px;overflow-x:auto" },
      el("table", { class: "peers" }, thead, tbody),
    ),
  );
}

function totalsRow(data) {
  const items = [
    { k: "Market value", v: fmtMoney(data.total_market_value) },
    { k: "Cost basis", v: fmtMoney(data.total_cost_basis) },
    { k: "Unrealized P&L", v: fmtMoney(data.total_unrealized_pnl), cls: deltaCls(data.total_unrealized_pnl) },
    { k: "Realized P&L", v: fmtMoney(data.total_realized_pnl), cls: deltaCls(data.total_realized_pnl) },
  ];
  if (data.benchmark_comparison) {
    items.push({ k: "Alpha (ann.)", v: fmtNum(data.benchmark_comparison.alpha_annualized_pct, 1) + "%",
      cls: deltaCls(data.benchmark_comparison.alpha_annualized_pct) });
    items.push({ k: "Beta", v: fmtNum(data.benchmark_comparison.beta, 2) });
  }
  return el("div", { class: "tiles" }, items.map((it) =>
    el("div", { class: "tile" }, el("div", { class: "k" }, it.k), el("div", { class: "v " + (it.cls || "") }, it.v))));
}

const deltaCls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");

function allocationAndTable(data) {
  const wrap = el("div", { class: "grid-2" });
  wrap.append(chartPanel("Allocation", allocationChart, data.positions));
  wrap.append(positionsTable(data.positions));
  return wrap;
}

function positionRow(p) {
  return el("tr", { class: "clickable", onclick: () => navigate(`#/report/${p.symbol}`) },
    el("td", {}, p.symbol),
    el("td", {}, fmtNum(p.qty, 4)),
    el("td", {}, fmtMoney(p.avg_cost)),
    el("td", {}, fmtMoney(p.current_price)),
    el("td", {}, fmtMoney(p.market_value)),
    el("td", { class: deltaCls(p.unrealized_pnl) }, fmtMoney(p.unrealized_pnl)),
    el("td", {}, p.weight != null ? fmtNum(p.weight * 100, 1) + "%" : "—"));
}

function positionsTable(positions) {
  const head = el("tr", {}, ["Symbol", "Qty", "Avg cost", "Price", "Value", "Unrl. P&L", "Weight"].map((h) => el("th", {}, h)));
  const thead = el("thead", {}, head);
  const tbody = el("tbody", {});
  const table = el("table", { class: "peers" }, thead, tbody);
  makeSortable(thead, tbody, positions, positionRow, [
    (p) => p.symbol, (p) => p.qty, (p) => p.avg_cost, (p) => p.current_price,
    (p) => p.market_value, (p) => p.unrealized_pnl, (p) => p.weight,
  ]);
  return el("div", { class: "panel" }, el("h3", {}, "Positions"),
    el("div", { style: "margin-top:12px;overflow-x:auto" }, table));
}

function advisorVsPositionPanel(positions) {
  const rows = positions.map((p) => {
    const rec = recBySymbol[p.symbol];
    if (!rec || !rec.recommendation) {
      return el("div", { class: "diff-row" }, el("span", { class: "diff-label" }, p.symbol), el("span", { class: "muted" }, "Not yet analyzed"));
    }
    const vsTarget = rec.target_price && p.current_price
      ? ((rec.target_price - p.current_price) / p.current_price) * 100 : null;
    return el("div", { class: "diff-row" },
      el("span", { class: "diff-label" }, p.symbol),
      el("span", { class: "rec-badge " + badgeClass(rec.recommendation) }, rec.recommendation.toUpperCase()),
      vsTarget != null ? el("span", { class: deltaCls(vsTarget) }, (vsTarget >= 0 ? "+" : "") + fmtNum(vsTarget, 1) + "% to target") : el("span", {}, ""));
  });
  return el("div", { class: "panel", style: "margin-top:18px" },
    el("div", { class: "panel-head" }, el("h3", {}, "Advisor vs. position")),
    el("p", { class: "panel-sub" }, "Latest recommendation for each holding, and how far the current price sits from the analyst target."),
    el("div", { class: "diff-rows" }, rows));
}

function chartPanel(title, builder, data) {
  const canvas = el("canvas");
  const p = el("div", { class: "panel" }, el("h3", {}, title), el("div", { style: "margin-top:12px" }, canvas));
  queueMicrotask(() => { try { charts.push(builder(canvas, data)); } catch (_) {} });
  return p;
}

function chartDefaults() {
  if (!window.Chart) return;
  const t = theme();
  Chart.defaults.font.family = '"Inter var", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
  Chart.defaults.font.size = 11.5;
  Chart.defaults.color = t.faint;
}

function baseOpts(scales = {}) {
  const t = theme();
  return {
    responsive: true,
    plugins: { legend: { display: false } },
    scales: {
      x: { grid: { display: false }, border: { color: t.grid }, ...(scales.x || {}) },
      y: { grid: { color: t.grid }, border: { display: false }, ...(scales.y || {}) },
    },
  };
}

function valueChart(canvas, series) {
  chartDefaults();
  const t = theme();
  const ctx = canvas.getContext("2d");
  const grad = ctx.createLinearGradient(0, 0, 0, 240);
  grad.addColorStop(0, t.accent + "33"); grad.addColorStop(1, t.accent + "00");
  return new Chart(canvas, {
    type: "line",
    data: { labels: series.map((p) => p.date), datasets: [{
      data: series.map((p) => p.value), borderColor: t.accent, backgroundColor: grad,
      fill: true, tension: .2, pointRadius: 0, borderWidth: 2 }] },
    options: baseOpts({
      x: { ticks: { maxTicksLimit: 6 } },
      y: { ticks: { callback: (v) => "$" + fmtNum(v, 0) } },
    }),
  });
}

function benchmarkChart(canvas, cmp) {
  chartDefaults();
  const t = theme();
  return new Chart(canvas, {
    type: "line",
    data: {
      labels: cmp.portfolio_indexed.map((p) => p.date),
      datasets: [
        { label: "Portfolio", data: cmp.portfolio_indexed.map((p) => p.value), borderColor: t.accent, pointRadius: 0, borderWidth: 2, tension: .2 },
        { label: "Benchmark", data: cmp.benchmark_indexed.map((p) => p.value), borderColor: t.faint, pointRadius: 0, borderWidth: 2, borderDash: [4, 3], tension: .2 },
      ],
    },
    options: {
      ...baseOpts({ x: { ticks: { maxTicksLimit: 6 } } }),
      plugins: { legend: { display: true, position: "top", labels: { boxWidth: 10 } } },
    },
  });
}

function allocationChart(canvas, positions) {
  chartDefaults();
  const t = theme();
  const withWeight = positions.filter((p) => p.weight != null);
  return new Chart(canvas, {
    type: "doughnut",
    data: {
      labels: withWeight.map((p) => p.symbol),
      datasets: [{ data: withWeight.map((p) => p.weight), backgroundColor: withWeight.map((_, i) => t.sectors[i % t.sectors.length]), borderWidth: 2, borderColor: t.surface }],
    },
    options: { responsive: true, cutout: "60%", plugins: { legend: { position: "right", labels: { boxWidth: 10, font: { size: 11 } } } } },
  });
}
