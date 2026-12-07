// Regulatory Disclosures & Convergence view (#/disclosures):
// Form 4 insiders, 13F super investors + QoQ drill-down, 60-day convergence,
// and provider-gated Congress STOCK Act trades.
import { $, $$, el, fetchJSON, fmtNum, fmtMoney, debounce, navigate, makeSortable } from "./util.js";
import { exportTableCsv, smartJumpToSymbol, toast } from "./ui.js";
import { startAnalysis } from "./analyze.js";

let initialized = false;
let activeTab = "insiders";
let insQuickMode = "all";
let lastInsiders = [];

function bindEvents() {
  $$("#disc-tabs [data-disc-tab]").forEach((btn) => {
    btn.onclick = () => switchTab(btn.dataset.discTab);
  });
  const reloadIns = debounce(loadInsiders, 200);
  $("#disc-ins-symbol").oninput = reloadIns;
  $("#disc-ins-role").onchange = loadInsiders;
  $("#disc-ins-min-usd").oninput = reloadIns;
  $("#disc-ins-open-only").onchange = loadInsiders;
  $("#disc-ins-refresh").onclick = loadInsiders;
  $("#disc-ins-csv")?.addEventListener("click", () => {
    exportTableCsv(
      "insider_filings.csv",
      ["Date", "Symbol", "Insider", "Role", "Code", "Shares", "Price", "USD Value", "EDGAR"],
      lastInsiders.map((r) => [r.tx_date, r.symbol, r.insider_name, r.role_bucket, r.tx_code, r.shares, r.price, r.usd_value, r.edgar_url])
    );
  });
  $$("#disc-ins-quick .pill-btn").forEach((btn) => {
    btn.onclick = () => {
      insQuickMode = btn.dataset.insQuick || "all";
      $$("#disc-ins-quick .pill-btn").forEach((b) => b.classList.toggle("is-active", b === btn));
      loadInsiders();
    };
  });

  $("#disc-mgr-detail-close").onclick = () => $("#disc-mgr-detail").classList.add("hidden");
  $("#disc-conv-min").onchange = loadConvergence;
  $("#disc-conv-refresh").onclick = loadConvergence;
}

function switchTab(tab) {
  activeTab = tab;
  $$("#disc-tabs [data-disc-tab]").forEach((b) =>
    b.classList.toggle("is-active", b.dataset.discTab === tab),
  );
  ["insiders", "super_investors", "convergence", "congress"].forEach((name) => {
    $(`#disc-tab-${name}`)?.classList.toggle("hidden", name !== tab);
  });
  loadActiveTab();
}

export async function loadDisclosures() {
  if (!initialized) {
    initialized = true;
    bindEvents();
  }
  await loadActiveTab();
}

async function loadActiveTab() {
  if (activeTab === "insiders") await loadInsiders();
  else if (activeTab === "super_investors") await loadSuperInvestors();
  else if (activeTab === "convergence") await loadConvergence();
  else if (activeTab === "congress") await loadCongress();
}

/* ── Insiders (Form 4) ──────────────────────────────────────────────────── */

async function loadInsiders() {
  const params = new URLSearchParams();
  const sym = ($("#disc-ins-symbol").value || "").trim().toUpperCase();
  const role = $("#disc-ins-role").value;
  let minUsd = $("#disc-ins-min-usd").value;
  const openOnly = $("#disc-ins-open-only").checked;
  if (sym) params.set("symbol", sym);
  if (role) params.set("role", role);
  if (insQuickMode === "big" && (!minUsd || Number(minUsd) < 100000)) minUsd = "100000";
  if (minUsd) params.set("min_usd", minUsd);
  params.set("open_market_only", String(openOnly));

  let data = { items: [] };
  try {
    data = await fetchJSON(`/api/disclosures/insiders?${params}`);
  } catch (_) { data = { items: [] }; }

  let items = data.items || [];
  if (insQuickMode === "buys") items = items.filter((r) => String(r.tx_code).toUpperCase() === "P");
  if (insQuickMode === "csuite") items = items.filter((r) => ["CEO", "CFO"].includes(String(r.role_bucket || "").toUpperCase()));
  lastInsiders = items;

  $("#disc-ins-empty").classList.toggle("hidden", items.length > 0);
  const table = $("#disc-ins-table");
  makeSortable(table.querySelector("thead"), $("#disc-ins-body"), items, (r) => {
    const codeCls = r.tx_code === "P" ? "badge-buy" : (r.tx_code === "S" ? "badge-sell" : "badge-neutral");
    return el("tr", {},
      el("td", {}, r.tx_date),
      el("td", {}, symLink(r.symbol)),
      el("td", { title: r.officer_title || "" }, r.insider_name),
      el("td", {}, r.role_bucket),
      el("td", {}, el("span", { class: `rec-badge ${codeCls}` }, r.tx_code)),
      el("td", { class: "num" }, fmtNum(r.shares, 0)),
      el("td", { class: "num" }, r.price != null ? fmtMoney(r.price) : "—"),
      el("td", { class: "num" }, r.usd_value != null ? fmtMoney(r.usd_value) : "—"),
      el("td", {}, r.edgar_url
        ? el("a", { href: r.edgar_url, target: "_blank", rel: "noopener" }, "SEC Form 4")
        : "—"),
    );
  }, [
    (r) => r.tx_date, (r) => r.symbol, (r) => r.insider_name, (r) => r.role_bucket,
    (r) => r.tx_code, (r) => r.shares, (r) => r.price, (r) => r.usd_value, null,
  ]);
}

