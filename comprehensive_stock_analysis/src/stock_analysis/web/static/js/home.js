// Research Home Hub (#/home): morning briefing with Hero NL search,
// KPI strip, Smart-Money Convergence, Top Ranked Leaders, C-Suite Insider Buys,
// and Recent AI Analyses.
import {
  $,
  badgeClass,
  el,
  fetchJSON,
  fmtCompact,
  fmtMoney,
  fmtNum,
  navigate,
  timeAgo,
} from "./util.js";
import { scoreMeter, smartJumpToSymbol } from "./ui.js";

const STARTER_QUERIES = [
  "Magic Formula",
  "Quality Compounders",
  "Technology",
  "Low Volatility",
  "GARP",
];

function dotCell(active, title) {
  return el("span", {
    class: `conv-dot ${active ? "is-on" : ""}`,
    title,
  });
}

function submitHeroQuery(raw) {
  const q = String(raw || "").trim();
  if (!q) return;
  if (/^[A-Za-z]{1,6}(?:\.[A-Za-z]{1,2})?$/.test(q)) {
    smartJumpToSymbol(q.toUpperCase());
    return;
  }
  sessionStorage.setItem("pending_nl_query", q);
  navigate("#/screener");
}

function renderHero(snapMeta) {
  const input = el("input", {
    id: "home-nl-input",
    type: "search",
    class: "home-hero-input",
    placeholder: "Jump to a ticker (AAPL) or ask a screen (e.g. tech with ROIC > 20% and insider buys)…",
    autocomplete: "off",
  });
  const form = el(
    "form",
    {
      id: "home-nl-form",
      class: "home-hero-form",
      onsubmit: (e) => {
        e.preventDefault();
        submitHeroQuery(input.value);
      },
    },
    input,
    el("button", { type: "submit", class: "btn btn-primary" }, "Explore →")
  );
  const chips = el(
    "div",
    { class: "home-starter-chips" },
    el("span", { class: "muted", style: "font-size:12px" }, "Try:"),
    ...STARTER_QUERIES.map((q) =>
      el(
        "button",
        {
          type: "button",
          class: "pill-btn",
          onclick: () => submitHeroQuery(q),
        },
        q
      )
    )
  );
  const snapLabel = snapMeta?.date
    ? `Snapshot ${snapMeta.date} · ${snapMeta.row_count || 0} ranked equities`
    : "Deterministic Quant Store + Multi-Agent AI";

  return el(
    "div",
    { class: "panel home-hero" },
    el(
      "div",
      { class: "home-hero-top" },
      el(
        "div",
        {},
        el("h1", { class: "page-title" }, "Equity Research Hub"),
        el("p", { class: "page-sub" }, snapLabel)
      ),
      el(
        "div",
        { class: "home-hero-cta" },
        el(
          "button",
          { type: "button", class: "btn btn-secondary btn-sm", onclick: () => navigate("#/screener") },
          "Open Screener"
        ),
        el(
          "button",
          { type: "button", class: "btn btn-secondary btn-sm", onclick: () => navigate("#/backtest") },
          "Run Backtest"
        )
      )
    ),
    form,
    chips
  );
}

function renderKpiStrip({ quant, conv, port, bt }) {
  const snap = quant?.latest_snapshot;
  const univVal = snap?.row_count ? `${snap.row_count} stocks` : `${quant?.universe_active || 0} active`;
  const univSub = snap?.date ? `As of ${snap.date}` : "Run build-snapshot";

  const convItems = conv?.items || [];
  const convVal = `${convItems.length} signals`;
  const topSym = convItems[0]?.symbol ? `Top: ${convItems[0].symbol} (${convItems[0].score}/4)` : "60d window";

  const portVal =
    port && port.total_market_value > 0 ? fmtMoney(port.total_market_value) : "No holdings";
  const portSub =
    port && port.total_market_value > 0
      ? `Unrealized ${port.total_unrealized_pnl >= 0 ? "+" : ""}${fmtMoney(port.total_unrealized_pnl)}`
      : "Add transactions in Portfolio";

  const btVal = bt?.ready ? `${bt.pit_months} months` : "Not built";
  const btSub = bt?.ready ? `${bt.start_month} → ${bt.end_month}` : "Run build-pit-store";

  return el(
    "div",
    { class: "tiles home-kpis" },
    el(
      "div",
      { class: "tile clickable", onclick: () => navigate("#/screener") },
      el("div", { class: "k" }, "Active Universe"),
      el("div", { class: "v num" }, univVal),
      el("div", { class: "muted", style: "font-size:12px" }, univSub)
    ),
    el(
      "div",
      { class: "tile clickable", onclick: () => navigate("#/disclosures") },
      el("div", { class: "k" }, "Convergence (≥2/4)"),
      el("div", { class: "v num" }, convVal),
      el("div", { class: "muted", style: "font-size:12px" }, topSym)
    ),
    el(
      "div",
      { class: "tile clickable", onclick: () => navigate("#/portfolio") },
      el("div", { class: "k" }, "Portfolio Value"),
      el("div", { class: "v num" }, portVal),
      el("div", { class: "muted", style: "font-size:12px" }, portSub)
    ),
    el(
      "div",
      { class: "tile clickable", onclick: () => navigate("#/backtest") },
      el("div", { class: "k" }, "PIT Backtest Store"),
      el("div", { class: "v num" }, btVal),
      el("div", { class: "muted", style: "font-size:12px" }, btSub)
    )
  );
}

