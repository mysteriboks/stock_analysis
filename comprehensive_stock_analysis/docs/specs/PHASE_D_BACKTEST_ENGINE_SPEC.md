# Phase D Spec — Point-in-Time Survivorship-Aware Backtester & Validation

**Status:** Draft (Ready for Approval)  
**Prepared:** 2026-12-01  
**Parent plan:** [QUANT_ENHANCEMENT_PLAN.md](../QUANT_ENHANCEMENT_PLAN.md), [QUANT_TECH_STACK.md](../QUANT_TECH_STACK.md)  
**Prerequisite:** Phases A–C complete

> [!WARNING]
> **Data reality & survivorship transparency.** Keyless SEC EDGAR `companyfacts` XBRL coverage begins roughly **2010–2011** (phased XBRL mandate), and keyless `yfinance` omits price history for delisted equities. The Phase D backtester therefore tracks an explicit `coverage` report (`pit_start_date`, `delisted_securities_total`, `delisted_with_prices`, `survivorship_biased: bool`) and renders a prominent **"Survivorship-Biased Universe"** banner in the UI whenever exited/delisted securities lack complete delist price series. Adding a delisted-aware price provider (`PolygonProvider`, EODHD, or Sharadar) resolves this automatically without changing the engine or storage schemas.

---

## 1. Outcome

Deliver a point-in-time (PIT) quantitative portfolio backtester (`quant/backtest/`) over month-end Parquet partitions (`pit/monthly/<YYYY-MM>.parquet`) and benchmark series (`benchmarks.parquet`) that lets users evaluate any of the **9 preset scoring models** or saved custom `scoring_models`:

1. **Zero-look-ahead PIT monthly partitions (`pit_store.py`)** built strictly through `facts_as_of(cik, month_end_date)` (`filed < as_of_date`) plus adjusted close prices, corporate actions, and SPY/3-month T-bill benchmarks.
2. **Equal-weight portfolio simulation (`engine.py`)** supporting 5 / 10 / 20-year (or max available) lookbacks, `top_n ∈ {10, 20, 30, 50}`, month-end close or next-trading-day open execution timing, configurable transaction costs in bps, automatic T-bill yield allocation for unfilled slots when `< N` equities qualify, dividend reinvestment via adjusted closes, and deterministic delisting exit rules.
3. **Institutional return analytics (`metrics.py`)** computing CAGR, total return, annualized volatility, Sharpe (excess over 3m T-bill), Sortino, Max Drawdown, Calmar, Win Rate, annual turnover, excess return vs. SPY, underwater drawdown curves, and monthly/annual return heatmaps.
4. **Statistical validation (`validation.py`)** providing rolling **Walk-Forward Optimization** (in-sample candidate selection + out-of-sample stitched equity curve + IS/OOS Sharpe degradation ratio) and seeded **Block-Bootstrap Monte Carlo** simulation (1,000 resamples yielding CAGR & max-drawdown percentiles and probability of beating SPY).
5. **Isolated background runner & `#/backtest` SPA (`runner.py`, `web/routes/backtest.py`, `backtest.js`)** executing on its own single-worker thread pool (never touching `JobManager`, `llm_budget`, or `token_meter`), polled at 1s intervals just like analysis runs.

---

## 2. Current contracts and constraints

| Area | Current implementation | Phase D constraint |
|---|---|---|
| Historical fundamentals | `quant/sec_facts.py` enforces conservative D+1 visibility via `facts_as_of(cik, as_of_date)`. | Month-end partition builder must call `facts_as_of(cik, month_end)` exclusively — never read latest snapshot Parquets backward. |
| Scoring engine | `quant/scoring/engine.py` exposes pure vectorized `score_universe(df, spec, filters=..., missing_policy=...)`. | Reuse `score_universe()` identically per rebalance date so backtest selections match live screener rankings 1:1. |
| Concurrency & LLM safety | `web/jobs.py` `JobManager` runs single-worker CrewAI analyses and resets process-global `llm_budget`/`token_meter`. | `quant/backtest/runner.py` uses its own independent `ThreadPoolExecutor(max_workers=1)` and **never** imports or mutates `llm_budget`, `token_meter`, or `JobManager`. |
| FRED & price sources | `tools/free_data_collection.py` fetches FRED series cleanly with fallback proxies; `quant/prices.py` stores `prices/year=*.parquet` & `corp_actions.parquet`. | Fetch `DTB3`/`TB3MS` via existing FRED integration (falling back to constant 2.0% annualized yield if unreachable/offline) and SPY total return via adjusted close. |
| SQLite & artifacts | `web/db.py` manages `data/app.db` (WAL mode, `busy_timeout=5000`). | Store run metadata/status in SQLite `backtest_runs` and large curves/trade logs in `data/quant/backtests/<run_id>.json` written atomically. |
| SPA UI | `web/templates/index.html`, vanilla JS ES modules (`web/static/js/app.js`), Chart.js — no build step. | Add `#/backtest` sidebar nav link, view section, Chart.js equity + drawdown charts, HTML monthly return grid, sortable trade log, and WF/MC tabs. |

