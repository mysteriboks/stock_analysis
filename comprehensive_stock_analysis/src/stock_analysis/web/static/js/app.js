// Router + shell chrome (theme toggle, mobile drawer, refresh) — no build step.
import { $, $$ } from "./util.js";
import { initAnalyzeForm, refreshSymbol } from "./analyze.js";
import { renderReport, downloadReportPdf } from "./dashboard.js";
import { loadHistory } from "./history.js";
import { loadScreener } from "./screener.js";
import { loadDisclosures } from "./disclosures.js";
import { loadBacktest } from "./backtest.js";
import { loadScorecard } from "./scorecard.js";
import { loadWatchlist } from "./watchlist.js";
import { loadPortfolio } from "./portfolio.js";
import { loadCompare } from "./compare.js";
import { loadAlerts } from "./alerts.js";
import { loadAutomation } from "./automation.js";
import { initSettings } from "./settings.js";

const VIEWS = {
  new: "view-new", report: "view-report", screener: "view-screener", disclosures: "view-disclosures",
  backtest: "view-backtest", history: "view-history",
  scorecard: "view-scorecard",
  watchlist: "view-watchlist", portfolio: "view-portfolio", compare: "view-compare",
  alerts: "view-alerts", automation: "view-automation",
  settings: "view-settings",
};

function showView(name) {
  for (const id of Object.values(VIEWS)) $("#" + id)?.classList.remove("is-active");
  $("#" + (VIEWS[name] || VIEWS.new))?.classList.add("is-active");
  $$(".sb-link").forEach((a) => a.classList.toggle("is-active", a.dataset.nav === name));
  $("#app")?.classList.remove("sb-open"); // close mobile drawer on navigation
}

function route() {
  const [view, arg] = (location.hash || "#/new").slice(2).split("/");
  if (view === "report" && arg) { showView("report"); renderReport(arg); }
  else if (view === "screener") { showView("screener"); loadScreener(); }
  else if (view === "disclosures") { showView("disclosures"); loadDisclosures(); }
  else if (view === "backtest") { showView("backtest"); loadBacktest(); }
  else if (view === "history") { showView("history"); loadHistory(); }
  else if (view === "scorecard") { showView("scorecard"); loadScorecard(); }
  else if (view === "watchlist") { showView("watchlist"); loadWatchlist(); }
  else if (view === "portfolio") { showView("portfolio"); loadPortfolio(); }
  else if (view === "compare") { showView("compare"); loadCompare(); }
  else if (view === "alerts") { showView("alerts"); loadAlerts(); }
  else if (view === "automation") { showView("automation"); loadAutomation(); }
  else if (view === "settings") { showView("settings"); }
  else showView("new");
}

/* ── Theme ──────────────────────────────────────────────────────────────── */
function syncThemeUI() {
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  $(".ic-sun")?.classList.toggle("hidden", dark);
  $(".ic-moon")?.classList.toggle("hidden", !dark);
  const lbl = $(".tt-label");
  if (lbl) lbl.textContent = dark ? "Light mode" : "Dark mode";
}
function toggleTheme() {
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  const next = dark ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  localStorage.setItem("theme", next);
  syncThemeUI();
  window.dispatchEvent(new CustomEvent("themechange"));
}

function initChrome() {
  $$("[data-back]").forEach((b) => b.addEventListener("click", () => (location.hash = "#/history")));
  $$(".tab").forEach((t) =>
    t.addEventListener("click", () => {
      $$(".tab").forEach((x) => x.classList.toggle("is-active", x === t));
      $("#tab-overview").classList.toggle("hidden", t.dataset.tab !== "overview");
      $("#tab-full").classList.toggle("hidden", t.dataset.tab !== "full");
    })
  );
  $("#theme-toggle")?.addEventListener("click", toggleTheme);
  $("#sb-burger")?.addEventListener("click", () => $("#app").classList.toggle("sb-open"));
  $("#report-refresh")?.addEventListener("click", (e) => {
    const btn = e.currentTarget;
    if (btn.dataset.symbol) refreshSymbol(btn.dataset.symbol, btn.dataset.asset);
  });
  $("#report-pdf")?.addEventListener("click", (e) => {
    const symbol = e.currentTarget.dataset.symbol;
    if (symbol) downloadReportPdf(symbol);
  });
  syncThemeUI();
}

window.addEventListener("hashchange", route);
window.addEventListener("DOMContentLoaded", () => {
  initChrome();
  initAnalyzeForm();
  initSettings();
  route();
});
