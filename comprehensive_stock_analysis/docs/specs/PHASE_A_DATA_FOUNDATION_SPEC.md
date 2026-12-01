# Phase A Spec — Data Foundation & Forensic Scores

**Status:** Complete (offline gates passed; ready for live S&P 500 + Nasdaq-100 backfill)  
**Prepared:** 2026-11-30  
**Parent plan:** [QUANT_ENHANCEMENT_PLAN.md](../QUANT_ENHANCEMENT_PLAN.md), [QUANT_TECH_STACK.md](../QUANT_TECH_STACK.md)  
**Scope:** S&P 500 + Nasdaq-100 constituents first (keyless default)

---

## 1. Outcome

Build a keyless, nightly-refreshable analytical store under `data/quant/` that produces a validated daily Parquet snapshot of **≥ 480 unique liquid S&P 500 + Nasdaq-100 common equities** (~510–525 expected after deduplicating overlap) with **≥ 100 metrics** across 8 categories plus auditable **Piotroski F-Score**, **Altman Z-Score**, and **Beneish M-Score** forensic indicators. The pipeline runs via CLI (`python -m stock_analysis.quant`) and an automated nightly schedule without touching `JobManager`, `llm_budget`, or `token_meter`, and surfaces forensic badges and explicit data-freshness stamps on existing single-stock reports and the web Overview dashboard.

---

## 2. Current contracts and constraints

| Area | Current implementation | Phase A constraint |
|---|---|---|
| Dependencies | `pyproject.toml` and `requirements.txt` pin `crewai==1.14.5`; `Dockerfile` uses `python:3.11-slim`. | Add `duckdb` and `pyarrow`; bump `Dockerfile` base to `python:3.12-slim`. Pass a clean-env `pip check` + full `pytest` gate before writing Phase A code. |
| Settings | `config/settings.py` anchors `report_output_dir`, `data_output_dir`, and `crew_log_file` to `PROJECT_ROOT` via `anchor_relative_paths_to_project_root`. | Add `QUANT_*` and `SEC_RATE_LIMIT_RPS` settings; include `quant_data_dir` in the `PROJECT_ROOT` path validator. |
| Test isolation | `tests/conftest.py` (`_isolate_runtime_state`) redirects `report_output_dir`, `data_output_dir`, and `crew_log_file` to `tmp_path` and disables Redis. | Also redirect `settings.quant_data_dir` to `tmp_path / "quant"` so tests never read or write developer `data/quant/` artifacts. |
| HTTP | `tools/_http.py` provides the shared `SESSION` with pooling, retry/backoff, and timeouts; tests patch `tools._http.SESSION.get`. | All SEC EDGAR and provider HTTP requests in `quant/` must go through `tools._http.SESSION`. |
| Scheduler & concurrency | `web/jobs.py` serializes LLM runs on a single worker; `web/scheduler.py` runs `APScheduler` `BackgroundScheduler`. | Run the nightly quant pipeline in its own non-LLM scheduler job / executor; never touch `JobManager`, `llm_budget`, or `token_meter`. |
| Reports & UI | `tools/report_tools.py` renders self-contained HTML reports from `{SYM}_chart_data.json`; `web/static/js/dashboard.js` renders the Overview. | Forensic badges and freshness stamps must degrade gracefully (omitted or marked unavailable) when no quant snapshot exists. |

---

## 3. Configuration and storage contracts

### 3.1 Settings (`config/settings.py`)

| Env variable | Field | Default | Notes |
|---|---|---|---|
| `QUANT_ENABLED` | `quant_enabled` | `true` | Master toggle for quant scheduler jobs and UI enrichment |
| `QUANT_DATA_DIR` | `quant_data_dir` | `data/quant` | Anchored to `PROJECT_ROOT` via `anchor_relative_paths_to_project_root` |
| `QUANT_UNIVERSE_INDICES` | `quant_universe_indices` | `SP500,NDX` | Comma-separated index constituents (`SP500,NDX`) for initial ~510–525 stock universe; leave empty to use `QUANT_UNIVERSE_EXCHANGES` |
| `QUANT_UNIVERSE_EXCHANGES` | `quant_universe_exchanges` | `Nasdaq,NYSE,NYSE American,Cboe` | Comma-separated SEC exchange filter used when `QUANT_UNIVERSE_INDICES` is empty (broadening to full US market later) |
| `QUANT_SNAPSHOT_CRON` | `quant_snapshot_cron` | `30 17 * * 1-5` | Nightly snapshot schedule in `America/New_York` |
| `SEC_RATE_LIMIT_RPS` | `sec_rate_limit_rps` | `8.0` | Token-bucket rate ceiling for SEC EDGAR (SEC hard limit is 10 rps) |