---

## 3. Storage and schema contracts

### 3.1 Parquet & Artifact Layout (`QUANT_DATA_DIR`)

| Path | Format | Contents / Notes |
|---|---|---|
| `pit/monthly/<YYYY-MM>.parquet` | Parquet (Snappy) | One row per `(month_end_date, security_id)` containing PIT metrics computed strictly from `facts_as_of(cik, month_end)` and trailing prices up to `month_end`. |
| `benchmarks.parquet` | Parquet | Columns: `date` (ISO trading date), `spy_close`, `spy_adj_close`, `spy_daily_ret`, `tbill_annual_pct`, `tbill_daily_ret`. |
| `backtests/<run_id>.json` | JSON (atomic write) | Full backtest payload: `config`, `coverage`, `metrics`, `equity_curve`, `benchmark_curve`, `drawdown_curve`, `monthly_returns`, `annual_returns`, `trades`, optional `walk_forward`, optional `monte_carlo`. |

### 3.2 SQLite `backtest_runs` table (`web/db.py`)

Added idempotently to `_SCHEMA`:

| Column | Type | Nullable | Semantics |
|---|---|---|---|
| `id` | `TEXT` | No | Primary key (UUID hex) |
| `model_name` | `TEXT` | No | Display name of scored preset or custom model |
| `config_json` | `TEXT` | No | Serialized `BacktestRequest` |
| `status` | `TEXT` | No | `"queued"`, `"running"`, `"completed"`, `"failed"` |
| `progress` | `REAL` | No | Progress fraction `0.0–1.0` |
| `error` | `TEXT` | Yes | Error detail when `status == "failed"` |
| `artifact_path` | `TEXT` | Yes | Filesystem path to `data/quant/backtests/<id>.json` |
| `summary_json` | `TEXT` | Yes | Compact JSON summary (`cagr_pct`, `sharpe`, `max_drawdown_pct`, `excess_cagr_pct`, `survivorship_biased`) |
| `created_at` | `TEXT` | No | ISO-8601 UTC timestamp |
| `started_at` | `TEXT` | Yes | ISO-8601 UTC timestamp |
| `finished_at` | `TEXT` | Yes | ISO-8601 UTC timestamp |

### 3.3 Pydantic v2 Contracts (`quant/backtest/schemas.py`)

- `BacktestRequest`:
  - `preset_id: Optional[str] = "weighted_ranking"`
  - `model_id: Optional[str] = None`
  - `model: Optional[ScoringModelSpec] = None`
  - `filters: List[UniverseFilter] = Field(default_factory=list)`
  - `lookback_years: int = Field(default=10, ge=1, le=30)` (capped to earliest PIT month available)
  - `top_n: Literal[10, 20, 30, 50] = 20`
  - `rebalance_timing: Literal["month_end_close", "next_open"] = "month_end_close"`
  - `tx_cost_bps: float = Field(default=10.0, ge=0.0, le=500.0)`
  - `reinvest_dividends: bool = True`
  - `run_walk_forward: bool = False`
  - `run_monte_carlo: bool = False`
  - `monte_carlo_seed: int = 42`
- `CoverageReport`: `pit_start_date`, `pit_end_date`, `months_evaluated`, `universe_securities`, `delisted_securities_total`, `delisted_with_prices`, `survivorship_biased: bool`, `note: str`
- `BacktestStatusResponse`: `id`, `model_name`, `status`, `progress`, `error`, `created_at`, `started_at`, `finished_at`, `summary: Optional[Dict[str, Any]]`, `result: Optional[Dict[str, Any]]`

