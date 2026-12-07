// Report view: embed the full HTML report + build the interactive Overview
// dashboard from chart_data.json using Chart.js, themed to match light/dark.
import { $, $$, el, fetchJSON, fmtNum, fmtMoney, fmtCompact, badgeClass, theme, isDark, timeAgo, makeSortable } from "./util.js";
import { renderPriceChart } from "./priceChart.js";
import { periodSelector, symbolChipInput } from "./chartControls.js";
import { toast } from "./ui.js";

let charts = [];
let last = null; // { symbol, chart, rec } — kept so we can re-theme without refetch

function destroyCharts() {
  charts.forEach((c) => { try { c.destroy(); } catch (_) {} });
  charts = [];
}

function chartDefaults() {
  if (!window.Chart) return;
  const t = theme();
  Chart.defaults.font.family = '"Inter var", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
  Chart.defaults.font.size = 11.5;
  Chart.defaults.color = t.faint;
  Chart.defaults.plugins.legend.labels.boxWidth = 11;
  Chart.defaults.plugins.legend.labels.boxHeight = 11;
  Chart.defaults.plugins.tooltip.backgroundColor = isDark() ? "#141e30" : "#0f172a";
  Chart.defaults.plugins.tooltip.titleColor = "#f1f5f9";
  Chart.defaults.plugins.tooltip.bodyColor = "#e2e8f0";
  Chart.defaults.plugins.tooltip.padding = 10;
  Chart.defaults.plugins.tooltip.cornerRadius = 8;
}

export async function renderReport(symbol) {
  $("#report-title").textContent = symbol;
  $("#report-name").textContent = "";
  $("#report-frame").src = `/api/reports/${symbol}/html`;
  resetTabs();
  const host = $("#dashboard");
  host.innerHTML = "";
  host.append(skeleton());
  destroyCharts();

  let chart, rec;
  try {
    chart = await fetchJSON(`/api/reports/${symbol}/chart`);
  } catch (_) {
    host.innerHTML = "";
    host.append(el("div", { class: "panel" }, el("p", { class: "muted" },
      "No structured overview for this symbol — open the Full Report tab.")));
    return;
  }
  try {
    const hist = await fetchJSON("/api/history");
    rec = (hist.items || []).find((it) => it.symbol === symbol);
  } catch (_) { /* recommendation banner is best-effort */ }

  // The "what changed since the last run" panel is deliberately not shown on
  // the Overview. Diffing LLM-written risk and opportunity prose by string
  // equality reports a rewording as a new-plus-resolved pair, so a re-run
  // produced a screen-filling block of duplicates above the actual summary.
  // The /diff endpoint remains for callers that want it.
  last = { symbol, chart, rec };
  buildDashboard();

  // Reports written before the advisor produced a summary have none. Derive it
  // from the recommendation already on disk (one LLM call) rather than making
  // the user re-run the whole analysis, then swap it in.
  if (rec && rec.recommendation && !rec.summary) {
    try {
      const res = await fetch(`/api/reports/${symbol}/summary`, { method: "POST" });
      if (res.ok && last.symbol === symbol) {
        const { summary } = await res.json();
        if (summary) { last.rec = { ...last.rec, summary }; buildDashboard(); }
      }
    } catch (_) { /* the generated sentences already cover this */ }
  }
}

function buildDashboard() {
  const { symbol, chart, rec } = last;
  const isEtf = chart.asset_type === "etf" || !!chart.etf_profile;
  const company = chart.company || {};
  $("#report-name").textContent = company.name || "";
  const refresh = $("#report-refresh");
  if (refresh) { refresh.dataset.symbol = symbol; refresh.dataset.asset = chart.asset_type || "auto"; }
  const pdf = $("#report-pdf");
  if (pdf) pdf.dataset.symbol = symbol;

  const host = $("#dashboard");
  host.innerHTML = "";
  destroyCharts();
  chartDefaults();

  host.append(bentoHero(symbol, company, chart, isEtf, rec));
  const summary = summaryPanel(company, chart, isEtf, rec);
  if (summary) host.append(summary);
  host.append(isEtf
    ? etfTiles(chart.key_stats || {}, chart.etf_profile || {}, symbol)
    : keyTiles(chart.key_stats || {}, chart.analyst || {}));

  const grid = el("div", { class: "grid-2" });
  host.append(grid);
  if ((chart.price_history || []).length) grid.append(priceChartPanel(symbol, chart.price_history));
  const rev = chart.quarterly_revenue_m || {};
  if (Object.keys(rev).length) grid.append(panel("Quarterly revenue", revenueChart, rev));
  const counts = (chart.analyst || {}).rating_counts || {};
  if (sumCounts(counts) > 0) grid.append(panel("Analyst ratings", ratingChart, counts));
  if ((chart.valuation_scenarios || []).length) grid.append(panel("Valuation scenarios (DCF)", valuationChart, chart.valuation_scenarios));
  const sectors = chart.sector_weightings_pct || {};
  if (Object.keys(sectors).length) grid.append(panel("Sector weightings", sectorChart, sectors));
  // Where the revenue actually comes from. Shown as stacked history rather than
  // a single-year pie: the mix matters less than which segment is compounding,
  // which a snapshot cannot show.
  const seg = chart.revenue_by_segment;
  if (seg && Object.keys(seg.segments || {}).length) {
    grid.append(panel(`Revenue by segment (FY${seg.fiscal_year})`, segmentChart, seg));
  }
  const geo = chart.revenue_by_geography;
  if (geo && Object.keys(geo.segments || {}).length) {
    grid.append(panel(`Revenue by geography (FY${geo.fiscal_year})`, segmentChart, geo));
  }

  if (!isEtf && (chart.valuation_scenarios || []).length) {
    host.append(whatIfValuationPanel(chart.valuation_scenarios, (chart.key_stats || {}).current_price));
  }

  const sent = chart.sentiment_snapshot || {};
  if (Object.values(sent).some((v) => v !== null && v !== undefined)) host.append(sentimentTiles(sent));
  if ((chart.peers || []).length) host.append(peersTable(chart.peers));
}