function convergenceCard(conv) {
  const items = (conv?.items || []).slice(0, 6);
  const body = items.length
    ? el(
        "table",
        { class: "peers home-tbl" },
        el(
          "thead",
          {},
          el(
            "tr",
            {},
            el("th", {}, "Symbol"),
            el("th", {}, "Families (Ins·13F·Cong·Q)"),
            el("th", {}, "Score")
          )
        ),
        el(
          "tbody",
          {},
          ...items.map((r) =>
            el(
              "tr",
              { class: "clickable", onclick: () => smartJumpToSymbol(r.symbol) },
              el("td", {}, el("strong", { class: "wl-sym" }, r.symbol)),
              el(
                "td",
                {},
                el(
                  "div",
                  { class: "conv-dots" },
                  dotCell(r.insider_flag, "Insider cluster"),
                  dotCell(r.super_investor_flag, "13F super investor"),
                  dotCell(r.congress_flag, "Congress trade"),
                  dotCell(r.quant_flag, "Top-decile quant")
                )
              ),
              el(
                "td",
                {},
                el("span", { class: `rec-badge ${r.score >= 3 ? "badge-buy" : "badge-neutral"}` }, `${r.score} / 4`)
              )
            )
          )
        )
      )
    : el("p", { class: "muted" }, "No multi-family convergence signals computed yet.");

  return el(
    "div",
    { class: "panel" },
    el(
      "div",
      { class: "panel-head" },
      el("h3", {}, "Smart-Money Convergence"),
      el("a", { href: "#/disclosures", class: "muted", style: "font-size:12.5px" }, "View all →")
    ),
    body
  );
}

function topRankedCard(scoreResp) {
  const items = (scoreResp?.items || []).slice(0, 7);
  const body = items.length
    ? el(
        "table",
        { class: "peers home-tbl" },
        el(
          "thead",
          {},
          el("tr", {}, el("th", {}, "#"), el("th", {}, "Ticker"), el("th", {}, "Score"), el("th", {}, "ROIC"))
        ),
        el(
          "tbody",
          {},
          ...items.map((r) =>
            el(
              "tr",
              { class: "clickable", onclick: () => smartJumpToSymbol(r.ticker) },
              el("td", { class: "num muted" }, String(r.rank)),
              el(
                "td",
                {},
                el("div", {}, el("strong", { class: "wl-sym" }, r.ticker)),
                el("div", { class: "muted home-sub-name" }, r.name || "")
              ),
              el("td", {}, scoreMeter(r.composite_score)),
              el(
                "td",
                { class: "num" },
                r.metrics?.roic != null ? `${fmtNum(r.metrics.roic * 100, 1)}%` : "—"
              )
            )
          )
        )
      )
    : el("p", { class: "muted" }, "Build a quantitative snapshot to view top ranked equities.");

  return el(
    "div",
    { class: "panel" },
    el(
      "div",
      { class: "panel-head" },
      el("h3", {}, "Top Ranked Equities"),
      el("a", { href: "#/screener", class: "muted", style: "font-size:12.5px" }, "Open Screener →")
    ),
    body
  );
}