---

## 4. Module specifications

### `quant/backtest/pit_store.py`
- **`build_benchmarks(*, data_dir: Optional[Path] = None, years: int = 20) -> pd.DataFrame`**:
  - Fetches daily SPY OHLCV + adjusted close (using `yfinance` / `ROUTER.get_daily_bars`) and 3-month Treasury yield (`DTB3` via FRED CSV/API or `^IRX` yfinance proxy fallback, defaulting to `0.02` when unreachable).
  - Forward-fills yields across trading dates, derives daily risk-free return `(1 + annual_yield)**(1/252) - 1`, and atomically writes `benchmarks.parquet`.
- **`build_pit_monthly_partitions(*, start_date: Optional[date] = None, end_date: Optional[date] = None, data_dir: Optional[Path] = None) -> Dict[str, Any]`**:
  - Determines last trading day / calendar month-end for each month in `[start_date, end_date]`.
  - Reads `security_master.parquet` (including **inactive/delisted** rows whose `[first_seen, last_seen]` overlaps the month!) and loads partitioned `prices` + `corp_actions`.
  - For each month-end `T`, calls `facts_as_of(cik, T)` and `compute_ttm(facts, T)` for every active-at-`T` security, computes cross-sectional metrics via `compute_metrics()`, applies the liquidity screen (`market_cap >= $50M`, `20d median dollar volume >= $1M` when volumes exist), and writes `pit/monthly/<YYYY-MM>.parquet`.
- **`load_pit_months(...)` & `load_benchmarks(...)`**: read-only loaders caching/concatenating partitions cleanly inside DuckDB or PyArrow.

### `quant/backtest/engine.py`
Pure vectorized simulation over PIT partitions + daily/monthly price series (`run_backtest(...) -> Dict[str, Any]`):
- **Portfolio construction on rebalance date `T`**:
  1. Scores qualifying universe at `T` via `score_universe(pit_df, model_spec, filters=req.filters)`.
  2. Selects top `K = min(top_n, len(scored_df))` tickers at equal target weight `1.0 / top_n`.
  3. Unfilled slot weight `(top_n - K) / top_n` is invested in the 3-month T-bill cash sleeve earning `tbill_daily_ret`.
- **Execution timing & dividends**:
  - `month_end_close`: executes at close of the last trading day of month `M`.
  - `next_open`: executes at next trading session open (or close fallback if open absent).
  - When `reinvest_dividends=True`, uses split+dividend `adj_close` total returns; otherwise uses split-only `close` returns plus discrete cash dividends from `corp_actions.parquet`.
- **Transaction costs & turnover**:
  - Computes one-way weight turnover `0.5 * sum(|w_target - w_pre_rebalance|)` and deducts `turnover * 2 * (tx_cost_bps / 10_000)` at each rebalance, recording every buy, sell, and hold-weight shift in the trade log.
- **Deterministic delisting exits** (on `corp_actions.parquet` `delist_*` events mid-month):
  - `delist_bankrupt` → `-100%` (`exit_return = -1.0`, logged as `delist_bankrupt`).
  - `delist_acquired` → exits at last traded price (`exit_return` computed cleanly to final close).
  - `delist_other` → deterministic rule: exits at last price if trailing 20-day return `> -0.50`, else `-100%` (`-1.0`).
- **Performance target**: full 20-year (up to ~240 monthly rebalances across ~500–5,000 stocks) completes in `< 5 s` via pre-indexed NumPy/pandas price matrices.

### `quant/backtest/metrics.py`
Pure analytics functions (`compute_backtest_metrics(portfolio_series, benchmark_series, rf_series, trades)`):
- Returns: `total_return_pct`, `cagr_pct`, `spy_total_return_pct`, `spy_cagr_pct`, `excess_cagr_pct`, `volatility_ann_pct`, `sharpe_ratio`, `sortino_ratio`, `max_drawdown_pct`, `calmar_ratio`, `monthly_win_rate_pct`, `annual_turnover_pct`, `total_tx_cost_pct`, `drawdown_series`, `monthly_returns` (`{year: {month: pct}}`), and `annual_returns` (`[{year, portfolio_pct, spy_pct, excess_pct}]`).