/* ── Super Investors (13F-HR) ───────────────────────────────────────────── */

async function loadSuperInvestors() {
  let data = { managers: [], consensus_buys: [] };
  try {
    data = await fetchJSON("/api/disclosures/super-investors");
  } catch (_) { data = { managers: [], consensus_buys: [] }; }

  const consensus = data.consensus_buys || [];
  $("#disc-consensus-empty").classList.toggle("hidden", consensus.length > 0);
  const cTable = $("#disc-consensus-table");
  makeSortable(cTable.querySelector("thead"), $("#disc-consensus-body"), consensus, (c) =>
    el("tr", {},
      el("td", {}, symLink(c.symbol)),
      el("td", { class: "screener-name" }, c.issuer_name || c.symbol),
      el("td", { class: "num" }, c.manager_count),
      el("td", { class: "num" }, fmtMoney(c.total_value_usd)),
      el("td", { class: "muted", style: "white-space:normal" }, (c.managers || []).join(", ")),
    ), [(c) => c.symbol, (c) => c.issuer_name, (c) => c.manager_count, (c) => c.total_value_usd, null]);

  const grid = $("#disc-mgr-grid");
  grid.innerHTML = "";
  for (const m of data.managers || []) {
    grid.append(el("div", {
      class: "panel disc-mgr-card clickable",
      onclick: () => openManagerDetail(m.cik),
    },
      el("div", { class: "panel-toolbar" },
        el("h3", { style: "margin:0;font-size:14.5px" }, m.name),
        el("span", { class: "badge badge-neutral" }, m.latest_report_date || "Not synced"),
      ),
      el("p", { class: "panel-sub", style: "margin-top:4px" }, m.style || `CIK ${m.cik}`),
      el("div", { class: "rc-row" },
        el("span", { class: "lbl" }, "Positions"),
        el("span", { class: "num" }, String(m.positions_count || 0)),
      ),
      el("div", { class: "rc-row" },
        el("span", { class: "lbl" }, "Reported AUM"),
        el("span", { class: "num" }, m.total_value_usd ? fmtMoney(m.total_value_usd) : "—"),
      ),
      el("div", { class: "mgr-qoq-pills" },
        el("span", { class: "rec-badge badge-buy" }, `+${m.new_count || 0} New`),
        el("span", { class: "rec-badge badge-buy" }, `+${m.add_count || 0} Add`),
        el("span", { class: "rec-badge badge-sell" }, `${m.trim_count || 0} Trim`),
        el("span", { class: "rec-badge badge-neutral" }, `${m.exit_count || 0} Exit`),
      ),
    ));
  }
}

async function openManagerDetail(cik) {
  const detail = $("#disc-mgr-detail");
  detail.classList.remove("hidden");
  detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
  try {
    const res = await fetchJSON(`/api/disclosures/super-investors/${cik}`);
    $("#disc-mgr-detail-title").textContent = res.manager?.name || cik;
    $("#disc-mgr-detail-sub").textContent =
      `Report date ${res.report_date || "—"} · ${res.count} positions (CIK ${cik})`;
    const table = $("#disc-mgr-detail-table");
    makeSortable(table.querySelector("thead"), $("#disc-mgr-detail-body"), res.items || [], (h) => {
      const cls = h.action === "new" || h.action === "add"
        ? "badge-buy"
        : (h.action === "trim" || h.action === "exit" ? "badge-sell" : "badge-neutral");
      return el("tr", {},
        el("td", {}, h.symbol ? symLink(h.symbol) : el("span", { class: "muted" }, h.cusip)),
        el("td", { class: "screener-name" }, h.issuer_name),
        el("td", {}, el("span", { class: `rec-badge ${cls}` }, h.action.toUpperCase())),
        el("td", { class: "num" }, h.qoq_share_change_pct != null ? `${fmtNum(h.qoq_share_change_pct, 1)}%` : "—"),
        el("td", { class: "num" }, `${fmtNum(h.weight_pct, 2)}%`),
        el("td", { class: "num" }, fmtNum(h.shares, 0)),
        el("td", { class: "num" }, fmtMoney(h.value_usd)),
      );
    }, [
      (h) => h.symbol || h.cusip, (h) => h.issuer_name, (h) => h.action,
      (h) => h.qoq_share_change_pct, (h) => h.weight_pct, (h) => h.shares, (h) => h.value_usd,
    ]);
  } catch (err) {
    $("#disc-mgr-detail-sub").textContent = err.message;
  }
}