function resetTabs() {
  $$(".tab").forEach((x) => x.classList.toggle("is-active", x.dataset.tab === "overview"));
  $("#tab-overview").classList.remove("hidden");
  $("#tab-full").classList.add("hidden");
}

function skeleton() {
  const wrap = el("div", {});
  wrap.append(el("div", { class: "skeleton", style: "height:74px;margin-bottom:18px" }));
  const g = el("div", { class: "tiles", style: "margin-bottom:18px" });
  for (let i = 0; i < 6; i++) g.append(el("div", { class: "skeleton", style: "height:78px" }));
  wrap.append(g);
  const g2 = el("div", { class: "grid-2" });
  g2.append(el("div", { class: "skeleton sk-card" }), el("div", { class: "skeleton sk-card" }));
  wrap.append(g2);
  return wrap;
}

/* ── Building blocks ─────────────────────────────────────────────────────── */

const deltaCls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");

function logoBox(symbol, website) {
  const box = el("div", { class: "hero-mono" }, symbol.slice(0, 3));
  if (website) {
    try {
      const host = new URL(website).hostname;
      if (host) {
        const img = el("img", { src: `https://www.google.com/s2/favicons?domain=${encodeURIComponent(host)}&sz=64`, alt: "" });
        img.addEventListener("error", () => { box.textContent = symbol.slice(0, 3); });
        box.innerHTML = "";
        box.append(img);
      }
    } catch (_) { /* keep monogram */ }
  }
  return box;
}

function normalizeConfidence(conf) {
  if (conf == null || Number.isNaN(Number(conf))) return null;
  const n = Number(conf);
  return n <= 1 ? Math.round(n * 100) : Math.round(n);
}

function targetRangeBar(chart, rec) {
  const stats = chart.key_stats || {};
  const pt = (chart.analyst || {}).price_targets || {};
  const scens = chart.valuation_scenarios || [];
  const findScen = (re) => (scens.find((s) => re.test(s.scenario || "")) || {}).intrinsic_per_share;
  const current = stats.current_price ?? rec?.current_price ?? null;
  const bear = findScen(/bear/i) ?? pt.low ?? null;
  const base = rec?.target_price ?? findScen(/base/i) ?? pt.mean ?? null;
  const bull = findScen(/bull/i) ?? pt.high ?? null;

  const points = [bear, current, base, bull].filter((v) => typeof v === "number" && !Number.isNaN(v));
  if (points.length < 2) return null;
  const min = Math.min(...points);
  const max = Math.max(...points);
  const span = max - min;
  if (span <= 0) return null;
  const pctPos = (v) => Math.max(4, Math.min(96, ((v - min) / span) * 100));

  const track = el("div", { class: "range-track" });
  if (base != null) {
    track.append(el("div", {
      class: "range-marker is-base",
      style: `left:${pctPos(base)}%`,
      title: `Target / Base: ${fmtMoney(base)}`,
    }));
  }
  if (current != null) {
    track.append(el("div", {
      class: "range-marker is-current",
      style: `left:${pctPos(current)}%`,
      title: `Current price: ${fmtMoney(current)}`,
    }));
  }

  return el("div", { class: "range-bar-wrap" },
    el("div", { class: "range-bar-head" },
      el("span", {}, "Target Range"),
      current != null && base != null ? el("span", { class: "num " + deltaCls(base - current) },
        `${base >= current ? "+" : ""}${fmtNum(((base - current) / current) * 100, 1)}% to target`) : null),
    track,
    el("div", { class: "range-legend num" },
      bear != null ? el("span", {}, `Bear ${fmtMoney(bear)}`) : null,
      base != null ? el("span", {}, `Base ${fmtMoney(base)}`) : null,
      bull != null ? el("span", {}, `Bull ${fmtMoney(bull)}`) : null));
}

