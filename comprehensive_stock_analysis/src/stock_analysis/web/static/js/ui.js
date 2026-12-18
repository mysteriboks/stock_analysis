// Shared UI primitives: toasts, accessible modals, CSV export,
// score meters, forensic traffic lights, Smart Jump, and ⌘K Command Palette.
import { $, el, fetchJSON, fmtNum, navigate } from "./util.js";

const _HIST_TTL_MS = 60_000;
let _histCache = { ts: 0, symbols: new Set() };
let _cmdData = { ts: 0, tickers: [], presets: [], models: [] };

export function sicToSector(sic) {
  const n = Number.parseInt(String(sic || "").slice(0, 2), 10);
  if (!Number.isFinite(n)) return "Other";
  if (n >= 10 && n <= 14) return "Energy & Mining";
  if (n >= 15 && n <= 17) return "Industrials";
  if (n >= 20 && n <= 21) return "Consumer Staples";
  if (n >= 22 && n <= 27) return "Consumer & Media";
  if (n === 28) return "Healthcare & Chem";
  if (n === 29) return "Energy";
  if (n >= 30 && n <= 34) return "Materials & Mfg";
  if (n === 35 || n === 36) return "Technology & Equip";
  if (n === 37) return "Industrials & Auto";
  if (n === 38) return "MedTech & Instruments";
  if (n === 39) return "Consumer Goods";
  if (n >= 40 && n <= 47) return "Transportation";
  if (n === 48) return "Telecom & Media";
  if (n === 49) return "Utilities";
  if (n >= 50 && n <= 59) return "Retail & Consumer";
  if (n >= 60 && n <= 67) return "Financials & Real Estate";
  if (n === 73) return "Software & Services";
  if (n >= 70 && n <= 79) return "Services & Tech";
  if (n === 80) return "Healthcare";
  if (n >= 81 && n <= 89) return "Business Services";
  return "Other";
}

export function scoreTier(score) {
  const v = Number(score);
  if (!Number.isFinite(v)) return "mid";
  if (v >= 80) return "strong";
  if (v >= 60) return "good";
  if (v >= 40) return "mid";
  return "weak";
}

export function scoreMeter(score) {
  if (score === null || score === undefined || Number.isNaN(Number(score))) {
    return el("span", { class: "muted" }, "—");
  }
  const v = Math.max(0, Math.min(100, Number(score)));
  const tier = scoreTier(v);
  return el(
    "div",
    { class: "score-meter" },
    el(
      "div",
      { class: "score-meter-track" },
      el("div", {
        class: `score-meter-fill is-${tier}`,
        style: `width:${v.toFixed(0)}%`,
      })
    ),
    el("span", { class: `score-pill is-${tier} num` }, fmtNum(v, 1))
  );
}

export function forensicDots({ piotroski_f, altman_z, beneish_m }) {
  const items = [];
  if (piotroski_f !== null && piotroski_f !== undefined) {
    const f = Number(piotroski_f);
    const cls = f >= 7 ? "is-pos" : f <= 3 ? "is-neg" : "is-warn";
    items.push(
      el(
        "span",
        {
          class: `fdot ${cls} num`,
          title: `Piotroski F-Score: ${f}/9 (>=7 strong, <=3 weak)`,
        },
        `F:${f}`
      )
    );
  }
  if (altman_z !== null && altman_z !== undefined && !Number.isNaN(Number(altman_z))) {
    const z = Number(altman_z);
    const cls = z > 2.99 ? "is-pos" : z < 1.81 ? "is-neg" : "is-warn";
    items.push(
      el(
        "span",
        {
          class: `fdot ${cls} num`,
          title: `Altman Z-Score: ${z.toFixed(2)} (>2.99 safe, <1.81 distress)`,
        },
        `Z:${z.toFixed(1)}`
      )
    );
  }
  if (beneish_m !== null && beneish_m !== undefined && !Number.isNaN(Number(beneish_m))) {
    const m = Number(beneish_m);
    const cls = m > -1.78 ? "is-neg" : "is-pos";
    items.push(
      el(
        "span",
        {
          class: `fdot ${cls} num`,
          title: `Beneish M-Score: ${m.toFixed(2)} (>-1.78 manipulation flag)`,
        },
        `M:${m.toFixed(1)}`
      )
    );
  }
  if (!items.length) return el("span", { class: "muted" }, "—");
  return el("div", { class: "forensic-dots" }, ...items);
}

/* ── Toasts ──────────────────────────────────────────────────────────────── */

function ensureToastStack() {
  let stack = $("#toast-stack");
  if (!stack) {
    stack = el("div", {
      id: "toast-stack",
      class: "toast-stack",
      role: "status",
      "aria-live": "polite",
    });
    document.body.append(stack);
  }
  return stack;
}