/* ── Convergence Signals ────────────────────────────────────────────────── */

function convFamilyDot(active, label) {
  return el("span", { class: `conv-family ${active ? "is-on" : ""}`, title: label },
    el("span", { class: `conv-dot ${active ? "is-on" : ""}` }),
    el("span", { class: "conv-lbl" }, label)
  );
}

async function loadConvergence() {
  const minScore = $("#disc-conv-min").value || "2";
  let data = { items: [] };
  try {
    data = await fetchJSON(`/api/disclosures/convergence?min_score=${minScore}`);
  } catch (_) { data = { items: [] }; }

  const items = data.items || [];
  $("#disc-conv-empty").classList.toggle("hidden", items.length > 0);
  const table = $("#disc-conv-table");
  makeSortable(table.querySelector("thead"), $("#disc-conv-body"), items, (r) => {
    const fams = r.families || {};
    const parts = [];
    if (fams.insider_cluster) parts.push(`Insiders (${fams.insider_cluster.officer_count} officers, $${fmtNum((fams.insider_cluster.total_usd || 0) / 1000, 0)}k)`);
    if (fams.super_investor) parts.push(`13F (${(fams.super_investor.managers || []).join(", ")})`);
    if (fams.congress_purchase) parts.push(`Congress (${(fams.congress_purchase.members || []).join(", ")})`);
    if (fams.quant_top_decile) parts.push(`Quant #${fams.quant_top_decile.rank}`);
    return el("tr", {},
      el("td", {}, symLink(r.symbol)),
      el("td", { class: "num" }, el("span", { class: `rec-badge ${r.score >= 3 ? "badge-buy" : "badge-neutral"}` }, `${r.score} / 4`)),
      el("td", {}, el("div", { class: "conv-matrix" },
        convFamilyDot(r.insider_flag, "Insider"),
        convFamilyDot(r.super_investor_flag, "13F"),
        convFamilyDot(r.congress_flag, "Congress"),
        convFamilyDot(r.quant_flag, "Quant"),
      )),
      el("td", { class: "muted", style: "white-space:normal;font-size:12px" }, parts.join(" · ")),
      el("td", { class: "wl-actions" },
        el("button", {
          type: "button",
          class: "btn btn-ghost btn-xs",
          onclick: async (ev) => {
            const btn = ev.currentTarget;
            try {
              await fetchJSON("/api/watchlist", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ symbol: r.symbol, notes: `Convergence ${r.score}/4` }),
              });
              btn.textContent = "✓ Watched";
              btn.disabled = true;
              toast(`Added ${r.symbol} to Watchlist`, { type: "success" });
            } catch (err) {
              toast(err.message, { type: "error" });
            }
          },
        }, "+ Watch"),
        el("button", {
          type: "button",
          class: "btn btn-secondary btn-xs",
          onclick: () => {
            navigate("#/new");
            setTimeout(() => startAnalysis({ symbol: r.symbol, depth: "standard", asset_type: "stock", use_cache: true }), 60);
          },
        }, "Analyze"),
      ),
    );
  }, [
    (r) => r.symbol, (r) => r.score, null, null, null,
  ]);
}

/* ── Congress Tracker ───────────────────────────────────────────────────── */

async function loadCongress() {
  let data = { available: false, items: [] };
  try {
    data = await fetchJSON("/api/disclosures/congress");
  } catch (_) { data = { available: false, items: [] }; }

  const avail = Boolean(data.available);
  const items = data.items || [];
  $("#disc-cong-unavail").classList.toggle("hidden", avail);
  $("#disc-cong-table-card").classList.toggle("hidden", !avail || !items.length);
  $("#disc-cong-empty").classList.toggle("hidden", !avail || items.length > 0);
  if (!avail) return;

  const table = $("#disc-cong-table");
  makeSortable(table.querySelector("thead"), $("#disc-cong-body"), items, (c) => {
    const cls = c.tx_type === "purchase" ? "badge-buy" : (c.tx_type === "sale" ? "badge-sell" : "badge-neutral");
    return el("tr", {},
      el("td", {}, c.tx_date),
      el("td", {}, c.disclosure_date),
      el("td", { class: "num" }, c.lag_days != null ? `${c.lag_days}d` : "—"),
      el("td", {}, symLink(c.symbol)),
      el("td", {}, c.member),
      el("td", {}, c.chamber),
      el("td", {}, el("span", { class: `rec-badge ${cls}` }, (c.tx_type || "").toUpperCase())),
      el("td", {}, c.amount_range || "—"),
    );
  }, [
    (c) => c.tx_date, (c) => c.disclosure_date, (c) => c.lag_days,
    (c) => c.symbol, (c) => c.member, (c) => c.chamber, (c) => c.tx_type, (c) => c.amount_low,
  ]);
}

function symLink(sym) {
  return el("a", {
    href: `#/report/${sym}`,
    class: "wl-sym",
    onclick: (ev) => { ev.preventDefault(); smartJumpToSymbol(sym); },
  }, sym);
}
