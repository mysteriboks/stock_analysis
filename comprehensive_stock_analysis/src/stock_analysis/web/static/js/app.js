// Router + shell chrome (theme toggle, compact rail, ⌘K palette) — no build step.
import { $, $$ } from "./util.js";
import { initCommandPalette, refreshStatusPill } from "./ui.js";
import { loadHome } from "./home.js";
import { loadMacro } from "./macro.js";
import { initAnalyzeForm, refreshSymbol } from "./analyze.js";
import { renderReport, downloadReportPdf } from "./dashboard.js";
import { renderDossier, initDossierChrome } from "./dossier.js";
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
  home: "view-home",
  macro: "view-macro",
  new: "view-new",
  report: "view-report",
  screener: "view-screener",
  disclosures: "view-disclosures",
  backtest: "view-backtest",
  history: "view-history",
  scorecard: "view-scorecard",
  watchlist: "view-watchlist",
  portfolio: "view-portfolio",
  compare: "view-compare",
  alerts: "view-alerts",
  automation: "view-automation",
  settings: "view-settings",
};

const TITLES = {
  home: "Research Hub",
  macro: "Macro & Factor Regime",
  new: "New Analysis",
  report: "Equity Cockpit",
  screener: "Quantitative Screener",
  disclosures: "Disclosures & Convergence",
  backtest: "Strategy Backtester",
  history: "Past Analyses",
  scorecard: "Recommendation Scorecard",
  watchlist: "Watchlist",
  portfolio: "Portfolio & Factor X-Ray",
  compare: "Compare Stocks",
  alerts: "Alerts Log",
  automation: "Automation & Rules",
  settings: "Settings",
};

function showView(name) {
  for (const id of Object.values(VIEWS)) $("#" + id)?.classList.remove("is-active");
  $("#" + (VIEWS[name] || VIEWS.home))?.classList.add("is-active");
  $$(".sb-link").forEach((a) => a.classList.toggle("is-active", a.dataset.nav === name));
  const titleEl = $("#topbar-title");
  if (titleEl) titleEl.textContent = TITLES[name] || "Equity Lens";
  $("#app")?.classList.remove("sb-open"); // close mobile drawer on navigation
}

function route() {
  const [view, arg] = (location.hash || "#/home").slice(2).split("/");
  if (view === "report" && arg) {
    showView("report");
    renderDossier(arg);
  } else if (view === "macro") {
    showView("macro");
    loadMacro();
  } else if (view === "screener") {
    showView("screener");
    loadScreener();
  } else if (view === "disclosures") {
    showView("disclosures");
    loadDisclosures();
  } else if (view === "backtest") {
    showView("backtest");
    loadBacktest();
  } else if (view === "history") {
    showView("history");
    loadHistory();
  } else if (view === "scorecard") {
    showView("scorecard");
    loadScorecard();
  } else if (view === "watchlist") {
    showView("watchlist");
    loadWatchlist();
  } else if (view === "portfolio") {
    showView("portfolio");
    loadPortfolio();
  } else if (view === "compare") {
    showView("compare");
    loadCompare();
  } else if (view === "alerts") {
    showView("alerts");
    loadAlerts();
  } else if (view === "automation") {
    showView("automation");
    loadAutomation();
  } else if (view === "settings") {
    showView("settings");
  } else if (view === "new") {
    showView("new");
  } else {
    showView("home");
    loadHome();
  }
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

/* ── Compact Sidebar ────────────────────────────────────────────────────── */
function applyCompactSidebar(compact) {
  $("#app")?.classList.toggle("sb-compact", compact);
  const btn = $("#sb-collapse");
  if (btn) btn.textContent = compact ? "›" : "‹";
}

function initChrome() {
  initDossierChrome();
  $$("[data-back]").forEach((b) => b.addEventListener("click", () => (location.hash = "#/history")));
  $("#theme-toggle")?.addEventListener("click", toggleTheme);
  $("#topbar-theme-toggle")?.addEventListener("click", toggleTheme);
  $("#sb-burger")?.addEventListener("click", () => $("#app").classList.toggle("sb-open"));

  const savedCompact = localStorage.getItem("sb_compact") === "1";
  applyCompactSidebar(savedCompact);
  const toggleCompact = () => {
    const next = !$("#app")?.classList.contains("sb-compact");
    localStorage.setItem("sb_compact", next ? "1" : "0");
    applyCompactSidebar(next);
    window.dispatchEvent(new CustomEvent("resize"));
  };
  $("#sb-collapse")?.addEventListener("click", toggleCompact);
  window.addEventListener("keydown", (e) => {
    const tag = (e.target?.tagName || "").toLowerCase();
    if (e.key === "[" && !e.metaKey && !e.ctrlKey && !["input", "textarea", "select"].includes(tag)) {
      toggleCompact();
    }
  });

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
  initCommandPalette();
  initAnalyzeForm();
  initSettings();
  refreshStatusPill();
  route();
});