export function toast(message, { type = "info", duration = 3400 } = {}) {
  const stack = ensureToastStack();
  const node = el(
    "div",
    { class: `toast toast-${type}` },
    el("span", { class: "toast-msg" }, String(message)),
    el(
      "button",
      {
        type: "button",
        class: "toast-close",
        "aria-label": "Dismiss",
        onclick: () => node.remove(),
      },
      "✕"
    )
  );
  stack.append(node);
  if (duration > 0) {
    setTimeout(() => {
      node.classList.add("is-leaving");
      setTimeout(() => node.remove(), 200);
    }, duration);
  }
  return node;
}

/* ── Accessible Modals (replaces prompt / confirm) ───────────────────────── */

export function confirmModal({
  title = "Confirm",
  message = "Are you sure?",
  confirmLabel = "Confirm",
  danger = false,
} = {}) {
  return new Promise((resolve) => {
    const close = (val) => {
      window.removeEventListener("keydown", onKey);
      backdrop.remove();
      resolve(val);
    };
    const onKey = (e) => {
      if (e.key === "Escape") close(false);
      else if (e.key === "Enter") close(true);
    };
    const backdrop = el(
      "div",
      {
        class: "ui-modal-backdrop",
        onclick: (e) => {
          if (e.target === backdrop) close(false);
        },
      },
      el(
        "div",
        { class: "ui-modal-card", role: "dialog", "aria-modal": "true" },
        el("h3", { class: "ui-modal-title" }, title),
        el("p", { class: "ui-modal-body" }, message),
        el(
          "div",
          { class: "ui-modal-actions" },
          el(
            "button",
            { type: "button", class: "btn btn-ghost btn-sm", onclick: () => close(false) },
            "Cancel"
          ),
          el(
            "button",
            {
              type: "button",
              class: `btn btn-sm ${danger ? "btn-danger" : "btn-primary"}`,
              onclick: () => close(true),
            },
            confirmLabel
          )
        )
      )
    );
    document.body.append(backdrop);
    window.addEventListener("keydown", onKey);
  });
}

export function promptModal({
  title = "Save",
  label = "Name",
  defaultValue = "",
  placeholder = "",
  confirmLabel = "Save",
} = {}) {
  return new Promise((resolve) => {
    const input = el("input", {
      type: "text",
      class: "ui-modal-input",
      value: defaultValue,
      placeholder,
    });
    const close = (val) => {
      window.removeEventListener("keydown", onKey);
      backdrop.remove();
      resolve(val);
    };
    const submit = () => {
      const v = input.value.trim();
      close(v || null);
    };
    const onKey = (e) => {
      if (e.key === "Escape") close(null);
      else if (e.key === "Enter") {
        e.preventDefault();
        submit();
      }
    };
    const backdrop = el(
      "div",
      {
        class: "ui-modal-backdrop",
        onclick: (e) => {
          if (e.target === backdrop) close(null);
        },
      },
      el(
        "div",
        { class: "ui-modal-card", role: "dialog", "aria-modal": "true" },
        el("h3", { class: "ui-modal-title" }, title),
        el("label", { class: "ui-modal-label" }, label),
        input,
        el(
          "div",
          { class: "ui-modal-actions" },
          el(
            "button",
            { type: "button", class: "btn btn-ghost btn-sm", onclick: () => close(null) },
            "Cancel"
          ),
          el(
            "button",
            { type: "button", class: "btn btn-primary btn-sm", onclick: submit },
            confirmLabel
          )
        )
      )
    );
    document.body.append(backdrop);
    window.addEventListener("keydown", onKey);
    setTimeout(() => {
      input.focus();
      input.select();
    }, 20);
  });
}

/* ── CSV Export ──────────────────────────────────────────────────────────── */