### 3.2 Parquet and metadata schemas

All paths below live under `settings.quant_data_dir`.

1. **`security_master.parquet`**

   | Column | Type | Nullable | Semantics |
   |---|---|---|---|
   | `security_id` | `string` | No | Permanent UUID primary key surviving ticker renames (`(cik, share_class)` identity) |
   | `ticker` | `string` | No | Current exchange symbol |
   | `cik` | `string` | No | 10-digit zero-padded SEC CIK |
   | `name` | `string` | No | Issuer name |
   | `exchange` | `string` | No | Exchange label from SEC `company_tickers_exchange.json` |
   | `indices` | `string` | Yes | Comma-separated index membership tags (e.g. `"SP500,NDX"`, `"SP500"`, `"NDX"`) |
   | `sic` | `string` | Yes | 4-digit SIC code from SEC submissions metadata |
   | `asset_type` | `string` | No | `"equity"` or `"etf"` |
   | `active` | `bool` | No | `True` when present in latest universe refresh; `False` when dropped |
   | `first_seen` | `date32` | No | First date observed in security master |
   | `last_seen` | `date32` | No | Most recent date observed active |
   | `delist_reason` | `string` | Yes | Nullable exit tag (populated when known; `None` for active listings) |

2. **`facts/cik=<CIK>.parquet`**

   | Column | Type | Nullable | Semantics |
   |---|---|---|---|
   | `cik` | `string` | No | 10-digit zero-padded SEC CIK |
   | `tag` | `string` | No | XBRL concept tag (e.g. `Revenues`, `Assets`) |
   | `unit` | `string` | No | XBRL unit (`USD`, `shares`, `USD/shares`, `pure`) |
   | `fy` | `int32` | Yes | Fiscal year reported |
   | `fp` | `string` | Yes | `"Q1"`, `"Q2"`, `"Q3"`, `"Q4"`, or `"FY"` |
   | `form` | `string` | No | SEC form (`"10-K"`, `"10-Q"`, `"8-K"`, `"10-K/A"`, `"10-Q/A"`) |
   | `period_start` | `date32` | Yes | `None` for instant balance-sheet facts; start date for duration facts |
   | `period_end` | `date32` | No | Instant date or duration end date |
   | `value` | `float64` | No | As-reported numeric value |
   | `filed` | `date32` | No | SEC filing date (basis for D+1 PIT visibility) |
   | `accn` | `string` | No | SEC accession number (tie-breaker for same-day amendments) |

3. **`prices/year=<YYYY>.parquet`**

   | Column | Type | Nullable | Semantics |
   |---|---|---|---|
   | `security_id` | `string` | No | Foreign key to `security_master.parquet` |
   | `date` | `date32` | No | Trading date |
   | `open` | `float64` | Yes | Split-unadjusted or raw session open |
   | `high` | `float64` | Yes | Session high |
   | `low` | `float64` | Yes | Session low |
   | `close` | `float64` | No | Session close |
   | `adj_close` | `float64` | No | Split- and dividend-adjusted close |
   | `volume` | `int64` | Yes | Share volume |

4. **`corp_actions.parquet`**

   | Column | Type | Nullable | Semantics |
   |---|---|---|---|
   | `security_id` | `string` | No | Foreign key to `security_master.parquet` |
   | `date` | `date32` | No | Ex-date or event date |
   | `type` | `string` | No | `"split"`, `"dividend"`, `"delist_bankrupt"`, `"delist_acquired"`, or `"delist_other"` |
   | `value` | `float64` | No | Split ratio, cash dividend per share, or exit price |

5. **`snapshots/daily/<YYYY-MM-DD>.parquet`**
   - One row per active liquid security passing the universe gates.
   - Contains identity/metadata columns (`security_id`, `ticker`, `cik`, `name`, `exchange`, `sic`, `sector`, `industry`, `asset_type`), **≥ 100 metric columns** matching `config/metrics.yaml`, forensic columns (`piotroski_f` int nullable, `altman_z` float64 nullable, `beneish_m` float64 nullable, `forensics_json` string), and provenance timestamps (`price_as_of` date32, `latest_filing_date` date32).

