// Global Command Palette (Ctrl+K / Cmd+K / '/') — jump to views, symbols, or actions.
import { $, el, fetchJSON, navigate } from "./util.js";
import { startAnalysis } from "./analyze.js";

const VIEW_COMMANDS = [
  { group: "Views", title: "New Analysis", sub: "Run a stock or ETF analysis", run: () => navigate("#/new") },
  { group: "Views", title: "History", sub: "Past analysis gallery", run: () => navigate("#/history") },
  { group: "Views", title: "Scorecard", sub: "Recommendation accuracy track record", run: () => navigate("#/scorecard") },
  { group: "Views", title: "Watchlist", sub: "Tracked symbols & live quotes", run: () => navigate("#/watchlist") },
  { group: "Views", title: "Portfolio", sub: "Positions, P&L & transactions", run: () => navigate("#/portfolio") },
  { group: "Views", title: "Compare", sub: "Compare up to 4 symbols", run: () => navigate("#/compare") },
  { group: "Views", title: "Alerts", sub: "Notification settings & alert log", run: () => navigate("#/alerts") },
  { group: "Views", title: "Automation", sub: "Cron schedules & price rules", run: () => navigate("#/automation") },
  { group: "Views", title: "Settings", sub: "LLM provider & model", run: () => navigate("#/settings") },
];

const SYMBOL_RE = /^[A-Z0-9.-]{1,10}$/;

function svgIcon(id) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  use.setAttribute("href", `#${id}`);
  svg.append(use);
  return svg;
}

export function initCommandPalette({ onToggleTheme, onRefreshReport } = {}) {
  let historyCache = null;
  let dlg = null;
  let input = null;
  let list = null;
  let items = [];
  let selectedIdx = 0;

  async function ensureHistory() {
    if (historyCache) return historyCache;
    try {
      const data = await fetchJSON("/api/history");
      historyCache = data.items || [];
    } catch (_) {
      historyCache = [];
    }
    return historyCache;
  }

  window.addEventListener("jobchange", (e) => {
    if (!e.detail?.activeJob) historyCache = null;
  });

  function buildCommands(query) {
    const q = query.trim().toLowerCase();
    const out = [];

    for (const v of VIEW_COMMANDS) {
      if (!q || v.title.toLowerCase().includes(q) || v.sub.toLowerCase().includes(q)) {
        out.push(v);
      }
    }

    const actions = [
      {
        group: "Actions",
        title: "Toggle Light / Dark theme",
        sub: "Switch color appearance",
        run: () => onToggleTheme?.(),
      },
    ];
    const hashMatch = (location.hash || "").match(/^#\/report\/([^/]+)/i);
    if (hashMatch) {
      const sym = decodeURIComponent(hashMatch[1]).toUpperCase();
      actions.push({
        group: "Actions",
        title: `Refresh ${sym} report`,
        sub: "Re-run with fresh market data",
        run: () => onRefreshReport?.(sym),
      });
    }
    for (const a of actions) {
      if (!q || a.title.toLowerCase().includes(q) || a.sub.toLowerCase().includes(q)) {
        out.push(a);
      }
    }

    const syms = (historyCache || [])
      .filter((it) => it.has_html)
      .filter((it) => !q || it.symbol.toLowerCase().includes(q) || (it.name || "").toLowerCase().includes(q))
      .slice(0, 8)
      .map((it) => ({
        group: "Reports",
        title: it.symbol,
        sub: [it.name, it.recommendation ? it.recommendation.toUpperCase() : null].filter(Boolean).join(" · "),
        run: () => navigate(`#/report/${it.symbol}`),
      }));
    out.push(...syms);

    const upper = query.trim().toUpperCase();
    if (upper && SYMBOL_RE.test(upper)) {
      out.push({
        group: "Analyze",
        title: `Analyze ${upper} now`,
        sub: "Queue a standard multi-agent analysis",
        run: () => {
          navigate("#/new");
          setTimeout(() => startAnalysis({ symbol: upper, depth: "standard", asset_type: "auto", use_cache: true }), 40);
        },
      });
    }
    return out;
  }

  function renderList() {
    items = buildCommands(input.value || "");
    if (selectedIdx >= items.length) selectedIdx = Math.max(0, items.length - 1);
    list.innerHTML = "";
    if (!items.length) {
      list.append(el("div", { class: "cmd-empty" }, "No matching views, reports, or tickers."));
      return;
    }

    let currentGroup = null;
    items.forEach((item, idx) => {
      if (item.group !== currentGroup) {
        currentGroup = item.group;
        list.append(el("div", { class: "cmd-group-label" }, currentGroup));
      }
      const btn = el("button", {
        type: "button",
        class: "cmd-item" + (idx === selectedIdx ? " is-selected" : ""),
        onclick: () => execute(idx),
      },
        el("span", {}, item.title),
        item.sub ? el("span", { class: "cmd-item-sub" }, item.sub) : null);
      list.append(btn);
    });
    const activeEl = list.querySelector(".cmd-item.is-selected");
    activeEl?.scrollIntoView({ block: "nearest" });
  }

  function execute(idx) {
    const item = items[idx];
    if (!item) return;
    close();
    item.run();
  }

  function close() {
    if (!dlg) return;
    try { dlg.close(); } catch (_) { /* noop */ }
    dlg.remove();
    dlg = null;
  }

  async function open() {
    if (dlg) return;
    selectedIdx = 0;
    input = el("input", {
      type: "search",
      class: "cmd-input",
      placeholder: "Jump to a view, report, or enter a ticker to analyze…",
      autocomplete: "off",
    });
    list = el("div", { class: "cmd-list" });
    dlg = el("dialog", { class: "cmd-palette" },
      el("div", { class: "cmd-input-wrap" }, svgIcon("ic-search"), input, el("kbd", { class: "kbd" }, "ESC")),
      list);

    dlg.addEventListener("cancel", (e) => { e.preventDefault(); close(); });
    dlg.addEventListener("click", (e) => { if (e.target === dlg) close(); });
    input.addEventListener("input", () => { selectedIdx = 0; renderList(); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        if (items.length) { selectedIdx = (selectedIdx + 1) % items.length; renderList(); }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (items.length) { selectedIdx = (selectedIdx - 1 + items.length) % items.length; renderList(); }
      } else if (e.key === "Enter") {
        e.preventDefault();
        execute(selectedIdx);
      }
    });

    document.body.append(dlg);
    dlg.showModal();
    renderList();
    input.focus();
    await ensureHistory();
    if (dlg) renderList();
  }

  $("#cmd-trigger")?.addEventListener("click", open);
  $("#cmd-trigger-mobile")?.addEventListener("click", open);
  window.addEventListener("keydown", (e) => {
    const tag = (document.activeElement?.tagName || "").toUpperCase();
    const editing = ["INPUT", "TEXTAREA", "SELECT"].includes(tag) || document.activeElement?.isContentEditable;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      dlg ? close() : open();
    } else if (e.key === "/" && !editing && !dlg) {
      e.preventDefault();
      open();
    }
  });
}