function csvEscape(val) {
  if (val === null || val === undefined) return "";
  const s = String(val);
  if (/[",\n\r]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
  return s;
}

export function exportTableCsv(filename, headers, rows) {
  const lines = [
    headers.map(csvEscape).join(","),
    ...rows.map((r) => r.map(csvEscape).join(",")),
  ];
  const blob = new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8;" });
  const url = URL.createObjectURL(blob);
  const a = el("a", { href: url, download: filename });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  toast(`Exported ${rows.length} rows to ${filename}`, { type: "success" });
}

/* ── Smart Jump (Report Overview if analyzed, else Screener Audit Drawer) ── */

async function getAnalyzedSymbols() {
  const now = Date.now();
  if (now - _histCache.ts < _HIST_TTL_MS && _histCache.symbols.size) {
    return _histCache.symbols;
  }
  try {
    const hist = await fetchJSON("/api/history");
    const syms = new Set(
      (hist.items || []).map((i) => String(i.symbol || "").toUpperCase()).filter(Boolean)
    );
    _histCache = { ts: now, symbols: syms };
    return syms;
  } catch (_) {
    return _histCache.symbols;
  }
}

export function invalidateHistoryCache() {
  _histCache.ts = 0;
}

export async function smartJumpToSymbol(symbol) {
  const sym = String(symbol || "").trim().toUpperCase();
  if (!sym) return;
  navigate(`#/report/${encodeURIComponent(sym)}`);
}

/* ── Sidebar Status Pill ─────────────────────────────────────────────────── */

let _globalJobStream = null;

export async function refreshStatusPill() {
  const pill = $("#sb-status-pill");
  if (!pill) return;
  try {
    const [qRes, hRes] = await Promise.allSettled([
      fetchJSON("/api/quant/status"),
      fetchJSON("/api/health"),
    ]);
    const q = qRes.status === "fulfilled" ? qRes.value : null;
    const h = hRes.status === "fulfilled" ? hRes.value : null;
    if (h?.active_job_id) {
      pill.textContent = "Analysis running…";
      pill.classList.add("is-busy");
    } else if (q?.latest_snapshot?.date) {
      const cnt = q.latest_snapshot.row_count || q.universe_active || "";
      pill.textContent = `Snapshot ${q.latest_snapshot.date}${cnt ? ` · ${cnt}` : ""}`;
      pill.classList.remove("is-busy");
    } else {
      pill.textContent = "Snapshot not built";
      pill.classList.remove("is-busy");
    }
  } catch (_) {
    pill.textContent = "Local single-user";
  }

  if (typeof EventSource !== "undefined" && !_globalJobStream) {
    try {
      const es = new EventSource("/api/jobs/stream");
      _globalJobStream = es;
      es.addEventListener("job_state", (ev) => {
        try {
          const d = JSON.parse(ev.data);
          if (d?.symbol && d.state === "running") {
            pill.textContent = `Running ${d.symbol}…`;
            pill.classList.add("is-busy");
          }
        } catch (_) {}
      });
      es.addEventListener("job_done", () => {
        setTimeout(() => refreshStatusPill(), 250);
      });
      es.onerror = () => {
        es.close();
        _globalJobStream = null;
      };
    } catch (_) {}
  }
}

/* ── Global ⌘K Command Palette ───────────────────────────────────────────── */

const ROUTE_ITEMS = [
  { kind: "View", title: "Home — Research Briefing", hash: "#/home", sub: "Landing hub" },
  { kind: "View", title: "Macro & Factor Regime", hash: "#/macro", sub: "Yield curve, VIX, 11-sector rotation & style spreads" },
  { kind: "View", title: "Quantitative Screener", hash: "#/screener", sub: "Score & Universe Map" },
  { kind: "View", title: "Disclosures & Convergence", hash: "#/disclosures", sub: "Form 4, 13F, Congress" },
  { kind: "View", title: "Strategy Backtester", hash: "#/backtest", sub: "PIT simulation & validation" },
  { kind: "View", title: "New AI Analysis", hash: "#/new", sub: "Run multi-agent report" },
  { kind: "View", title: "Past Analyses History", hash: "#/history", sub: "Saved reports gallery" },
  { kind: "View", title: "Compare Stocks", hash: "#/compare", sub: "Side-by-side price & ratios" },
  { kind: "View", title: "Recommendation Scorecard", hash: "#/scorecard", sub: "90-day forward accuracy" },
  { kind: "View", title: "Portfolio & Factor X-Ray", hash: "#/portfolio", sub: "Holdings, Drift & TLH" },
  { kind: "View", title: "Watchlist", hash: "#/watchlist", sub: "Tracked tickers" },
  { kind: "View", title: "Alerts Log", hash: "#/alerts", sub: "Triggered alerts" },
  { kind: "View", title: "Automation & Rules", hash: "#/automation", sub: "Schedules & price/factor rules" },
  { kind: "View", title: "Settings & Providers", hash: "#/settings", sub: "API keys & alerts" },
];

async function ensureCmdIndex() {
  const now = Date.now();
  if (now - _cmdData.ts < 120_000 && (_cmdData.presets.length || _cmdData.tickers.length)) {
    return _cmdData;
  }
  const [pRes, mRes, sRes] = await Promise.allSettled([
    fetchJSON("/api/screener/presets"),
    fetchJSON("/api/screener/models"),
    fetchJSON("/api/screener/score", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset_id: "weighted_ranking", limit: 600 }),
    }),
  ]);
  _cmdData = {
    ts: now,
    presets: pRes.status === "fulfilled" ? pRes.value.items || [] : [],
    models:
      mRes.status === "fulfilled"
        ? Array.isArray(mRes.value)
          ? mRes.value
          : mRes.value.items || []
        : [],
    tickers: sRes.status === "fulfilled" ? sRes.value.items || [] : [],
  };
  return _cmdData;
}