function bentoHero(symbol, company, chart, isEtf, rec) {
  const stats = chart.key_stats || {};
  const price = stats.current_price ?? rec?.current_price;
  const recStr = (rec?.recommendation || "").toLowerCase();
  const toneCls = recStr.includes("buy") ? "is-buy" : recStr.includes("sell") ? "is-sell" : recStr.includes("hold") ? "is-hold" : "";
  const upside = rec?.target_price && price ? ((rec.target_price - price) / price) * 100 : null;
  const ytd = isEtf ? (chart.etf_profile || {}).ytd_return : null;
  const sectorLine = isEtf
    ? [(chart.etf_profile || {}).category, (chart.etf_profile || {}).fund_family].filter(Boolean).join(" · ")
    : [company.sector, company.industry].filter(Boolean).join(" · ");

  const thesisText = (rec && typeof rec.summary === "string" && rec.summary.trim())
    ? rec.summary.trim()
    : (stockSummaryPoints(chart, isEtf)[0] || {}).a || "";

  const ago = chart.data_fetched_at ? timeAgo(chart.data_fetched_at) : null;

  const left = el("div", { class: "hero-left" },
    el("div", { class: "hero-identity" },
      logoBox(symbol, company.website),
      el("div", { class: "hero-title-wrap" },
        el("div", { class: "hero-title" },
          el("span", { class: "hero-sym" }, symbol),
          company.name ? el("span", { class: "muted" }, company.name) : null,
          ago ? el("span", { class: "chip" }, `As of ${ago}`) : null),
        sectorLine ? el("div", { class: "hero-sector" }, sectorLine) : null)),
    el("div", { class: "hero-price-row" },
      el("span", { class: "hero-price" }, fmtMoney(price)),
      upside != null
        ? el("span", { class: "hero-delta num " + deltaCls(upside) },
            `${upside >= 0 ? "+" : ""}${fmtNum(upside, 1)}% implied upside`)
        : ytd != null
          ? el("span", { class: "hero-delta num " + deltaCls(ytd) },
              `${ytd >= 0 ? "+" : ""}${fmtNum(ytd * 100, 2)}% YTD`)
          : null),
    thesisText ? el("p", { class: "hero-thesis" }, thesisText) : null);

  const confPct = normalizeConfidence(rec?.confidence);
  const rangeEl = targetRangeBar(chart, rec);
  const verdictLabel = rec?.recommendation
    ? rec.recommendation.toUpperCase()
    : (isEtf ? "ETF OVERVIEW" : "SNAPSHOT");

  const right = el("div", { class: "hero-right" },
    el("div", { class: "verdict-top" },
      el("div", {},
        el("div", { class: "micro-label" }, rec?.recommendation ? "Advisor Verdict" : "Coverage"),
        el("span", { class: "rec-badge verdict-badge-lg " + badgeClass(rec?.recommendation) }, verdictLabel)),
      rec?.risk_level ? el("div", { class: "verdict-stat" },
        el("span", { class: "micro-label" }, "Risk"),
        el("span", { class: "val" }, rec.risk_level)) : null),
    el("div", { class: "verdict-stats" },
      rec?.target_price != null ? el("div", { class: "verdict-stat" },
        el("span", { class: "micro-label" }, "Price Target"),
        el("span", { class: "val num" }, fmtMoney(rec.target_price))) : null,
      confPct != null ? el("div", { class: "verdict-stat" },
        el("span", { class: "micro-label" }, `Confidence · ${confPct}%`),
        el("div", { class: "confidence-track" },
          el("div", { class: "confidence-fill", style: `width:${Math.max(5, Math.min(100, confPct))}%` }))) : null),
    rangeEl);

  return el("div", { class: `bento-hero ${toneCls}` }, left, right);
}

// ── Summary ────────────────────────────────────────────────────────────────
// Company identity + a plain-language read on where the stock stands, above
// the charts. Every part is conditional: with no description or no analyst
// coverage the panel shrinks rather than showing empty scaffolding, and it is
// omitted entirely when there is nothing worth saying.
function summaryPanel(company, chart, isEtf, rec) {
  const facts = companyFacts(company, chart, isEtf);
  // `bentoHero` already renders rec.summary (or stockSummaryPoints[0] when
  // rec.summary is absent). Keep only additional generated paragraphs here so
  // the hero thesis is never repeated verbatim directly beneath it.
  const hasWritten = !!(rec && typeof rec.summary === "string" && rec.summary.trim());
  const points = hasWritten ? [] : stockSummaryPoints(chart, isEtf).slice(1);
  const description = (company.description || "").trim();
  if (!description && !facts.length && !points.length) return null;

  const body = el("div", { class: "summary-body" });

  if (description) {
    // Long yfinance summaries run several hundred words; clamp with CSS and
    // let the user expand, so the charts stay above the fold.
    const p = el("p", { class: "summary-desc is-clamped" }, description);
    body.append(p);
    if (description.length > 320) {
      const toggle = el("button", { class: "btn btn-ghost btn-sm summary-more" }, "Show more");
      toggle.addEventListener("click", () => {
        const clamped = p.classList.toggle("is-clamped");
        toggle.textContent = clamped ? "Show more" : "Show less";
      });
      body.append(toggle);
    }
  }

  if (facts.length) {
    body.append(el("div", { class: "summary-facts" },
      facts.map(([k, v]) => el("div", { class: "summary-fact" },
        el("span", { class: "k" }, k),
        v && v.nodeType ? v : el("span", { class: "v" }, v)))));
  }

  if (points.length) {
    // The two questions these paragraphs answer ("how is it doing", "anything
    // to keep in mind") shape the content but are not shown — the prose reads
    // as the answer, not as a FAQ.
    body.append(el("div", { class: "summary-read" },
      points.map(({ a }) => el("p", { class: "summary-para" }, a))));
  }

  return el("div", { class: "panel summary-panel" },
    el("h3", {}, isEtf ? "About this fund" : "About the company"),
    body);
}