function insiderBuysCard(insResp) {
  const buys = (insResp?.items || [])
    .filter((i) => String(i.tx_code || "").toUpperCase() === "P")
    .slice(0, 6);
  const body = buys.length
    ? el(
        "table",
        { class: "peers home-tbl" },
        el(
          "thead",
          {},
          el("tr", {}, el("th", {}, "Ticker"), el("th", {}, "Insider"), el("th", {}, "Value"), el("th", {}, "Date"))
        ),
        el(
          "tbody",
          {},
          ...buys.map((b) =>
            el(
              "tr",
              { class: "clickable", onclick: () => smartJumpToSymbol(b.symbol) },
              el("td", {}, el("strong", { class: "wl-sym" }, b.symbol)),
              el(
                "td",
                {},
                el("div", { class: "home-sub-name" }, b.insider_name || "Officer"),
                el("span", { class: "chip", style: "font-size:11px;padding:1px 6px" }, b.role_bucket || "Officer")
              ),
              el("td", { class: "num pos" }, b.usd_value ? `$${fmtCompact(b.usd_value)}` : "—"),
              el("td", { class: "muted num" }, b.tx_date || b.filed_date || "—")
            )
          )
        )
      )
    : el("p", { class: "muted" }, "No open-market Form 4 purchases recorded yet.");

  return el(
    "div",
    { class: "panel" },
    el(
      "div",
      { class: "panel-head" },
      el("h3", {}, "Recent Open-Market Insider Buys"),
      el("a", { href: "#/disclosures", class: "muted", style: "font-size:12.5px" }, "Insiders →")
    ),
    body
  );
}

function recentAnalysesCard(histResp) {
  const items = (histResp?.items || []).slice(0, 6);
  const body = items.length
    ? el(
        "div",
        { class: "home-recent-list" },
        ...items.map((it) =>
          el(
            "button",
            {
              type: "button",
              class: "home-recent-item",
              onclick: () => navigate(`#/report/${encodeURIComponent(it.symbol)}`),
            },
            el(
              "div",
              { class: "home-recent-left" },
              el("strong", { class: "wl-sym" }, it.symbol),
              el("span", { class: "muted home-sub-name" }, it.company_name || it.sector || "")
            ),
            el(
              "div",
              { class: "home-recent-right" },
              it.recommendation
                ? el("span", { class: `rec-badge ${badgeClass(it.recommendation)}` }, it.recommendation.toUpperCase())
                : el("span", { class: "muted" }, it.status || "—"),
              el("span", { class: "muted", style: "font-size:11.5px" }, timeAgo(it.analyzed_at) || "")
            )
          )
        )
      )
    : el(
        "p",
        { class: "muted" },
        "No AI reports generated yet. Pick a stock or click + Analyze."
      );

  return el(
    "div",
    { class: "panel" },
    el(
      "div",
      { class: "panel-head" },
      el("h3", {}, "Recent AI Analyses"),
      el("a", { href: "#/history", class: "muted", style: "font-size:12.5px" }, "History →")
    ),
    body
  );
}

export async function loadHome() {
  const root = $("#home-root");
  if (!root) return;
  root.innerHTML = "";
  root.append(el("div", { class: "skeleton", style: "height:140px;margin-bottom:16px" }));

  const [qRes, convRes, scoreRes, insRes, histRes, portRes, btRes] = await Promise.allSettled([
    fetchJSON("/api/quant/status"),
    fetchJSON("/api/disclosures/convergence?limit=6"),
    fetchJSON("/api/screener/score", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preset_id: "weighted_ranking", limit: 8 }),
    }),
    fetchJSON("/api/disclosures/insiders?open_market_only=true&limit=25"),
    fetchJSON("/api/history"),
    fetchJSON("/api/portfolio/dashboard"),
    fetchJSON("/api/backtest/status"),
  ]);

  const val = (r) => (r.status === "fulfilled" ? r.value : null);
  const quant = val(qRes);
  const conv = val(convRes);
  const score = val(scoreRes);
  const ins = val(insRes);
  const hist = val(histRes);
  const port = val(portRes);
  const bt = val(btRes);

  root.innerHTML = "";
  root.append(renderHero(quant?.latest_snapshot));
  root.append(renderKpiStrip({ quant, conv, port, bt }));
  root.append(
    el(
      "div",
      { class: "home-grid" },
      convergenceCard(conv),
      topRankedCard(score),
      insiderBuysCard(ins),
      recentAnalysesCard(hist)
    )
  );
}