export function initCommandPalette() {
  const trigger = $("#cmd-trigger");
  if (!trigger) return;

  let overlay = null;
  let activeIdx = 0;
  let results = [];

  const close = () => {
    if (overlay) {
      overlay.remove();
      overlay = null;
    }
  };

  const runItem = (item) => {
    close();
    if (item.action) item.action();
    else if (item.hash) navigate(item.hash);
  };

  const open = async () => {
    if (overlay) {
      close();
      return;
    }
    const input = el("input", {
      type: "search",
      class: "cmd-input",
      placeholder: "Jump to ticker, preset, view, or type an NL screen query…",
      autocomplete: "off",
    });
    const list = el("div", { class: "cmd-list" });
    overlay = el(
      "div",
      {
        class: "ui-modal-backdrop cmd-backdrop",
        onclick: (e) => {
          if (e.target === overlay) close();
        },
      },
      el(
        "div",
        { class: "cmd-card", role: "dialog", "aria-modal": "true" },
        el("div", { class: "cmd-input-wrap" }, input, el("kbd", { class: "cmd-kbd" }, "Esc")),
        list
      )
    );
    document.body.append(overlay);
    input.focus();

    const idx = await ensureCmdIndex();

    const renderList = () => {
      const q = input.value.trim();
      const ql = q.toLowerCase();
      const qu = q.toUpperCase();
      results = [];

      // Tickers (exact prefix first, then name match)
      const tickerMatches = ql
        ? idx.tickers
            .filter(
              (t) =>
                t.ticker.startsWith(qu) ||
                t.name.toLowerCase().includes(ql)
            )
            .slice(0, 6)
        : idx.tickers.slice(0, 4);

      for (const t of tickerMatches) {
        results.push({
          kind: "Equity",
          title: `${t.ticker} — ${t.name}`,
          sub: `Score ${fmtNum(t.composite_score, 1)} (#${t.rank})`,
          action: () => smartJumpToSymbol(t.ticker),
        });
      }

      // Presets & saved models
      for (const p of idx.presets) {
        if (!ql || p.name.toLowerCase().includes(ql) || p.id.toLowerCase().includes(ql)) {
          results.push({
            kind: "Preset",
            title: p.name,
            sub: "Scoring methodology",
            action: () => {
              sessionStorage.setItem("pending_nl_query", p.name);
              navigate("#/screener");
            },
          });
        }
      }
      for (const m of idx.models) {
        if (!ql || m.name.toLowerCase().includes(ql)) {
          results.push({
            kind: "Model",
            title: m.name,
            sub: "Saved custom model",
            action: () => {
              sessionStorage.setItem("pending_saved_model", m.id);
              navigate("#/screener");
            },
          });
        }
      }

      // Views
      for (const v of ROUTE_ITEMS) {
        if (!ql || v.title.toLowerCase().includes(ql) || v.sub.toLowerCase().includes(ql)) {
          results.push(v);
        }
      }

      results = results.slice(0, 10);

      if (q.length >= 2) {
        results.push({
          kind: "NL Search",
          title: `Ask Screener: "${q}"`,
          sub: "Parse into FilterAST chips",
          action: () => {
            sessionStorage.setItem("pending_nl_query", q);
            navigate("#/screener");
          },
        });
      }

      if (activeIdx >= results.length) activeIdx = 0;
      list.innerHTML = "";
      if (!results.length) {
        list.append(el("div", { class: "cmd-empty muted" }, "No matches found."));
        return;
      }
      results.forEach((it, i) => {
        const row = el(
          "button",
          {
            type: "button",
            class: `cmd-item ${i === activeIdx ? "is-selected" : ""}`,
            onclick: () => runItem(it),
          },
          el("span", { class: "cmd-kind" }, it.kind),
          el("span", { class: "cmd-title" }, it.title),
          el("span", { class: "cmd-sub muted" }, it.sub || "")
        );
        list.append(row);
      });
    };

    input.addEventListener("input", () => {
      activeIdx = 0;
      renderList();
    });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        close();
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        activeIdx = results.length ? (activeIdx + 1) % results.length : 0;
        renderList();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        activeIdx = results.length ? (activeIdx - 1 + results.length) % results.length : 0;
        renderList();
      } else if (e.key === "Enter" && results[activeIdx]) {
        e.preventDefault();
        runItem(results[activeIdx]);
      }
    });
    renderList();
  };

  trigger.addEventListener("click", open);
  window.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      open();
    }
  });
}