function companyFacts(company, chart, isEtf) {
  const out = [];
  const line = [company.sector, company.industry].filter(Boolean).join(" · ");
  if (line) out.push(["Sector", line]);
  if (company.headquarters || company.country) {
    out.push(["Headquarters", [company.headquarters, company.country].filter(Boolean).join(", ")]);
  }
  if (company.employees) out.push(["Employees", fmtCompact(company.employees)]);
  if (company.ceo) out.push(["CEO", company.ceo]);
  if (company.exchange) out.push(["Listed on", company.exchange]);
  if (company.website) {
    // rel=noopener: the report is user-supplied content reached from a fetch.
    out.push(["Website", el("a", {
      class: "v", href: company.website, target: "_blank", rel: "noopener noreferrer",
    }, company.website.replace(/^https?:\/\//, ""))]);
  }
  return out;
}

// Qualitative characterisations, not a re-reading of the tiles and charts —
// those already show the numbers. Each line says what the data *means*: where
// the stock sits in its own recent range, how one-sided analyst coverage is,
// whether the price sits inside or outside the DCF band, how positioning
// leans. Figures appear only where no chart carries them (e.g. earnings
// timing). Deterministic and LLM-free, so it survives a failed recommendation
// stage.
// Plain-English opening: what the stock has actually done, whether that was
// the company or just the market, and what has been in the news. Written the
// way you would answer "how's it doing?" out loud.
//
// Explicitly NOT here: DCF bands, short interest, put/call ratios, target
// dispersion. Those are analysis, and they belong further down the report
// where a reader has asked for them — not as the first thing on the page.
function stockSummaryPoints(chart, isEtf) {
  const stats = chart.key_stats || {};
  const noun = isEtf ? "The fund" : "The stock";
  const price = stats.current_price;
  const out = [];

  const first = [];
  const move = marketRelativePhrase(chart, price, noun);
  if (move) first.push(move);
  const range = rangeSentence(price, stats.low_52w, stats.high_52w, noun);
  if (range) first.push(range);
  if (first.length) out.push({ a: first.join(" ") });

  const news = newsSentence(chart.news || [], chart.symbol, (chart.company || {}).name);
  const weeks = weeksUntil((chart.catalysts || {}).next_earnings_date);
  const second = [];
  if (news) second.push(news);
  if (weeks != null && weeks >= 0) {
    second.push(weeks <= 1 ? "Earnings are due within the week."
      : weeks <= 4 ? `Earnings are due in about ${weeks} weeks.`
      : `Earnings are not due for another ${weeks} weeks.`);
  }
  if (second.length) out.push({ a: second.join(" ") });
  return out;
}

// The whole point of a benchmark: "down 8%" means nothing until you know the
// market was down 10%.
function marketRelativePhrase(chart, price, noun) {
  const closes = (chart.price_history || []).map((p) => p && p.close).filter((c) => typeof c === "number");
  if (closes.length < 8 || !price) return "";
  const chg = (series, n) => {
    const a = series[Math.max(0, series.length - 1 - n)];
    const last = series[series.length - 1];
    return a && last ? ((last - a) / a) * 100 : null;
  };
  const withPrice = closes.slice(0, -1).concat(price);
  const m6 = chg(withPrice, 26);
  if (m6 == null) return "";

  const dir = m6 > 15 ? "risen strongly" : m6 > 3 ? "risen" : m6 < -15 ? "fallen sharply" : m6 < -3 ? "fallen" : "been broadly flat";
  let s = `${noun} has ${dir} over the past six months`;

  const bench = ((chart.benchmark || {}).history || []).map((p) => p && p.close).filter((c) => typeof c === "number");
  const b6 = bench.length >= 27 ? chg(bench, 26) : null;
  if (b6 != null) {
    const gap = m6 - b6;
    const raw = (chart.benchmark || {}).symbol || "the market";
    const name = raw === "the market" ? raw : `the ${raw}`;
    s += Math.abs(gap) < 3 ? `, broadly in line with ${name}`
      : gap > 0 ? `, doing better than ${name}`
      : `, lagging ${name}`;
  }
  return s + ".";
}

function rangeSentence(price, low, high, noun) {
  if (!price || !low || !high || high <= low) return "";
  const pos = (price - low) / (high - low);
  const where = pos >= 0.9 ? "close to its highest point of the past year"
    : pos >= 0.66 ? "nearer the top of its range for the past year"
    : pos >= 0.33 ? "around the middle of its range for the past year"
    : pos >= 0.1 ? "nearer the bottom of its range for the past year"
    : "close to its lowest point of the past year";
  return `That leaves it ${where}.`;
}

// The actual reason a reader opens a report: what happened.
//
// Yahoo's feed mixes company stories with market-wide wire copy ("Stock Market
// Today: Dow Falls…"). Taking the newest item surfaced that generic noise over
// the company's own $240M deal, so prefer headlines that actually name the
// company and fall back to the raw feed only when none do.
function newsSentence(news, symbol, companyName) {
  const items = news.filter((n) => n && n.title);
  if (!items.length) return "";

  const needles = [String(symbol || "").toLowerCase()];
  const firstWord = String(companyName || "").split(/[\s,]+/)[0];
  if (firstWord && firstWord.length > 3) needles.push(firstWord.toLowerCase());
  const aboutCompany = items.filter((n) =>
    needles.some((w) => w && n.title.toLowerCase().includes(w)));

  const chosen = (aboutCompany.length ? aboutCompany : items).slice(0, 2);
  const cite = (n) => `“${n.title}”` + (n.publisher ? ` (${n.publisher})` : "");
  let s = `In the news: ${cite(chosen[0])}.`;
  if (chosen[1]) s += ` Also: ${cite(chosen[1])}.`;
  return s;
}

function weeksUntil(iso) {
  if (!iso) return null;
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return null;
  return Math.round((then - Date.now()) / (7 * 24 * 3600 * 1000));
}

function tiles(items) {
  return el("div", { class: "tiles" }, items.filter(Boolean).map((it) => {
    let rangeBar = null;
    if (it.range && it.range.low != null && it.range.high != null && it.range.current != null && it.range.high > it.range.low) {
      const pctPos = Math.max(2, Math.min(98, ((it.range.current - it.range.low) / (it.range.high - it.range.low)) * 100));
      rangeBar = el("div", { class: "tile-range", title: `${fmtNum(pctPos, 0)}% of 52-week range` },
        el("div", { class: "tile-range-track" },
          el("div", { class: "tile-range-fill", style: `width:${pctPos}%` }),
          el("div", { class: "tile-range-dot", style: `left:${pctPos}%` })));
    }
    return el("div", { class: "tile", title: it.title || null },
      el("div", { class: "k" }, it.k),
      el("div", { class: "v " + (it.cls || "") }, it.v),
      rangeBar,
      it.sub ? el("div", { class: "sub" }, it.sub) : null);
  }));
}

function keyTiles(stats, analyst) {
  const pt = analyst.price_targets || {};
  return tiles([
    { k: "Price", v: fmtMoney(stats.current_price) },
    { k: "Market cap", v: fmtMoney(stats.market_cap) },
    { k: "P/E", v: fmtNum(stats.pe_ratio, 1) },
    { k: "52w range", v: stats.low_52w && stats.high_52w ? `${fmtNum(stats.low_52w)}–${fmtNum(stats.high_52w)}` : "—",
      range: { low: stats.low_52w, high: stats.high_52w, current: stats.current_price } },
    { k: "Beta", v: fmtNum(stats.beta, 2) },
    { k: "Mean target", v: fmtMoney(pt.mean) },
  ]);
}

// Fund facts come from yfinance as fractions (0.0009 = 0.09%).
function pct(v) {
  return v == null || Number.isNaN(v) ? "—" : (v * 100).toFixed(2).replace(/\.?0+$/, "") + "%";
}

function issuerLink(name, symbol) {
  // Link the issuer to the specific fund's page (Yahoo Finance quote).
  return el("a", { class: "tile-link", target: "_blank", rel: "noopener",
    href: `https://finance.yahoo.com/quote/${encodeURIComponent(symbol)}`,
    title: "Open the fund page" }, name);
}

function etfTiles(stats, etf, symbol) {
  return tiles([
    { k: "Price / NAV", v: fmtMoney(stats.current_price) },
    { k: "AUM", v: etf.total_assets_bn != null ? "$" + fmtNum(etf.total_assets_bn, 2) + "B" : "—" },
    { k: "Expense ratio", v: pct(etf.expense_ratio) },
    { k: "Distribution yield", v: pct(etf.distribution_yield) },
    { k: "YTD return", v: pct(etf.ytd_return), cls: deltaCls(etf.ytd_return) },
    { k: "52w range", v: stats.low_52w && stats.high_52w ? `${fmtNum(stats.low_52w)}–${fmtNum(stats.high_52w)}` : "—",
      range: { low: stats.low_52w, high: stats.high_52w, current: stats.current_price } },
    etf.category ? { k: "Category", v: etf.category } : null,
    etf.fund_family ? { k: "Issuer", v: issuerLink(etf.fund_family, symbol) } : null,
  ]);
}

function titleCase(s) { return (s || "").replace(/\b\w/g, (c) => c.toUpperCase()); }

function sentimentTiles(s) {
  const pc = s.put_call_oi_ratio;
  const items = [
    { k: "Fear & Greed", v: s.fear_greed_score != null ? `${fmtNum(s.fear_greed_score, 0)} / 100` : "—",
      sub: s.fear_greed_rating ? `${titleCase(s.fear_greed_rating)} · market-wide` : "market-wide index",
      title: "CNN Fear & Greed Index — overall U.S. market mood, not stock-specific. 0 = extreme fear, 50 = neutral, 100 = extreme greed." },
    { k: "Retail bullish", v: s.stocktwits_bullish_pct != null ? fmtNum(s.stocktwits_bullish_pct, 0) + "%" : "—",
      sub: "of Stocktwits posts", title: "Share of labelled Stocktwits messages tagged bullish (vs bearish) for this ticker." },
    { k: "Put/Call OI", v: fmtNum(pc, 2),
      sub: pc == null ? "" : pc > 1 ? "bearish tilt" : pc < 1 ? "bullish tilt" : "balanced",
      title: "Open-interest put/call ratio. Above 1 = more puts (hedging / bearish); below 1 = more calls (bullish)." },
    { k: "Short % float", v: s.short_pct_of_float != null ? fmtNum(s.short_pct_of_float, 1) + "%" : "—",
      sub: "of shares shorted", title: "Shares sold short as a percent of the tradable float. Higher = more bearish bets (and squeeze potential)." },
    { k: "Search momentum", v: s.search_momentum_pct != null ? (s.search_momentum_pct >= 0 ? "+" : "") + fmtNum(s.search_momentum_pct, 0) + "%" : "—",
      cls: deltaCls(s.search_momentum_pct), sub: "vs 3-month avg",
      title: "Google search interest for the ticker versus its trailing 3-month average. A spike often precedes volatility." },
  ];
  return el("div", { class: "panel" },
    el("div", { class: "panel-head" }, el("h3", {}, "Sentiment & positioning")),
    el("p", { class: "panel-sub" }, "Crowd mood and options/short positioning. Hover any metric for what it means."),
    tiles(items));
}

function peerRow(p) {
  return el("tr", { class: p.is_subject ? "subject" : "" },
    el("td", {}, p.symbol), el("td", {}, fmtMoney((p.market_cap_b || 0) * 1e9)),
    el("td", {}, fmtNum(p.pe_ttm, 1)), el("td", {}, fmtNum(p.fwd_pe, 1)),
    el("td", {}, p.revenue_growth_pct != null ? fmtNum(p.revenue_growth_pct, 1) : "—"),
    el("td", {}, p.operating_margin_pct != null ? fmtNum(p.operating_margin_pct, 1) : "—"));
}

function peersTable(peers) {
  const head = el("tr", {}, ["Symbol", "Mkt cap", "P/E", "Fwd P/E", "Rev gr%", "Op mgn%"].map((h) => el("th", {}, h)));
  const thead = el("thead", {}, head);
  const tbody = el("tbody", {});
  const table = el("table", { class: "peers" }, thead, tbody);
  makeSortable(thead, tbody, peers, peerRow, [
    (p) => p.symbol, (p) => p.market_cap_b, (p) => p.pe_ttm, (p) => p.fwd_pe,
    (p) => p.revenue_growth_pct, (p) => p.operating_margin_pct,
  ]);
  return el("div", { class: "panel" }, el("h3", {}, "Peer comparison"),
    el("div", { style: "margin-top:12px" }, table));
}

const CHART_PREFS_KEY = "equity-lens-chart-prefs";

function loadChartPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(CHART_PREFS_KEY) || "{}");
    return {
      period: raw.period || "1y",
      smas: Array.isArray(raw.smas) ? raw.smas.filter((n) => [20, 50, 200].includes(n)) : [50],
    };
  } catch (_) {
    return { period: "1y", smas: [50] };
  }
}

function saveChartPrefs(state) {
  try {
    localStorage.setItem(CHART_PREFS_KEY, JSON.stringify({ period: state.period, smas: state.smas }));
  } catch (_) { /* noop */ }
}

// Live-fetched, period + comparison-symbol + SMA overlay price chart.
function priceChartPanel(symbol, fallbackHistory) {
  const prefs = loadChartPrefs();
  const state = { period: prefs.period, smas: prefs.smas, compareSymbols: [] };
  const canvas = el("canvas");
  const chartHost = el("div", { style: "margin-top:12px" }, canvas);
  let chartInstance = null;
  let latestSeries = null;

  function setChart(seriesList) {
    latestSeries = seriesList;
    if (chartInstance) {
      try { chartInstance.destroy(); } catch (_) { /* noop */ }
      const idx = charts.indexOf(chartInstance);
      if (idx >= 0) charts.splice(idx, 1);
    }
    const activeSmas = state.compareSymbols.length ? [] : state.smas;
    chartInstance = renderPriceChart(canvas, seriesList, { smas: activeSmas });
    charts.push(chartInstance);
  }

  async function refetch() {
    const compareParam = state.compareSymbols.length ? `&compare=${state.compareSymbols.join(",")}` : "";
    try {
      const data = await fetchJSON(`/api/reports/${symbol}/prices?period=${state.period}${compareParam}`);
      setChart(data.series.length ? data.series : [{ symbol, bars: fallbackHistory }]);
    } catch (_) {
      setChart([{ symbol, bars: fallbackHistory }]);
    }
  }

  const smaWrap = el("div", { class: "sma-toggles" });
  function renderSmas() {
    smaWrap.innerHTML = "";
    const disabled = state.compareSymbols.length > 0;
    [20, 50, 200].forEach((n) => {
      const active = !disabled && state.smas.includes(n);
      smaWrap.append(el("button", {
        type: "button",
        class: "sma-chip" + (active ? " is-active" : ""),
        disabled: disabled ? "disabled" : null,
        title: disabled ? "SMAs disabled in multi-symbol comparison" : `Toggle ${n}-day Simple Moving Average`,
        onclick: () => {
          state.smas = state.smas.includes(n)
            ? state.smas.filter((x) => x !== n)
            : [...state.smas, n].sort((a, b) => a - b);
          saveChartPrefs(state);
          renderSmas();
          if (latestSeries) setChart(latestSeries);
        },
      }, `SMA ${n}`));
    });
  }
  renderSmas();

  const controls = el("div", { class: "panel-toolbar" },
    periodSelector(state.period, (p) => { state.period = p; saveChartPrefs(state); refetch(); }),
    smaWrap,
    symbolChipInput({
      getSymbols: () => state.compareSymbols,
      onChange: (syms) => { state.compareSymbols = syms; renderSmas(); refetch(); },
      placeholder: "Compare (e.g. MSFT)",
    }));

  queueMicrotask(refetch);
  return el("div", { class: "panel" }, el("h3", {}, "Price"), controls, chartHost);
}

function dcfMultiple(gPct, rPct, tgPct) {
  const g = gPct / 100;
  const r = rPct / 100;
  const tg = tgPct / 100;
  if (r <= tg) return null;
  let pv = 0;
  let fcf = 1;
  for (let t = 1; t <= 5; t++) {
    fcf *= (1 + g);
    pv += fcf / Math.pow(1 + r, t);
  }
  const tv = (fcf * (1 + tg)) / (r - tg);
  pv += tv / Math.pow(1 + r, 5);
  return pv;
}

function whatIfValuationPanel(scenarios, currentPrice) {
  const base = scenarios.find((s) => /base/i.test(s.scenario || "")) || scenarios[0];
  if (!base || base.intrinsic_per_share == null) return null;

  const baseValue = Number(base.intrinsic_per_share);
  const g0 = Number.isFinite(Number(base.growth_pct)) ? Number(base.growth_pct) : 8.0;
  const r0 = Number.isFinite(Number(base.discount_pct)) ? Number(base.discount_pct) : 9.0;
  const tg0 = Number.isFinite(Number(base.terminal_pct)) ? Number(base.terminal_pct) : 2.5;
  const mult0 = dcfMultiple(g0, r0, tg0) || 1;

  const state = {
    wacc: Math.min(15, Math.max(6, r0)),
    tg: Math.min(4.5, Math.max(1, tg0)),
    growth: Math.min(30, Math.max(-5, g0)),
  };

  const body = el("div", { class: "whatif-body hidden" });
  const toggleBtn = el("button", { type: "button", class: "whatif-toggle" },
    el("h3", {}, "What-If Valuation Explorer"),
    el("span", { class: "btn btn-ghost btn-xs" }, "Explore assumptions ▾"));
  toggleBtn.addEventListener("click", () => {
    const collapsed = body.classList.toggle("hidden");
    toggleBtn.querySelector("span").textContent = collapsed ? "Explore assumptions ▾" : "Hide assumptions ▴";
  });

  const outBox = el("div", { class: "whatif-output" });
  function updateOutput() {
    outBox.innerHTML = "";
    const m = dcfMultiple(state.growth, state.wacc, state.tg);
    if (m == null) {
      outBox.append(el("div", { class: "whatif-warn" }, "WACC must exceed terminal growth rate."));
      return;
    }
    const implied = baseValue * (m / mult0);
    const vsCurrent = currentPrice ? ((implied - currentPrice) / currentPrice) * 100 : null;
    const vsBase = ((implied - baseValue) / baseValue) * 100;
    outBox.append(
      el("div", { class: "micro-label" }, "Implied Fair Value"),
      el("div", { class: "hero-price" }, fmtMoney(implied)),
      vsCurrent != null
        ? el("div", { class: "num " + deltaCls(vsCurrent) },
            `${vsCurrent >= 0 ? "+" : ""}${fmtNum(vsCurrent, 1)}% vs current price (${fmtMoney(currentPrice)})`)
        : null,
      el("div", { class: "muted num", style: "font-size:12.5px" },
        `${vsBase >= 0 ? "+" : ""}${fmtNum(vsBase, 1)}% vs Base DCF (${fmtMoney(baseValue)})`));
  }

  function sliderRow(label, key, min, max, step) {
    const valEl = el("b", { class: "num" }, `${fmtNum(state[key], 2)}%`);
    const input = el("input", { type: "range", min: String(min), max: String(max), step: String(step), value: String(state[key]) });
    input.addEventListener("input", () => {
      state[key] = Number(input.value);
      valEl.textContent = `${fmtNum(state[key], 2)}%`;
      updateOutput();
    });
    return el("div", { class: "whatif-slider-row" },
      el("div", { class: "whatif-slider-head" }, el("span", {}, label), valEl),
      input);
  }

  body.append(
    el("div", { class: "whatif-sliders" },
      sliderRow("Discount Rate (WACC)", "wacc", 6, 15, 0.25),
      sliderRow("Terminal Growth Rate", "tg", 1, 4.5, 0.25),
      sliderRow("5-Yr FCF Growth", "growth", -5, 30, 0.5)),
    outBox);
  updateOutput();

  return el("div", { class: "panel whatif-panel" }, toggleBtn, body);
}

function panel(title, builder, data) {
  const canvas = el("canvas");
  const p = el("div", { class: "panel" }, el("h3", {}, title), el("div", { style: "margin-top:12px" }, canvas));
  queueMicrotask(() => { try { charts.push(builder(canvas, data)); } catch (_) {} });
  return p;
}

/* ── Chart.js configs (read theme() live so dark/light both look right) ───── */

function revenueChart(canvas, rev) {
  const t = theme();
  const labels = Object.keys(rev).sort();
  return new Chart(canvas, {
    type: "bar",
    data: { labels, datasets: [{ data: labels.map((l) => rev[l]), backgroundColor: t.accent, borderRadius: 4, maxBarThickness: 46 }] },
    options: baseOpts({ y: { ticks: { callback: (v) => "$" + fmtCompact(v) + "M" } } }),
  });
}

function ratingChart(canvas, c) {
  const t = theme();
  return new Chart(canvas, {
    type: "doughnut",
    data: { labels: ["Strong Buy", "Buy", "Hold", "Sell", "Strong Sell"], datasets: [{
      data: [c.strong_buy, c.buy, c.hold, c.sell, c.strong_sell].map((x) => x || 0),
      backgroundColor: t.ratings, borderWidth: 2, borderColor: t.surface }] },
    options: { responsive: true, cutout: "62%", plugins: { legend: { position: "right" } } },
  });
}

function valuationChart(canvas, scen) {
  const t = theme();
  const color = (s) => /bull/i.test(s) ? t.pos : /bear/i.test(s) ? t.neg : t.accent;
  return new Chart(canvas, {
    type: "bar",
    data: { labels: scen.map((s) => s.scenario), datasets: [{
      data: scen.map((s) => s.intrinsic_per_share), backgroundColor: scen.map((s) => color(s.scenario)), borderRadius: 4, maxBarThickness: 64 }] },
    options: baseOpts({ y: { ticks: { callback: (v) => "$" + fmtNum(v, 0) } } }),
  });
}

function sectorChart(canvas, sectors) {
  const t = theme();
  const labels = Object.keys(sectors);
  return new Chart(canvas, {
    type: "doughnut",
    data: { labels, datasets: [{ data: labels.map((l) => sectors[l]),
      backgroundColor: labels.map((_, i) => t.sectors[i % t.sectors.length]), borderWidth: 2, borderColor: t.surface }] },
    options: { responsive: true, cutout: "60%", plugins: { legend: { position: "right", labels: { boxWidth: 10, font: { size: 11 } } } } },
  });
}

/**
 * Stacked revenue by business unit across the reported years.
 *
 * Segments are ordered by latest-year size so the largest sits at the bottom of
 * the stack and the reading order matches the legend. Values arrive in absolute
 * currency; they are scaled to billions because segment revenue for any company
 * large enough to report segments runs to ten or more digits.
 */
function segmentChart(canvas, seg) {
  const t = theme();
  const history = (seg.history || []).slice().reverse(); // oldest → newest
  const years = history.map((h) => "FY" + h.fiscal_year);
  // Rank by the most recent year, not by total, so a fast-growing new segment
  // is not buried under a shrinking legacy one.
  const names = Object.keys(seg.segments || {});
  const toB = (v) => (typeof v === "number" ? v / 1e9 : null);
  return new Chart(canvas, {
    type: "bar",
    data: {
      labels: years,
      datasets: names.map((name, i) => ({
        label: name,
        data: history.map((h) => toB((h.segments || {})[name])),
        backgroundColor: t.sectors[i % t.sectors.length],
        borderWidth: 0,
      })),
    },
    options: {
      ...baseOpts({
        x: { stacked: true, grid: { display: false } },
        y: {
          stacked: true,
          ticks: { callback: (v) => "$" + fmtNum(v, 0) + "B" },
        },
      }),
      plugins: {
        legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10.5 } } },
        tooltip: {
          callbacks: {
            label: (c) => {
              const pct = (seg.pct_of_total || {})[c.dataset.label];
              const share = c.datasetIndex != null && pct != null && c.dataIndex === years.length - 1
                ? ` · ${fmtNum(pct, 1)}% of total`
                : "";
              return `${c.dataset.label}: $${fmtNum(c.parsed.y, 1)}B${share}`;
            },
          },
        },
      },
    },
  });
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

