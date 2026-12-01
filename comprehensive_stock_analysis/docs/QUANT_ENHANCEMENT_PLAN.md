# Quant Research Platform — Enhancement Plan

This is a plan for evolving the local single-user **Equity Lens** app (`comprehensive_stock_analysis/`)
toward the PRD
[Quantitative Equity Research & Screening Platform — PRD, Tech Stack & Implementation Plan](https://docs.google.com/document/d/16MLFlz393ubUyUszoGdvF2SCRat4BROMeDurBaPvQfM/edit).
It maps every PRD requirement onto the existing architecture (see `docs/DESIGN.md`), says what
can be reused, and lays out phased, testable deliverables.

**Status:** Approved — 2026-11-30 (decisions recorded in section 12).

> **Note on numbering:** phases here are lettered **A–F** and are unrelated to the numbered
> phases in `docs/PHASES.md`.

---

## 1. Guiding decisions

| # | Decision | Choice | Rationale |
|---|---|---|---|
| 1 | Deployment model | Stay local and single-user (FastAPI + SQLite + no-build SPA), per PRD §8 "Integration Strategy". | Matches today's app and its security posture. Multi-tenant SaaS work (Clerk, Stripe, CDN, Postgres migration, NATS) goes to optional **Phase F**. |
| 2 | Storage split | SQLite `data/app.db` stays the source of truth for app state (watchlist, jobs, rules, models, disclosures). New analytical data (universe, facts, prices, snapshots, PIT partitions) lives as Parquet under `data/quant/`, queried with DuckDB. | Replaces the PRD's Postgres + S3/R2 with zero-ops local equivalents. Columnar files suit 5,000 × 100+ metric snapshots and 20-year history. |
| 3 | Compute location | Scoring and backtests run server-side in Python (NumPy/pandas + DuckDB) for v1. Rust/WASM client compute is deferred to Phase F. | There is no build step and no JS test runner, and one reference implementation is easier to verify. **Adapted NFRs:** screener rescoring < 100 ms server time on ~5,000 rows (UI sliders debounced at 150 ms); 20-year monthly backtest < 5 s. |
| 4 | Orchestration | No Dagster. A new `quant/pipeline.py` runs explicit steps with data-quality gates, triggered by the existing APScheduler (`web/scheduler.py`) and a CLI. NATS JetStream is replaced by APScheduler interval jobs plus SQLite tables. | Reuses existing infrastructure; adequate for one process. |
| 5 | Data sourcing | Keyless by default: SEC EDGAR (`company_tickers_exchange.json`, submissions, companyfacts XBRL, Form 4/13F XML) + yfinance prices + FRED. Premium providers (Polygon, FMP, Finnhub, sec-api.io) accelerate or fill gaps through the existing `tools/providers/ROUTER` pattern. | Consistent with "yfinance is the last resort". Preserves the `{}` = capability gap vs `{"error": ...}` = failure distinction. |
| 6 | Point-in-time rule | Every fact is keyed by its SEC `filed` date. A fact filed on day D becomes visible on the next trading day (D+1). Enforced in a single query helper and guarded by a regression test. | Conservative, because companyfacts gives dates, not acceptance timestamps. Prevents look-ahead bias (PRD FR-2.1). |
| 7 | LLM isolation | NL search and the optional filing-diff summary never go through `llm_budget`/`token_meter`. They use a small dedicated limiter (`NL_SEARCH_MAX_CALLS_PER_HOUR`, default 60) and LiteLLM directly with JSON-schema output. The LLM never produces numbers. | `llm_budget`/`token_meter` are process-global and reset per analysis run (AGENTS.md "Run serialization is mandatory"). Satisfies PRD FR-4.1. |
| 8 | Package layout | New subpackage `src/stock_analysis/quant/` for non-CrewAI library code. Thin CrewAI tool wrappers, where needed, go in `tools/quant_tools.py`; web routes go in `web/routes/`. | Keeps `tools/` for agent tools and keeps the quant engine testable without CrewAI. |
| 9 | Dependencies | Add `duckdb` and `pyarrow` to `pyproject.toml` and `requirements.txt`. No polars; pandas is already the standard. First confirm the wheels install alongside the pinned crewai 1.14.5 **(verify)**. | The crewai pin exists because of a lancedb wheel problem, so platform wheels must be checked before committing. |
| 10 | Relationship to CrewAI analysis | Keep the existing per-ticker analysis. Quant outputs feed it as a new prompt side channel (Phase B). | The two halves reinforce each other: deterministic factor context grounds the narrative. |

---

## 2. Current-state gap summary

| PRD area | Status | Reuse | Gap |
|---|---|---|---|
| §2.1 Multi-factor scoring engine | **Missing** | `tools/analysis_tools.py`, `tools/_indicators.py`, unwired `fmp.screener()`, `web/routes/compare.py` | Universe store, 100+ metrics, 9 presets + custom builder, filter-before-scoring, audit drawer, Piotroski F / Altman Z / Beneish M forensic scores, model comparison |
| §2.2 PIT backtester | **Missing** | `tools/backtest_tools.py` (single-ticker SMA/RSI), `web/scorecard.py` | Security master, delisted coverage, PIT financials, monthly partitions, top-N engine, tear sheet |
| §2.3 Regulatory trackers | **Partial** | `providers/sec_api.py` Form 4 P/S parsing, `yf_summaries.summarize_ownership`, keyless EDGAR helpers in `free_data_collection.py` | Continuous poller and store, 90-day net buying, Congress, 13F, chart overlay |
| §2.4 NL-to-filter search | **Missing** | LiteLLM/OpenRouter configuration, Pydantic v2 | Fast path, filter AST, chips, handoff |
| §2.5 Calendars & provenance | **Partial** | `ROUTER.get_calendar`, `earnings_within_days` rule | Market-wide earnings/ex-dividend/macro calendars, GAAP labels, as-of stamps |
| §3.1 Smart-money convergence | **Missing** | — | Everything |
| §3.2 Walk-forward / OOS | **Missing** | — | Everything |
| §3.3 Portfolio X-Ray | **Strong foundation** | `tools/portfolio_ledger.py`, `web/routes/portfolio.py` | Factor scoring of holdings, drift, tax-loss harvesting (TLH), broker sync |
| §3.4 Factor & filing alerts | **Strong foundation** | `web/rules.py`, `web/alerts.py`, `web/scheduler.py` | New rule types |
| §3.5 Filing diff & red flags | **Partial** | 10-K Item 1/1A/7 extraction in `sec_api.py` and `_sec_extract_section` | Diff between consecutive filings, red-flag classification |
| §3.6 Formula sandbox | **Missing** | — | Everything |
| §4 SaaS NFRs | **Out of scope (local)** | — | Phase F |

---

## 3. Target architecture

```mermaid
flowchart LR
    subgraph Sources
        SEC["SEC EDGAR"]
        YF["yfinance"]
        FRED["FRED"]
        PREM["Optional: Polygon / FMP / Finnhub / sec-api / OpenFIGI"]
    end

    PIPE["quant/pipeline.py (nightly)"]
    PQ["data/quant/*.parquet + DuckDB"]
    SCORE["quant/scoring"]
    BT["quant/backtest"]
    API["FastAPI routes"]
    SPA["SPA views: Screener, Backtest, Disclosures, Calendars"]

    POLL["quant/disclosures pollers"]
    SQL["SQLite tables"]
    RULES["rules / alerts"]

    FLOW["CrewAI flow side channel {quant_data}"]

    SEC --> PIPE
    YF --> PIPE
    FRED --> PIPE
    PREM --> PIPE
    PIPE --> PQ
    PQ --> SCORE
    PQ --> BT
    SCORE --> API
    BT --> API
    API --> SPA

    SEC --> POLL
    PREM --> POLL
    POLL --> SQL
    SQL --> RULES
    SQL --> API

    PQ --> FLOW
```

### Storage layout

```
data/quant/
  security_master.parquet        # security_id, ticker, cik, name, exchange, sic, asset_type, active, first_seen, last_seen, delist_reason
  facts/cik=<CIK>.parquet        # long table: cik, tag, unit, fy, fp, form, period_start, period_end, value, filed, accn
  prices/year=<YYYY>.parquet     # security_id, date, open, high, low, close, adj_close, volume
  corp_actions.parquet           # security_id, date, type (split/dividend/delist_bankrupt/delist_acquired/delist_other), value
  snapshots/daily/<YYYY-MM-DD>.parquet   # one row per security, 100+ metric columns + forensic scores
  snapshots/latest.json          # pointer {date, path, row_count, quality_report}; updated only when gates pass
  pit/monthly/<YYYY-MM>.parquet  # month-end PIT universe snapshots for backtests
  benchmarks.parquet             # date, spy_tr, tbill_3m_yield
  quant.duckdb                   # views over the parquet files (rebuildable, never authoritative)
```

### New SQLite tables

Added to `web/db.py` `_SCHEMA` (idempotent `CREATE TABLE IF NOT EXISTS`):

| Table | Purpose |
|---|---|
| `scoring_models` | Saved custom scoring models (weights, directions, filters, missing policy) |
| `custom_formulas` | Saved formula-sandbox expressions |
| `insider_trades` | Form 4/5 transactions (unique on accession + line) |
| `congress_trades` | STOCK Act disclosures |
| `super_investor_holdings` | 13F holdings per manager per quarter |
| `convergence_signals` | Daily convergence scores with evidence ids |
| `xray_snapshots` | Portfolio factor-exposure history for drift |
| `backtest_runs` | Backtest run metadata and status |
| `nl_search_log` | Zero-result / failed NL queries for prompt tuning |

Plus `ALTER TABLE rules ADD COLUMN params TEXT` (JSON), guarded by a column-exists check in `init_db`.

### New settings

In `config/settings.py`; added to the AGENTS.md configuration table when implemented.

| Variable | Default | Purpose |
|---|---|---|
| `QUANT_ENABLED` | `true` | Master switch for the quant subsystem |
| `QUANT_DATA_DIR` | `data/quant` | Analytical store; anchored to `PROJECT_ROOT` like the other output dirs |
| `QUANT_UNIVERSE_INDICES` | `SP500,NDX` | Comma-separated index constituents for the initial universe (S&P 500 + Nasdaq-100, ~510–525 unique equities). Leave empty to use full-exchange filtering via `QUANT_UNIVERSE_EXCHANGES` |
| `QUANT_UNIVERSE_EXCHANGES` | `Nasdaq,NYSE,NYSE American,Cboe` | Used when `QUANT_UNIVERSE_INDICES` is empty (broadening to full US equities + ETFs later) |
| `QUANT_SNAPSHOT_CRON` | `30 17 * * 1-5` (America/New_York) | Nightly snapshot schedule |
| `SEC_RATE_LIMIT_RPS` | `8` | EDGAR request rate (SEC's limit is 10) |
| `FORM4_POLL_MINUTES` | `10` | Form 4 poll interval |
| `NL_SEARCH_MAX_CALLS_PER_HOUR` | `60` | Isolated NL-search LLM limiter |
| `NL_SEARCH_MODEL` | A fast, cheap Gemini Flash-class model via OpenRouter (e.g. `openrouter/google/gemini-2.0-flash-001`) | Dedicated NL-search model; falls back to `LLM_MODEL` when `OPENROUTER_API_KEY` is unset |
| `OPENFIGI_API_KEY` | — | Optional; raises the OpenFIGI rate limit for CUSIP→ticker mapping |

---

## 4. Phase A — Data foundation: universe, facts, prices, forensic scores (~3 weeks)

**Goal:** a validated nightly snapshot of **S&P 500 + Nasdaq-100** common equities (~510–525 unique stocks after deduplicating overlap), built from keyless sources. Schema and filters stay universe-agnostic, so broadening to full US exchanges and ETFs later requires only a config change.

### Deliverables

| Module | Responsibility |
|---|---|
| `quant/universe.py` | When `QUANT_UNIVERSE_INDICES` is set (default `SP500,NDX`), resolves S&P 500 + Nasdaq-100 constituents (keyless fetch with a committed fallback constituent list) joined to SEC `company_tickers_exchange.json` for CIK, exchange, and name metadata; when empty, falls back to full-exchange filtering via `QUANT_UNIVERSE_EXCHANGES`. Excludes SIC 6770 (blank checks/SPACs) and warrant/unit/preferred share-class suffixes, and applies the liquidity filter (market cap ≥ $50M and 20-day median dollar volume ≥ $1M) ready for full-market expansion. Classifies ETFs using yfinance `quoteType`, or FMP's ETF list when keyed. Keeps a permanent `security_id` (UUID) that survives ticker changes (matched on CIK + share class) and marks a security inactive when it drops off the list. |
| `quant/sec_client.py` | Rate-limited EDGAR client on `tools/_http.SESSION`: token bucket at `SEC_RATE_LIMIT_RPS`, `User-Agent: <app> <SEC_EDGAR_EMAIL>` header, warning if the email is still the default. |
| `quant/sec_facts.py` | Fetches companyfacts per CIK and normalizes it into the long facts table. Initial backfill for ~520 CIKs takes ~1–2 min at 8 rps (vs ~10–15 min for ~5,000 CIKs when expanded later). Daily incremental run fetches only CIKs with new 10-K/10-Q/8-K filings in the EDGAR daily form index. `facts_as_of(cik, as_of_date)` is the **only** read path: it applies the D+1 visibility rule and picks the latest-filed value per (tag, period), so restatements filed after T are invisible at T. |
| `quant/ttm.py` | Deterministic TTM: the sum of the latest four non-overlapping quarterly durations visible at T. Q4 is derived as FY − (Q1+Q2+Q3) when only the 10-K exists. Balance-sheet items use the latest instant. Tag alias map in `config/xbrl_tags.yaml` (e.g. `Revenues` \| `RevenueFromContractWithCustomerExcludingAssessedTax` \| `SalesRevenueNet`). |
| `quant/prices.py` | Daily bars. Uses Polygon grouped-daily (one call per date for the whole market) through a new `PolygonProvider.get_grouped_daily(date)` when `POLYGON_API_KEY` is set; otherwise batched `yf.download` in chunks of 200 tickers. Backfills 20 years where available and records dividends/splits in `corp_actions`. |
| `quant/metrics.py` + `config/metrics.yaml` | Metric registry. Fields: id, label, category (valuation, profitability, growth, financial_health, dividends, technicals, metadata, line_items), unit, default direction (higher/lower), scorable flag, formula description (shown in the audit drawer), inapplicable sectors. Python computes each metric with a vectorized function keyed by id. Target ≥ 100 metrics, ≥ 45 scorable. |
| `quant/forensics.py` | Pure functions. **Piotroski F-Score** (9 binary tests, 0–9). **Altman Z-Score** (original manufacturing formula; returns `None` with a reason for financials/utilities by SIC). **Beneish M-Score** (8 variables: DSRI, GMI, AQI, SGI, DEPI, SGAI, LVGI, TATA; flag > −1.78). Each returns `{value, components, inputs, reason_if_none}` so results can be audited. |
| `quant/quality.py` | Data-quality gates: row count within ±10% of the previous snapshot; per-metric null rate below a configured ceiling; outlier bounds (e.g. P/E clipped for display, never silently dropped); duplicate `security_id` check. Returns a quality report dict. |
| `quant/snapshot.py` + `quant/pipeline.py` | Steps: universe → prices → facts → metrics → forensics → quality → write parquet → atomically update `latest.json` **only if the gates pass**. On failure, keep yesterday's snapshot and log a WARNING plus an alerts-log entry. Target nightly incremental runtime < 15 min. |
| `quant/__main__.py` | CLI: `python -m stock_analysis.quant build-universe \| backfill-facts \| backfill-prices \| build-snapshot [--date] \| status`. |
| Scheduler | Seed a system job in `web/scheduler.py` from `QUANT_SNAPSHOT_CRON`. It must not use `JobManager` (no LLM calls). |
| UI/report quick win | Show F/Z/M scores and "as-of price date / latest filing date" stamps on the report Overview (`static/js/dashboard.js`, via `chart_data`) and in `report_tools.py` (PRD FR-1.3 risk checks, FR-5.2). |

Example metrics per category:

| Category | Examples |
|---|---|
| Valuation | P/E, EV/EBITDA, FCF yield, P/B |
| Profitability | ROIC, ROE, gross margin, operating margin |
| Growth | 1y/3y revenue CAGR, 1y/3y EPS CAGR |
| Financial health | Debt/equity, current ratio, interest coverage |
| Dividends | Dividend yield, payout ratio, 5y dividend growth |
| Technicals | 3/6/12-month momentum, distance from 52-week high, 1y volatility, beta (reuse `_indicators.py`) |
| Metadata | Market cap, sector, company age |
| Line items | TTM statement line items |

### Tests

Offline fixtures in `tests/fixtures/quant/`. Tests patch `tools._http.SESSION.get` and use the existing autouse temp data-dir fixture.

- `test_quant_universe.py`
- `test_quant_sec_facts.py`: look-ahead (a fact filed after T is never returned); restatement handling
- `test_quant_ttm.py`
- `test_quant_forensics.py`: textbook worked examples with hand-checked values
- `test_quant_quality.py`
- `test_quant_pipeline.py`: a failed gate leaves the `latest.json` pointer unchanged

### Exit criteria

- Snapshot covers ≥ 480 unique S&P 500 + Nasdaq-100 equities with ≥ 100 metrics.
- 20 random spot checks against EDGAR filings match.
- Nightly incremental run < 15 min.
- All tests green.

---

## 5. Phase B — Multi-factor scoring engine and screener (~3 weeks)

### Deliverables

| Module / area | Responsibility |
|---|---|
| `quant/scoring/normalize.py` | Percentile rank with mid-rank ties; z-score winsorized at ±3σ; optional sector-neutral variants. Order is always **filters → missing-data policy → normalization** (PRD FR-1.4). |
| `quant/scoring/presets.py` + `config/scoring_presets.yaml` | The 9 presets, defined declaratively: Weighted Ranking, Z-Score Composite, Balanced Geometric Mean ("no weak link"), Magic Formula (earnings yield EBIT/EV + ROC rank sum; excludes financials/utilities), Piotroski, Income/Dividends, Low Volatility, GARP (PEG-based), Trending Value (value-composite decile, then 6-month momentum). |
| `quant/scoring/engine.py` | `score(snapshot_df, model, filters, missing_policy) -> ScoreResult`. Missing policy is `exclude` or `renormalize`. Result: composite 0–100, rank, and per-metric breakdown rows `{raw, normalized sub-score, weight, weighted points, sector median, formula}`. `compare(model_a, model_b)` returns rank deltas (FR-1.5). |
| `quant/scoring/schemas.py` | Pydantic v2 models for Model / Filter / ScoreResult. |
| Custom models | CRUD in the `scoring_models` table (weights, directions, filters, missing policy). Validation rejects unknown metric ids. |
| `web/routes/screener.py` | `GET /api/screener/metrics`, `GET /api/screener/presets`, `POST /api/screener/score` (paginated, sortable, top-N), `GET /api/screener/score/{symbol}/audit`, `POST /api/screener/compare`, `GET/POST/PUT/DELETE /api/screener/models`, `GET /api/quant/status` (snapshot date, quality report). |
| UI | New `#/screener` view (`static/js/screener.js`, nav link in `templates/index.html`): virtualized table (windowed rendering in vanilla JS; no TanStack because there is no build step), column picker, preset dropdown, weight sliders and direction toggles (debounced 150 ms), filter bar, audit drawer, compare mode, "add to watchlist", and "analyze" (queues the existing CrewAI analysis). Persistent research-only disclaimer. |
| CrewAI integration | New `{quant_data}` side channel (composite and percentile ranks for 2–3 presets, F/Z/M scores, sector percentile of key metrics), passed from `collect_data` into the fundamental and risk tasks in `config/flow_tasks.yaml`. Keep `tests/test_flow_tasks_config.py` green. Degrades to "not available" when there is no snapshot. |
| Portfolio X-Ray v1 (PRD §3.3, partial) | Panel in `static/js/portfolio.js` that scores open positions (from `compute_positions`) against a chosen model and shows weighted factor-category exposure vs the universe. |

### Tests

- `test_quant_normalize.py`: ties, winsorization
- `test_quant_presets.py`: each preset on a toy universe with hand-computed ranks
- `test_quant_scoring_engine.py`: filters applied before normalization change percentiles as expected; both missing policies
- `test_web_screener.py`: TestClient with a snapshot fixture

### Exit criteria

- All 9 presets plus custom models live.
- Audit breakdown sums to the composite within 0.01.
- Rescoring 5,000 rows < 100 ms (benchmark test marked `slow`).

---

## 6. Phase C — Regulatory trackers, overlays, convergence, alerts (~3 weeks)

### Deliverables

| Module / area | Responsibility |
|---|---|
| `quant/disclosures/form4.py` | EDGAR current-filings atom-feed poller (type 4, every `FORM4_POLL_MINUTES`) plus per-ticker backfill via submissions JSON. Parses the `ownershipDocument` XML with lxml. Signals use only non-derivative codes **P** and **S**; M/F/G/A rows are stored with `is_open_market=false` for transparency but excluded from signals. Fields: insider, role (CEO/CFO/Director/10% owner, normalized from `officerTitle`), shares, price, USD value, transaction date, filing date, EDGAR link. The sec-api.io provider is tried first when keyed. Writes `net_insider_buy_90d` per ticker into the snapshot. |
| `quant/disclosures/form13f.py` | Curated managers in `config/super_investors.yaml` (names + CIKs; **verify each CIK at implementation**), e.g. Berkshire Hathaway, Pershing Square, Scion, Baupost, Appaloosa. Quarterly infotable XML parse; portfolio weights; QoQ deltas (new / add / trim / exit); consensus count. |
| `quant/disclosures/openfigi.py` | CUSIP→ticker mapping via the OpenFIGI API (optional key), cached permanently in SQLite. |
| `quant/disclosures/congress.py` | Provider capability `get_congress_trades`: FMP senate/house trading endpoints first (plan tier: **verify**), then Finnhub congressional-trading (premium: **verify**). Keyless official sources are hard to use: House Clerk PTRs are mostly PDFs, and the Senate eFD terms restrict automated/commercial use. Without a keyed source the tracker is hidden and labeled "requires provider"; it is never scraped in violation of terms. Fields: member, chamber, owner (Self/Spouse/Dependent), official dollar range, transaction date, disclosure date, lag in days. 5-year rolling history. |
| Scheduler | Form 4 interval job; daily 13F check (new filings in the 45-day post-quarter window); daily Congress pull. None use `JobManager`. |
| `quant/disclosures/convergence.py` | Daily job over a 60-day window. Signal families: insider cluster (≥ 2 distinct officers with P-buys, or ≥ 1 C-suite P-buy ≥ $100k); Congress purchase; super-investor new/add; top-decile composite on a configured model (default Z-Score Composite). Score = weighted count of families present (0–4). Rows go to `convergence_signals` with evidence ids. |
| `web/routes/disclosures.py` | `/api/disclosures/insiders` (filters), `/api/disclosures/congress`, `/api/disclosures/super-investors[/{cik}]`, `/api/disclosures/{symbol}/timeline` (5-year price + markers), `/api/disclosures/convergence`. |
| UI | `#/disclosures` view with tabs Insiders / Congress / Super Investors / Convergence. Insider and Congress scatter markers in `static/js/priceChart.js` on the stock page (FR-3.4). |
| Alerts | New rule types in `web/rules.py` using `rules.params` JSON: `score_cross_above` / `score_cross_below` (model_id, threshold; evaluated after the nightly snapshot); `insider_buy_above` (USD floor, C-suite only; evaluated after Form 4 ingest); `super_investor_new_position` (evaluated after 13F ingest); `convergence_at_least` (evaluated after the convergence job). All dispatch through the existing `alerts.py` channels and cooldowns. Add them to `routes/automation.py` validation and the `automation.js` form. |

### Tests

- `test_quant_form4.py`: XML fixtures, code filtering, 90-day net
- `test_quant_form13f.py`: QoQ deltas
- `test_quant_openfigi.py`
- `test_quant_congress.py`: provider gap → hidden
- `test_quant_convergence.py`
- `test_rules.py`: additions for the new rule types
- `test_web_disclosures.py`

### Exit criteria

- Insider and 13F trackers live with EDGAR source links.
- Convergence feed populated.
- New rules fire in tests.
- Congress tracker either works with a configured provider or degrades cleanly.

---

## 7. Phase D — PIT survivorship-aware backtester (~4 weeks)

> [!WARNING]
> **Data reality.** SEC XBRL companyfacts covers roughly 2009–2011 onward (phased mandate),
> so keyless PIT fundamentals start around **2010–2011**, not the PRD's 2006. Delisted-company
> prices are **not** available from yfinance. Full PRD parity (2006 start, delisted coverage)
> requires a paid source with delisted history, e.g. Polygon (delisted tickers + history,
> plan-dependent), EODHD, FMP, or Sharadar (**verify** licensing and redistribution for each).
> The backtester ships a `coverage` report and shows a prominent **"survivorship-biased"**
> banner whenever delisted prices are missing for any exited security.

### Deliverables

| Module / area | Responsibility |
|---|---|
| `quant/backtest/pit_store.py` | Month-end PIT universe partitions built from `facts_as_of` + prices + corp actions, with delisted securities included while they were listed. Builds `benchmarks.parquet`: SPY total return (adjusted close) and the 3-month T-bill from FRED `DTB3`/`TB3MS` via the existing FRED key. |
| `quant/backtest/engine.py` | Inputs: model (any preset / custom / formula), filters, lookback 5/10/20 years (or max available), top-N ∈ {10, 20, 30, 50}, rebalance at month-end close or next-day open, transaction cost in bps, dividend reinvestment on. Equal weight. If fewer than N stocks qualify, unfilled slots earn the T-bill yield. Delisting exits: bankruptcy/liquidation = −100%; acquisition = last traded price; untagged = deterministic fallback (last price if the trailing 20-day return > −50%, else −100%), recorded in the trade log. |
| `quant/backtest/metrics.py` | CAGR, total return, annualized volatility, Sharpe (rf = T-bill), Sortino, max drawdown, win rate, annual turnover, excess return vs SPY, monthly/annual return grids. |
| `quant/backtest/validation.py` (PRD §3.2) | **Walk-forward:** a rolling in-sample window (e.g. 5 years) picks the best of a small candidate set (e.g. top-N or weight variants), then the out-of-sample window (1 year) is evaluated; reports stitched IS/OOS curves and a degradation ratio. **Monte Carlo:** block bootstrap of monthly returns (1,000 resamples, seeded) gives a CAGR/max-DD distribution and the probability of beating SPY. |
| `quant/backtest/runner.py` | Dedicated `ThreadPoolExecutor(max_workers=1)`, separate from `JobManager` (no LLM; never touches `llm_budget`/`token_meter`). Results go to `backtest_runs` plus a JSON artifact under `data/quant/backtests/`. |
| `web/routes/backtest.py` | `POST /api/backtest` (returns run id), `GET /api/backtest/{id}` (polled every 1 s, like jobs), `GET /api/backtest/{id}/trades`, `GET /api/backtests`. |
| UI | `#/backtest` view: equity curve vs SPY, underwater drawdown, monthly heatmap, metrics panel, coverage/bias banner, trade log, walk-forward and Monte Carlo tabs. |

### Tests

- `test_quant_pit_store.py`: no fact with `filed` > T inside any partition; delisted names present before their delist date
- `test_quant_backtest_engine.py`: 3-month toy universe hand-computed to within 0.05%; T-bill fallback; each delisting rule; costs
- `test_quant_backtest_metrics.py`
- `test_quant_validation.py`: seeded determinism
- `test_web_backtest.py`

### Exit criteria

- Look-ahead tests pass.
- Reference math within 0.05%.
- 20-year run (or max available) < 5 s on the dev machine.
- Bias banner shown correctly.

---

## 8. Phase E — NL search, formula sandbox, filing diff, X-Ray completion (~3 weeks)

### Deliverables

| Module / area | Responsibility |
|---|---|
| `quant/formula.py` (PRD §3.6) | Safe evaluator built on Python `ast`. Allowed: number constants, metric-id names from the registry, `+ − * / **`, unary `−`, parentheses, and the functions `abs/min/max/log/sqrt/clip`. Max 500 chars and 200 nodes. Vectorized over NumPy columns; divide-by-zero → NaN. No `eval`/`exec`, no attribute access. Saved formulas live in `custom_formulas` and appear as metrics `custom:<id>`, usable in the screener, scoring models, and the backtester. |
| `quant/nl_search.py` (PRD §2.4) | **Fast path first:** regex/trie matching of an exact ticker, company name, sector/industry name, or preset name, with zero LLM calls. Otherwise **one LLM call** with a JSON-schema response format constrained to a Pydantic v2 `FilterAST`: conditions `{metric_id enum, op ∈ >, >=, <, <=, between, in, value(s)}`, sector/industry enums, tracker conditions (`net_insider_buy_90d > 0`, `congress_buy_60d`, `super_investor_holders ≥ k`), optional preset and sort. Validate with Pydantic; one repair retry with the validation error; then 422. Prompt text lives in YAML (e.g. `config/nl_search.yaml`), not Python. Uses the isolated limiter from decision 7. Zero-result and failed queries go to `nl_search_log`. |
| UI | Search box on the Screener that renders parsed conditions as editable/removable chips, with one-click handoff to the screener, "save as model", or "add results to watchlist". |
| `quant/filing_diff.py` (PRD §3.5) | Fetches the two most recent 10-Ks (and 10-Qs) and extracts Item 1A and Item 7 (sec-api provider first, keyless `_sec_extract_section` as fallback). Sentence-segments, normalizes, and fuzzy-matches (difflib ratio ≥ 0.85 counts as unchanged). Outputs added/removed sentences classified by a keyword lexicon in `config/red_flags.yaml` (litigation, going concern, liquidity/covenant, customer concentration, material weakness, cybersecurity, restatement), shown next to the Beneish M-Score. Optional LLM summary of added text (off by default; isolated limiter). Shown on the stock page and in the deep-run report. |
| X-Ray completion | Factor drift vs the previous `xray_snapshots` row. **TLH candidates:** open lots with unrealized loss ≥ a configured threshold, plus a wash-sale warning when the same symbol was bought within ±30 days (from `transactions`). If `portfolio_ledger` doesn't expose lot-level detail, add a pure function there (no I/O). |

### Tests

- `test_quant_formula.py`: rejects attributes / calls / imports / lambdas / comprehensions
- `test_quant_nl_search.py`: LLM mocked; schema enforcement; fast path makes no LLM call; never emits numbers that weren't in the query
- `test_quant_filing_diff.py`
- `test_portfolio_ledger.py`: additions for lot-level/TLH helpers
- Web route tests for the new endpoints

### Exit criteria

- NL queries map to valid ASTs or fail with a clear 422.
- Formulas usable end to end.
- Filing diff works for a sample filer.
- TLH list shown.

---

## 9. Phase F — Optional SaaS promotion (unscheduled)

Only if the local-single-user assumption changes. Requires `docs/PHASES.md` Phase 1
(web UI security hardening) first.

- PostgreSQL 16 (already in `docker-compose.yml`) replacing SQLite.
- Object storage for `data/quant`.
- CDN-served compressed Arrow snapshot plus a Rust/WASM scoring core for < 20 ms client-side recalculation.
- Clerk/Auth.js authentication plus Stripe tiers.
- NATS JetStream for event fan-out.
- Plaid/SnapTrade read-only broker sync.
- Commercial data redistribution licenses (PRD Phase 0.1).

---

## 10. Cross-cutting requirements

- **Compliance:** persistent research-only / not-advice disclaimer on the screener, backtest, disclosures, and reports; data-delay disclosure; SEC fair-access User-Agent and rate limit.
- **Observability:** each pipeline step logs its duration and row counts; the quality report is exposed at `/api/quant/status` and shown in Settings.
- **Docs:** update AGENTS.md (architecture, config table) and `docs/DESIGN.md` at the end of each phase.
- **Quality gates per phase:** `pytest tests/`, `black --check`, `isort --check-only`, `flake8 src/` all clean. New `quant/` modules should be mypy-clean even though mypy is advisory repo-wide.
- **Offline tests:** fixtures only, patch `tools._http.SESSION.get`, temp data dirs.

---

## 11. Sequencing and timeline

| Phase | Focus | Weeks | Depends on |
|---|---|---|---|
| A | Data foundation & forensic scores | 1–3 | — |
| B | Scoring engine & screener | 4–6 | A |
| C | Regulatory trackers, convergence, alerts | 7–9 | A (snapshot for top-decile); partially B |
| D | PIT backtester | 10–13 | A (facts/prices), B (models) |
| E | NL search, formula sandbox, filing diff, X-Ray | 14–16 | B (formula, NL search); filing diff only needs A |
| F | SaaS promotion | Unscheduled | Local assumption change + PHASES.md Phase 1 |

With two workstreams, Phase C and the filing-diff part of Phase E can run in parallel with Phase D.

```mermaid
flowchart LR
    A["A: Data foundation"] --> B["B: Scoring and screener"]
    A --> C["C: Trackers and alerts"]
    B -.-> C
    A --> D["D: PIT backtester"]
    B --> D
    B --> E1["E: Formula and NL search"]
    A --> E2["E: Filing diff"]
    D --> F["F: SaaS (optional)"]
    E1 --> F
```

---

## 12. Resolved decisions (2026-11-30)

| # | Question | Decision |
|---|---|---|
| 1 | Paid data budget | **Keyless only for now** (SEC EDGAR + yfinance + FRED). Paid providers remain optional plug-ins via `ROUTER`; delisted coverage and the 2006 backtest start wait for a paid source. |
| 2 | Congress tracker | **Require a paid provider**; the tracker is hidden and labeled "requires provider" when none is configured. |
| 3 | Universe size | **S&P 500 + Nasdaq-100 first** (`QUANT_UNIVERSE_INDICES=SP500,NDX`, ~510–525 unique stocks). Full US exchanges (`QUANT_UNIVERSE_EXCHANGES`) and ETFs are enabled later via config, with no schema change. |
| 4 | CrewAI integration | **Yes**: inject `{quant_data}` (factor ranks + F/Z/M scores) into the fundamental and risk prompts in Phase B. |
| 5 | NL search model | **Dedicated fast/cheap Gemini Flash-class model via OpenRouter** (`NL_SEARCH_MODEL`), falling back to `LLM_MODEL`. |
| 6 | Phase order | **A → B → C → D → E** (trackers and alerts before the backtester). |

Tech-stack decisions are recorded in [QUANT_TECH_STACK.md](QUANT_TECH_STACK.md) section 9.

---

## 13. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Look-ahead leakage | Single `facts_as_of` read path + regression tests |
| Survivorship bias | Coverage report + banner + paid-source option |
| SEC rate limits / blocks | Token bucket, compliant User-Agent, incremental fetch |
| XBRL tag inconsistency | Alias map + null-rate gates + spot checks |
| yfinance throttling on 5,000-ticker pulls | Chunking/backoff, Polygon grouped-daily when keyed, 24h reuse |
| Vendor terms (Senate eFD, redistribution) | Keyed providers only, no ToS-violating scraping, local personal use |
| LLM hallucination in search | Schema-constrained AST, no generated numbers, Pydantic validation |
| Global LLM budget interference | Isolated limiter for NL search / filing-diff summaries |
| Disk growth | Yearly price partitions; snapshot retention (keep 30 daily snapshots plus all month-ends) |