6. **`snapshots/latest.json`**
   - JSON object: `{"date": "YYYY-MM-DD", "path": "...", "row_count": int, "quality_report": {...}, "built_at": "ISO-8601"}`.
   - Written atomically via a temporary file in `snapshots/` followed by `os.replace`, and updated **only** when all quality gates pass.

7. **`quant.duckdb`**
   - Local DuckDB database holding views over the Parquet partitions (`security_master`, `prices`, `corp_actions`, `latest_snapshot`). Always rebuildable from Parquet; never treated as authoritative state.

---

## 4. Module specifications

### `quant/sec_client.py`
- `SecClient(rps: float = settings.sec_rate_limit_rps, user_agent: Optional[str] = None)`: wraps `tools._http.SESSION`.
- Enforces a thread-safe token bucket capped at `SEC_RATE_LIMIT_RPS` (default `8.0`).
- Sends `User-Agent: EquityLens <SEC_EDGAR_EMAIL>`; logs a `WARNING` once per process if `sec_edgar_email` is still the default `contact@example.com`.
- Retries transient `429` and `5xx` responses with exponential backoff, respecting `Retry-After` when present.

### `quant/universe.py`
- `build_universe(sec_client: SecClient, indices: Optional[List[str]] = None, exchanges: Optional[List[str]] = None, as_of: Optional[date] = None) -> pd.DataFrame`
- When `QUANT_UNIVERSE_INDICES` is non-empty (default `["SP500", "NDX"]`), resolves S&P 500 + Nasdaq-100 constituents (keyless fetch with a committed fallback constituent seed in `config/universe_seed.json`) and joins them to SEC `company_tickers_exchange.json` for CIK, exchange, and name metadata, populating `indices` (`"SP500,NDX"`, `"SP500"`, or `"NDX"`).
- When `QUANT_UNIVERSE_INDICES` is empty, falls back to exchange-wide SEC `company_tickers_exchange.json` filtering via `QUANT_UNIVERSE_EXCHANGES` (`Nasdaq,NYSE,NYSE American,Cboe`).
- Enriches `sic` from cached/fetched SEC submissions metadata, excludes SIC `6770` (blank checks / SPACs) and non-common equity ticker suffixes (warrants, units, rights, preferred classes such as `.WS`, `-WT`, `W`/`U`/`R` warrant/unit patterns verified against security name).
- Preserves existing `security_id` UUIDs by `(cik, share_class)` across ticker renames; marks previously active tickers absent from the feed as `active=False` with `last_seen` preserved.
- Liquidity gate (applied when building the daily snapshot from prices + shares): `market_cap >= 50_000_000` and 20-day median dollar volume `>= 1_000_000`.

### `quant/sec_facts.py`
- `backfill_facts(ciks: Sequence[str], sec_client: SecClient, max_workers: int = 4) -> Dict[str, Any]`
- `update_facts_incremental(sec_client: SecClient, since_date: date) -> Dict[str, Any]` — inspects SEC EDGAR daily form indices for `10-K`, `10-Q`, `8-K` (and `/A` amendments) and refreshes only CIKs with new filings.
- **`facts_as_of(cik: str, as_of_date: date) -> pd.DataFrame`** — the **sole** read path for historical and snapshot fundamentals:
  - Enforces conservative D+1 PIT visibility: `filed < as_of_date` (a filing submitted on `D` is invisible until `D + 1`).
  - Deduplicates per `(tag, unit, period_start, period_end)` by keeping the row with the maximum `(filed, accn)` among visible rows so restatements filed after `as_of_date` never leak backward.

### `quant/ttm.py` and `config/xbrl_tags.yaml`
- `compute_ttm(facts_df: pd.DataFrame, as_of_date: date, tag_aliases: Dict[str, List[str]]) -> Dict[str, Any]`
- Resolves canonical financial line items via `config/xbrl_tags.yaml` alias precedence (for example `Revenues | RevenueFromContractWithCustomerExcludingAssessedTax | SalesRevenueNet`).
- **Duration items (income statement / cash flow):** selects the latest four non-overlapping quarterly durations (80–100 days each) within the trailing 5 quarters. When only an annual `FY` duration (350–380 days) and `Q1`–`Q3` exist, derives `Q4 = FY - (Q1 + Q2 + Q3)`. Returns prior-year comparative values (`prev_*`) for growth and forensic calculations.
- **Instant items (balance sheet):** uses the latest visible instant `period_end <= as_of_date` (plus prior-year instant for year-over-year ratios and Piotroski/Beneish inputs).

