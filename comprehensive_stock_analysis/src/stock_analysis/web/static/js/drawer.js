// Slide-over Ticker Quick-View Drawer — connects Watchlist, Portfolio, Scorecard, and Alerts.
import { $, el, fetchJSON, fmtNum, fmtMoney, fmtCompact, badgeClass, navigate, sparkline, theme, timeAgo } from "./util.js";
import { refreshSymbol } from "./analyze.js";
import { openCompareWith } from "./compare.js";
import { toast } from "./ui.js";

let activeBackdrop = null;
let keyHandler = null;

function closeDrawer() {
  if (activeBackdrop) {
    activeBackdrop.remove();
    activeBackdrop = null;
  }
  if (keyHandler) {
    window.removeEventListener("keydown", keyHandler);
    keyHandler = null;
  }
}

export async function openTickerDrawer(symbol) {
  const sym = (symbol || "").trim().toUpperCase();
  if (!sym) return;
  closeDrawer();

  const body = el("div", { class: "drawer-body" },
    el("div", { class: "skeleton sk-card" }),
    el("div", { class: "skeleton", style: "height:90px" }));

  const titleSym = el("div", { class: "drawer-sym" }, sym);
  const titleName = el("div", { class: "drawer-name" }, "Loading details…");
  const closeBtn = el("button", {
    type: "button",
    class: "icon-btn",
    "aria-label": "Close drawer",
    onclick: closeDrawer,
  }, "×");

  const drawer = el("aside", { class: "drawer", role: "dialog", "aria-label": `${sym} quick view` },
    el("div", { class: "drawer-head" },
      el("div", {}, titleSym, titleName),
      closeBtn),
    body);

  const backdrop = el("div", { class: "drawer-backdrop" }, drawer);
  backdrop.addEventListener("click", (e) => { if (e.target === backdrop) closeDrawer(); });
  keyHandler = (e) => { if (e.key === "Escape") closeDrawer(); };
  window.addEventListener("keydown", keyHandler);
  document.body.append(backdrop);
  activeBackdrop = backdrop;

  const [histRes, chartRes] = await Promise.all([
    fetchJSON("/api/history").catch(() => ({ items: [] })),
    fetchJSON(`/api/reports/${encodeURIComponent(sym)}/chart`).catch(() => null),
  ]);

  if (activeBackdrop !== backdrop) return;

  const histItem = (histRes.items || []).find((it) => it.symbol === sym) || null;
  const company = chartRes?.company || {};
  const stats = chartRes?.key_stats || {};
  const name = company.name || histItem?.name || "";
  const sector = [company.sector || histItem?.sector, company.industry].filter(Boolean).join(" · ");
  titleName.textContent = [name, sector].filter(Boolean).join(" · ") || "No saved report yet";

  body.innerHTML = "";

  const rec = histItem?.recommendation;
  const price = stats.current_price ?? histItem?.current_price;
  const target = histItem?.target_price;
  const upside = price && target ? ((target - price) / price) * 100 : null;

  body.append(el("div", { style: "display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap" },
    el("div", {},
      el("div", { class: "micro-label" }, "Price"),
      el("div", { class: "hero-price" }, fmtMoney(price))),
    rec ? el("span", { class: "rec-badge " + badgeClass(rec) }, rec.toUpperCase())
      : el("span", { class: "badge badge-neutral" }, "Not analyzed")));

  const sparkVals = histItem?.spark && histItem.spark.length >= 2
    ? histItem.spark
    : (chartRes?.price_history || []).map((p) => p?.close).filter((v) => typeof v === "number");
  if (sparkVals.length >= 2) {
    const cv = el("canvas", { class: "drawer-spark" });
    body.append(cv);
    const up = sparkVals[sparkVals.length - 1] >= sparkVals[0];
    queueMicrotask(() => sparkline(cv, sparkVals, up ? theme().pos : theme().neg));
  }

  const metrics = [
    { k: "Target price", v: fmtMoney(target) },
    { k: "Implied upside", v: upside != null ? `${upside >= 0 ? "+" : ""}${fmtNum(upside, 1)}%` : "—", cls: upside != null ? (upside >= 0 ? "pos" : "neg") : "" },
    { k: "Market cap", v: fmtCompact(stats.market_cap ?? histItem?.market_cap) },
    { k: "P/E", v: fmtNum(stats.pe_ratio ?? histItem?.pe_ratio, 1) },
    { k: "Beta", v: fmtNum(stats.beta ?? histItem?.beta, 2) },
    { k: "Updated", v: histItem?.mtime ? (timeAgo(histItem.mtime) || histItem.mtime.slice(0, 10)) : "—" },
  ];

  body.append(el("div", { class: "tiles", style: "grid-template-columns:1fr 1fr" },
    metrics.map((m) => el("div", { class: "tile" },
      el("div", { class: "k" }, m.k),
      el("div", { class: "v num " + (m.cls || ""), style: "font-size:17px" }, m.v)))));

  const hasReport = !!histItem?.has_html;
  const openBtn = el("button", {
    type: "button",
    class: "btn btn-primary btn-sm",
    disabled: hasReport ? null : "disabled",
    onclick: () => { closeDrawer(); navigate(`#/report/${sym}`); },
  }, "Open Report");

  const refreshBtn = el("button", {
    type: "button",
    class: "btn btn-secondary btn-sm",
    onclick: () => { closeDrawer(); refreshSymbol(sym, chartRes?.asset_type || histItem?.asset_type || "auto"); },
  }, hasReport ? "Refresh Analysis" : "Analyze Now");

  const watchBtn = el("button", {
    type: "button",
    class: "btn btn-secondary btn-sm",
    onclick: async () => {
      try {
        await fetchJSON("/api/watchlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: sym, notes: "" }),
        });
        toast(`Added ${sym} to watchlist`, { tone: "success" });
      } catch (err) {
        toast(err.message, { tone: "error" });
      }
    },
  }, "+ Watchlist");

  const compareBtn = el("button", {
    type: "button",
    class: "btn btn-secondary btn-sm",
    onclick: () => { closeDrawer(); openCompareWith(sym); },
  }, "Compare");

  drawer.append(el("div", { class: "drawer-actions" }, openBtn, refreshBtn, watchBtn, compareBtn));
}
