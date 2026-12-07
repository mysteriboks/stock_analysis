// Router + shell chrome (theme toggle, mobile drawer, job pill, palette) — no build step.
import { $, $$, el, navigate } from "./util.js";
import { initAnalyzeForm, refreshSymbol, cancelJob } from "./analyze.js";
import { renderReport, downloadReportPdf } from "./dashboard.js";
import { loadHistory } from "./history.js";
import { loadScorecard } from "./scorecard.js";
import { loadWatchlist } from "./watchlist.js";
import { loadPortfolio } from "./portfolio.js";
import { loadCompare } from "./compare.js";
import { loadAlerts } from "./alerts.js";
import { loadAutomation } from "./automation.js";
import { initSettings } from "./settings.js";
import { initCommandPalette } from "./commandPalette.js";

const VIEWS = {
  new: "view-new", report: "view-report", history: "view-history",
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
export function syncReportFrameTheme() {
  const frame = $("#report-frame");
  if (!frame) return;
  const active = document.documentElement.getAttribute("data-theme") || "light";
  try {
    frame.contentDocument?.documentElement?.setAttribute("data-theme", active);
  } catch (_) { /* sandbox/cross-origin guard */ }
}

function syncThemeUI() {
  const dark = document.documentElement.getAttribute("data-theme") === "dark";
  $(".ic-sun")?.classList.toggle("hidden", dark);
  $(".ic-moon")?.classList.toggle("hidden", !dark);
  const lbl = $(".tt-label");
  if (lbl) lbl.textContent = dark ? "Light mode" : "Dark mode";
  syncReportFrameTheme();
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
  $("#report-frame")?.addEventListener("load", syncReportFrameTheme);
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
  initJobPill();
  initCommandPalette({
    onToggleTheme: toggleTheme,
    onRefreshReport: (sym) => refreshSymbol(sym, $("#report-refresh")?.dataset.asset || "auto"),
  });
}

function initJobPill() {
  const pill = $("#job-pill");
  const mobilePill = $("#job-pill-mobile");
  window.addEventListener("jobchange", (e) => {
    const { activeJob, queueCount } = e.detail || {};
    if (!activeJob) {
      pill?.classList.add("hidden");
      mobilePill?.classList.add("hidden");
      if (pill) pill.innerHTML = "";
      if (mobilePill) mobilePill.innerHTML = "";
      return;
    }
    const pct = Math.max(4, Math.round((activeJob.progress || 0) * 100));
    const stage = activeJob.state === "queued" && activeJob.queue_position > 0
      ? `Queued (${activeJob.queue_position} ahead)`
      : (activeJob.stage || activeJob.state || "Running");

    if (pill) {
      pill.innerHTML = "";
      const cancelBtn = el("button", {
        type: "button",
        class: "job-pill-cancel",
        title: `Cancel ${activeJob.symbol}`,
        onclick: (ev) => { ev.stopPropagation(); cancelJob(activeJob.id); },
      }, "×");
      pill.append(
        el("div", { class: "job-pill-top" },
          el("span", { class: "job-pill-dot" }),
          el("span", { class: "job-pill-sym" }, activeJob.symbol),
          queueCount > 0 ? el("span", { class: "job-pill-q" }, `+${queueCount}`) : null,
          cancelBtn),
        el("div", { class: "job-pill-stage" }, `${stage} · ${pct}%`),
        el("div", { class: "job-pill-track" },
          el("div", { class: "job-pill-bar", style: `width:${pct}%` })));
      pill.onclick = () => navigate("#/new");
      pill.classList.remove("hidden");
    }

    if (mobilePill) {
      mobilePill.innerHTML = "";
      mobilePill.append(
        el("span", { class: "job-pill-dot" }),
        document.createTextNode(`${activeJob.symbol} ${pct}%`));
      mobilePill.onclick = () => navigate("#/new");
      mobilePill.classList.remove("hidden");
    }
  });
}

window.addEventListener("hashchange", route);
window.addEventListener("DOMContentLoaded", () => {
  initChrome();
  initAnalyzeForm();
  initSettings();
  route();
});