### `quant/backtest/validation.py`
- **`run_walk_forward(pit_months, model_spec, price_panel, benchmarks, *, in_sample_months=36, oos_months=12, candidates=(10, 20, 30, 50), tx_cost_bps=10.0)`**:
  - Rolls non-overlapping OOS windows forward: on each step, selects the `top_n` candidate with highest in-sample Sharpe over `[t - IS, t)`, then simulates `[t, t + OOS)` strictly out-of-sample.
  - Outputs stitched OOS vs. average IS Sharpe, **degradation ratio** (`oos_sharpe / is_sharpe`), per-window table (`window`, `chosen_top_n`, `is_sharpe`, `oos_sharpe`, `oos_cagr_pct`), and stitched OOS equity curve.
- **`run_monte_carlo(monthly_returns, spy_monthly_returns, *, n_simulations=1000, block_size=6, seed=42)`**:
  - Performs seeded stationary/circular block bootstrap (`block_size=6` months to preserve serial autocorrelation) across `1,000` simulated paths.
  - Reports CAGR percentiles (`p5`, `p25`, `p50`, `p75`, `p95`), Max Drawdown percentiles (`p5`, `p50`, `p95`), and **`prob_beat_spy_pct`**.

### `quant/backtest/runner.py` & `web/routes/backtest.py`
- `BacktestRunner` wraps a `ThreadPoolExecutor(max_workers=1)`, persists job state transitions (`queued` → `running` → `completed`/`failed`) in SQLite `backtest_runs`, writes full results atomically to `data/quant/backtests/<run_id>.json`, and updates `summary_json` in SQLite. Never calls `llm_budget` or `token_meter`.
- FastAPI routes registered in `web/app.py`:
  - `POST /api/backtest` → validates `BacktestRequest`, enqueues in `BacktestRunner`, returns HTTP `202` `{"id", "status": "queued"}`.
  - `GET /api/backtest/{run_id}` → returns status, progress, summary, and full result payload when completed (404 if unknown).
  - `GET /api/backtest/{run_id}/trades` → paginated/filterable trade log from the run artifact.
  - `GET /api/backtests` → recent runs list from `backtest_runs`.
  - `DELETE /api/backtest/{run_id}` → deletes non-running run record + JSON artifact.

### SPA UI (`#/backtest`)
- Left-sidebar link (`Backtest`) in `web/templates/index.html` + route in `web/static/js/app.js` + `web/static/js/backtest.js`:
  - Configuration form: Preset / Saved Model selector, Lookback (5Y / 10Y / 20Y / Max), Top-N (10 / 20 / 30 / 50), Timing (`month_end_close` / `next_open`), Cost (bps), Dividend Reinvestment toggle, Walk-Forward & Monte Carlo checkboxes, and Run button.
  - Progress card polling `GET /api/backtest/{id}` every 1s until completion.
  - **Coverage & Survivorship Banner**: highlighted warning banner whenever `coverage.survivorship_biased === true`, displaying PIT window and delisted coverage counts.
  - Tabs inside results: **Overview** (Metrics tiles + Chart.js Equity Curve vs. SPY + Underwater Drawdown Chart + Annual Return bars), **Monthly Heatmap** (Year × Jan–Dec color-coded table + YTD), **Trade Log** (sortable/searchable entries + delisting tags), **Walk-Forward**, and **Monte Carlo** (percentile band & P(beat SPY) distribution).
  - **Recent Backtests** table at the bottom to reload or delete past runs.

---

## 5. Delivery sequence

### D1 — `backtest_runs` schema, PIT Monthly Store, & Benchmarks
1. Add `backtest_runs` table & helpers to `web/db.py`.
2. Implement `quant/backtest/__init__.py`, `quant/backtest/schemas.py`, and `quant/backtest/pit_store.py` (`build_benchmarks`, `build_pit_monthly_partitions`, `load_pit_months`, `load_benchmarks`).
3. Add `build-benchmarks` and `build-pit-store` subcommands to `quant/__main__.py`.
4. Add `tests/test_quant_pit_store.py` verifying strict zero-look-ahead (`filed > T` never enters `<YYYY-MM>.parquet`) and delisted inclusion prior to delist date.
- **Exit:** PIT partitions and benchmarks build cleanly offline with verified D+1 look-ahead isolation.