### `quant/prices.py`
- `backfill_prices(universe_df: pd.DataFrame, years: int = 20) -> Dict[str, Any]`
- `update_prices(universe_df: pd.DataFrame, start_date: date, end_date: date) -> Dict[str, Any]`
- Uses `PolygonProvider.get_grouped_daily(date)` (new method on `tools/providers/polygon.py`, one API call per trading day across the market) when `POLYGON_API_KEY` is configured.
- Falls back keyless to batched `yf.download(..., group_by="ticker", auto_adjust=False)` in chunks of 200 tickers with retry/backoff on throttling.
- Writes yearly `prices/year=<YYYY>.parquet` partitions and records splits and dividends into `corp_actions.parquet`.

### `quant/metrics.py` and `config/metrics.yaml`
- `load_metric_registry() -> List[MetricDef]` and `compute_metrics(universe_df, prices_df, fundamentals_df) -> pd.DataFrame`
- `config/metrics.yaml` schema per entry: `id`, `label`, `category` (`valuation`, `profitability`, `growth`, `financial_health`, `dividends`, `technicals`, `metadata`, `line_items`), `unit`, `direction` (`higher` | `lower` | `neutral`), `scorable` (`bool`), `formula` (human-readable string for Phase B audit drawer), `inapplicable_sics` (`List[str]`).
- Must define **≥ 100 metrics** total with **≥ 45 scorable** metrics. Technical/momentum/volatility metrics reuse `tools/_indicators.py` primitives where applicable.

### `quant/forensics.py`
Pure functions returning `ForensicResult(value, components, inputs, reason_if_none)`:

- **`piotroski_f_score(curr: Mapping[str, float], prev: Mapping[str, float]) -> ForensicResult`** (0–9):
  1. `roa_positive`: Net Income / Beginning Total Assets > 0
  2. `cfo_positive`: Operating Cash Flow > 0
  3. `delta_roa_positive`: ROA(t) > ROA(t−1)
  4. `accruals_quality`: Operating Cash Flow > Net Income
  5. `delta_leverage_down`: Long-Term Debt / Avg Assets(t) < Long-Term Debt / Avg Assets(t−1) (or 0 debt in both)
  6. `delta_liquidity_up`: Current Ratio(t) > Current Ratio(t−1)
  7. `no_dilution`: Shares Outstanding(t) <= Shares Outstanding(t−1)
  8. `delta_gross_margin_up`: Gross Margin(t) > Gross Margin(t−1)
  9. `delta_asset_turnover_up`: Asset Turnover(t) > Asset Turnover(t−1)

- **`altman_z_score(curr: Mapping[str, float], market_cap: float, sic: Optional[str]) -> ForensicResult`**:
  - Formula: `Z = 1.2 * X1 + 1.4 * X2 + 3.3 * X3 + 0.6 * X4 + 1.0 * X5`, where `X1 = Working Capital / Total Assets`, `X2 = Retained Earnings / Total Assets`, `X3 = EBIT / Total Assets`, `X4 = Market Cap / Total Liabilities`, `X5 = Revenue / Total Assets`.
  - Returns `value=None` with `reason_if_none` for Financials (SIC `6000`–`6999`) and Utilities (SIC `4900`–`4999`).

- **`beneish_m_score(curr: Mapping[str, float], prev: Mapping[str, float], sic: Optional[str]) -> ForensicResult`**:
  - Formula: `M = -4.84 + 0.92*DSRI + 0.528*GMI + 0.404*AQI + 0.892*SGI + 0.115*DEPI - 0.172*SGAI + 4.679*TATA - 0.327*LVGI`.
  - Flags manipulation risk when `value > -1.78`.
  - Returns `value=None` with `reason_if_none` for Financials (SIC `6000`–`6999`) or when required prior-year inputs are missing.