function sumCounts(c) {
  return ["strong_buy", "buy", "hold", "sell", "strong_sell"].reduce((a, k) => a + (c[k] || 0), 0);
}

// Re-theme charts when the user toggles dark/light (rebuild from cached data).
window.addEventListener("themechange", () => {
  if (last && $("#view-report")?.classList.contains("is-active")) buildDashboard();
});

/**
 * Open the full report — appendices included — and hand it to the browser's
 * print dialog, where "Save as PDF" produces the file.
 *
 * Why not print the embedded iframe: it is sandboxed without `allow-scripts`
 * (the report is generated from LLM output, so keeping scripts off in the app
 * shell is deliberate), which means neither the report's own beforeprint
 * handler nor a `contentWindow.print()` call can run inside it. Loosening the
 * sandbox to enable printing would trade a standing security property for a
 * convenience. Opening the standalone document instead costs one extra window
 * and keeps the sandbox intact.
 *
 * The report's print stylesheet forces every <details> appendix visible, so the
 * PDF is complete even though nothing in it had to execute.
 */
export function downloadReportPdf(symbol) {
  // The server typesets this with Typst. It used to open the HTML report and
  // call window.print(), which meant the browser's own print chrome — headers,
  // footers and a localhost URL — was stamped onto every page, and the CSS
  // @page furniture the report declared was ignored because no browser
  // implements it.
  toast(`Generating PDF for ${symbol}…`, { tone: "info" });
  window.location.href = `/api/reports/${encodeURIComponent(symbol)}/pdf`;
}