### D2 — Core Backtest Simulation Engine & Return Metrics
1. Implement `quant/backtest/metrics.py` (`compute_backtest_metrics`).
2. Implement `quant/backtest/engine.py` (`run_backtest`) handling `month_end_close`/`next_open`, equal weight, T-bill cash sleeve, transaction costs, dividend reinvestment, and all 3 delisting exit rules.
3. Add `tests/test_quant_backtest_engine.py` (3-month hand-computed toy universe matching expected returns within `0.05%`, T-bill fallback, `delist_bankrupt` `-100%`, `delist_acquired` last price, `delist_other` 20d heuristic, and bps transaction costs) and `tests/test_quant_backtest_metrics.py`.
- **Exit:** Engine reproduces hand-computed toy returns within `0.05%` and passes all delisting/cost edge cases.

### D3 — Walk-Forward, Monte Carlo Validation & Isolated Runner
1. Implement `quant/backtest/validation.py` (`run_walk_forward`, `run_monte_carlo`).
2. Implement `quant/backtest/runner.py` (`BacktestRunner`, isolated single-worker executor writing SQLite + atomic JSON artifacts).
3. Add `tests/test_quant_validation.py` testing seeded Monte Carlo determinism and rolling Walk-Forward IS/OOS splits without look-ahead leakage.
- **Exit:** Validation metrics and async runner execute deterministically with zero coupling to `JobManager` or `llm_budget`.

### D4 — Backtest API & `#/backtest` SPA View
1. Implement `web/routes/backtest.py` and register in `web/app.py`.
2. Add `#/backtest` view HTML/CSS (`index.html`, `app.css`), route (`app.js`), and interactive module `web/static/js/backtest.js`.
3. Add `tests/test_web_backtest.py` testing submission, polling, completed artifact retrieval, trade log endpoint, deletion, and invalid-input `422` validation.
- **Exit:** Full backtest lifecycle and all UI tabs work cleanly via FastAPI `TestClient`.

### D5 — Documentation, Performance Verification & Full Suite
1. Update `AGENTS.md`, `docs/DESIGN.md`, and this spec (`Status: Complete`).
2. Add a `@pytest.mark.slow` benchmark test verifying a 20-year (240-month) backtest completes in `< 5 s`.
3. Run `black --check`, `isort --check-only`, `flake8`, and full `pytest tests/`.
- **Exit:** All unit/API/benchmark tests pass with 0 failures and docs match implementation.

---

## 6. Acceptance matrix

| Gate | Required checks |
|---|---|
| PIT zero-look-ahead | `test_quant_pit_store.py` confirms no fact with `filed > T` enters any `<YYYY-MM>.parquet` partition and delisted names appear prior to delist date. |
| Simulation accuracy | `test_quant_backtest_engine.py` matches a hand-computed 3-month toy portfolio within `0.05%`; T-bill fallback, bps costs, and all 3 delisting rules pass. |
| Validation & math | `test_quant_backtest_metrics.py` & `test_quant_validation.py` confirm exact Sharpe/Sortino/MDD/Calmar math and seeded Monte Carlo reproducibility. |
| Runtime & isolation | 20-year synthetic run completes in `< 5 s`; `BacktestRunner` never touches `JobManager`, `llm_budget`, or `token_meter`. |
| Survivorship honesty | Coverage report accurately flags `survivorship_biased=True` whenever delisted equities lack prices, rendered prominently in `#/backtest`. |
| Code quality | `pytest tests/`, `black --check`, `isort --check-only`, and `flake8` pass cleanly. |

---

## 7. Out of scope (deferred to Phases E–F)

- NL-to-filter AI search (`quant/nl_search.py`), safe AST custom formula sandbox (`quant/formula.py`), 10-K/10-Q Item 1A/7 filing diffs (`quant/filing_diff.py`), and Portfolio X-Ray drift history + Tax-Loss Harvesting (**Phase E**).
- Rust/WASM in-browser compute and multi-tenant SaaS promotion (**Phase F**).