### `quant/quality.py`
- `evaluate_quality(snapshot_df: pd.DataFrame, prev_latest: Optional[Dict[str, Any]]) -> QualityReport`
- Gates:
  - Minimum row count floor (`>= 480` for the S&P 500 + Nasdaq-100 equity scope; configurable override for test/subset or expanded full-market runs).
  - Row count delta within `±10%` of `prev_latest["row_count"]` when a previous snapshot exists.
  - Zero duplicate `security_id` values.
  - Per-metric null rate below configured ceiling for core valuation/profitability/technical fields.
  - Non-destructive outlier diagnostics recorded in the report (ratios may be flagged/clipped on display, never silently dropped from storage).

### `quant/snapshot.py`, `quant/pipeline.py`, and `quant/__main__.py`
- `run_pipeline(as_of_date: Optional[date] = None, incremental: bool = True) -> PipelineResult`
- Sequence: `universe → prices → facts → metrics → forensics → quality → write daily parquet → prune retention → atomic latest.json`.
- If `quality.passed` is `False`, preserves existing `latest.json`, logs a `WARNING`, and appends a failure entry to SQLite `alerts_log`.
- Retention policy: keep the latest 30 daily snapshots plus all month-end snapshots; prune older daily files.
- CLI (`python -m stock_analysis.quant`): `build-universe`, `backfill-facts`, `backfill-prices`, `build-snapshot [--date YYYY-MM-DD]`, `status`.
- Nightly scheduler (`web/scheduler.py`): when `QUANT_ENABLED` is `true`, register an internal system job running `run_pipeline` on `QUANT_SNAPSHOT_CRON` (`America/New_York`).

### Report and Overview quick win (`tools/report_tools.py`, `web/static/js/dashboard.js`)
- `render_html_report()` and `<SYM>_chart_data.json` read the latest snapshot row for `symbol` (via a lightweight helper in `quant/snapshot.py`) when available:
  - Attach `forensics` (`piotroski_f`, `altman_z`, `beneish_m`, plus breakdown/status) and `freshness` (`price_as_of`, `latest_filing_date`).
  - Render forensic risk badges and explicit "Data as of" timestamps on both the HTML report and the Overview tab (`dashboard.js`), degrading cleanly when no snapshot exists.

---

## 5. Delivery sequence

### A0 — Dependency and Docker gate
1. Test `pip install duckdb pyarrow` alongside pinned `crewai[anthropic,google-genai]==1.14.5` in a clean virtualenv; run `pip check` and full `pytest tests/`.
2. Add `duckdb` and `pyarrow` to `pyproject.toml` and `requirements.txt`.
3. Update `Dockerfile` base image from `python:3.11-slim` to `python:3.12-slim`.
4. Update `tests/conftest.py` to isolate `settings.quant_data_dir` to `tmp_path / "quant"`.
- **Exit:** `pip check` clean, Docker image builds, existing test suite passes unchanged.

### A1 — Settings, SEC client, and S&P 500 + Nasdaq-100 universe
1. Add `QUANT_*` and `SEC_RATE_LIMIT_RPS` settings to `config/settings.py` and commit the fallback constituent seed (`config/universe_seed.json`).
2. Implement `quant/sec_client.py` and `quant/universe.py`.
3. Add offline fixture tests `tests/test_quant_universe.py`.
- **Exit:** Security master builds reproducibly for S&P 500 + Nasdaq-100 constituents joined with fixture `company_tickers_exchange.json`, preserving UUIDs across ticker renames and supporting exchange-wide fallback when `QUANT_UNIVERSE_INDICES` is empty.

### A2 — PIT SEC facts and TTM engine
1. Implement `quant/sec_facts.py` (`backfill_facts`, `update_facts_incremental`, `facts_as_of`).
2. Author `config/xbrl_tags.yaml` and implement `quant/ttm.py`.
3. Add `tests/test_quant_sec_facts.py` (D+1 look-ahead and restatement tests) and `tests/test_quant_ttm.py` (Q4 derivation from FY − Q1..Q3).
- **Exit:** Zero look-ahead leakage in `facts_as_of` across restatements and boundary dates.

### A3 — Price history and corporate actions
1. Add `PolygonProvider.get_grouped_daily(date)` to `tools/providers/polygon.py`.
2. Implement `quant/prices.py` (yfinance 200-ticker chunked default + Polygon grouped-daily path) writing yearly Parquet partitions and `corp_actions.parquet`.
3. Add `tests/test_quant_prices.py` (mocked yfinance/Polygon).
- **Exit:** Price backfill and incremental update produce valid yearly Parquet partitions and split/dividend records.

### A4 — Metric library and forensic scores
1. Author `config/metrics.yaml` (≥ 100 metrics, ≥ 45 scorable across 8 categories) and implement `quant/metrics.py`.
2. Implement `quant/forensics.py` (Piotroski F, Altman Z, Beneish M).
3. Add `tests/test_quant_metrics.py` and `tests/test_quant_forensics.py` (textbook worked examples with hand-verified outputs).
- **Exit:** All ≥ 100 metrics compute without error on fixture data; F/Z/M match textbook worked calculations and exclude inapplicable SIC sectors.

### A5 — Quality gates, pipeline, CLI, and scheduler
1. Implement `quant/quality.py`, `quant/snapshot.py` (plus DuckDB view builder), `quant/pipeline.py`, and `quant/__main__.py`.
2. Wire the nightly `QUANT_SNAPSHOT_CRON` job in `web/scheduler.py`.
3. Add `tests/test_quant_quality.py` and `tests/test_quant_pipeline.py` (verify failed gate preserves prior `latest.json` and logs alert).
- **Exit:** End-to-end mocked pipeline run builds snapshot + `latest.json` and passes retention/quality checks.

### A6 — Report/UI quick win, live validation, and docs
1. Surface F/Z/M badges and `price_as_of` / `latest_filing_date` stamps in `tools/report_tools.py` and `web/static/js/dashboard.js` (plus tests).
2. Run a live S&P 500 + Nasdaq-100 backfill + snapshot build, perform **20 random ticker spot checks** against SEC EDGAR filings, and benchmark incremental runtime (`< 15 min`).
3. Update `AGENTS.md` and `docs/DESIGN.md` with Phase A architecture and new settings.
- **Exit:** Live snapshot contains ≥ 480 unique liquid S&P 500 + Nasdaq-100 equities with ≥ 100 metrics; spot checks match; all automated quality gates pass.

---

## 6. Acceptance matrix

| Gate | Required checks |
|---|---|
| Installation | Clean virtualenv and `python:3.12-slim` Docker build install `duckdb` + `pyarrow` alongside `crewai==1.14.5`; `pip check` clean. |
| PIT / Look-ahead | `facts_as_of(cik, T)` excludes all facts with `filed >= T` and ignores post-`T` restatements in automated tests. |
| Forensic accuracy | `test_quant_forensics.py` matches textbook worked examples for Piotroski F, Altman Z, and Beneish M, and returns `None` with reason for excluded SIC codes. |
| Quality gates | Failed row-count, duplicate-ID, or null-rate gates leave `snapshots/latest.json` untouched and record an alert log entry. |
| Performance & coverage | Live S&P 500 + Nasdaq-100 snapshot covers ≥ 480 unique liquid equities and ≥ 100 metrics; incremental nightly pipeline completes in < 15 minutes; 20 EDGAR spot checks match. |
| Isolation & regressions | `tests/conftest.py` isolates `quant_data_dir`; quant scheduler never touches `JobManager`/`llm_budget`/`token_meter`; reports render cleanly without a snapshot. |
| Code quality | `pytest tests/`, `black --check src/ tests/`, `isort --check-only src/ tests/`, `flake8 src/`, and `mypy src/stock_analysis/quant` all pass. |

---

## 7. Out of scope (deferred to Phases B–F)

- Multi-factor scoring engine, 9 preset models, custom model builder, and `#/screener` UI (**Phase B**).
- `{quant_data}` side-channel injection into CrewAI prompts and Portfolio Factor X-Ray (**Phase B**).
- SEC Form 4, 13F Super Investor, Congressional STOCK Act trackers, price chart overlays, and smart-money convergence (**Phase C**).
- Month-end PIT backtest partitions, survivorship-aware simulation engine, and walk-forward/Monte Carlo validation (**Phase D**).
- NL-to-filter AI search, AST formula sandbox, 10-K/10-Q filing diffs, and tax-loss harvesting (**Phase E**).
- Multi-tenant SaaS promotion: Postgres, S3/R2, Rust/WASM, Clerk, Stripe, NATS (**Phase F**).
