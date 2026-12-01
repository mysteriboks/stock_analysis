# Phase B Spec — Multi-Factor Scoring Engine & Screener

**Status:** Complete  
**Prepared:** 2026-12-01  
**Parent plan:** [QUANT_ENHANCEMENT_PLAN.md](../QUANT_ENHANCEMENT_PLAN.md), [QUANT_TECH_STACK.md](../QUANT_TECH_STACK.md)  
**Prerequisite:** Phase A complete (live S&P 500 + Nasdaq-100 snapshot published)

---

## 1. Outcome

Deliver a server-side multi-factor scoring engine (`quant/scoring/`) over the daily Parquet snapshot, supporting all **9 preset methodologies**, custom weighted models persisted in SQLite (`scoring_models`), strict **filter-before-scoring** and configurable missing-data rules (`exclude` vs. `renormalize`), full per-metric **score auditability** (breakdown rows reconciling to the composite within `0.01`), side-by-side **model comparison**, an interactive `#/screener` SPA view, `{quant_data}` side-channel injection into CrewAI prompts, and **Portfolio Factor X-Ray v1** inside `#/portfolio`.

---

## 2. Current contracts and constraints

| Area | Current implementation | Phase B constraint |
|---|---|---|
| Daily snapshot | `quant/snapshot.py` publishes `snapshots/latest.json` and daily Parquet files under `QUANT_DATA_DIR`. | Phase B reads the latest snapshot Parquet read-only; routes return a clear 404/empty state when no snapshot exists yet. |
| Metric registry | `config/metrics.yaml` defines 107 metrics across 8 categories (`load_metric_registry()` in `quant/metrics.py`). | Every preset and custom model must validate `metric_id` against `load_metric_registry()` and reject unknown IDs with HTTP `422`. |
| SQLite persistence | `web/db.py` manages `data/app.db` (WAL mode, per-call connections). | Add idempotent `scoring_models` table to `_SCHEMA`; keep DB access in `web/db.py` and routes, keeping `quant/scoring/` pure functions with zero DB I/O. |
| Web app & SPA | `web/app.py`, `web/templates/index.html`, and vanilla JS ES modules (`web/static/js/app.js`) — no build step. | Register `screener.router` in `app.py`; implement `#/screener` using hand-written windowed table rendering (~150 lines) instead of TanStack Table. |
| CrewAI flow | `crew/flow_crew.py` injects verbatim side-channel variables into `config/flow_tasks.yaml`; `tests/test_flow_tasks_config.py` guards `_KNOWN_INPUTS`. | Add `"quant_data"` to `_KNOWN_INPUTS`, populate it in `StockAnalysisFlow._inputs()`, and degrade cleanly to `"Quant snapshot not available."` when absent. |
| Portfolio ledger | `tools/portfolio_ledger.py` computes FIFO positions purely; `web/routes/portfolio.py` and `static/js/portfolio.js` serve the dashboard. | Keep `portfolio_ledger.py` pure (no I/O); score open positions in `/api/portfolio/xray` and render a Factor X-Ray panel in `portfolio.js`. |
| Performance | Adapted local NFR from `QUANT_TECH_STACK.md`. | Rescoring 5,000 rows must complete in `< 100 ms` server-side (NumPy vectorized); UI weight sliders debounce at `150 ms`. |

---

## 3. Storage and schema contracts

### 3.1 SQLite `scoring_models` table (`web/db.py`)

Added idempotently to `_SCHEMA`:

| Column | Type | Nullable | Semantics |
|---|---|---|---|
| `id` | `TEXT` | No | Primary key (UUID hex) |
| `name` | `TEXT` | No | Unique model name |
| `description` | `TEXT` | No | Optional notes (default `''`) |
| `method` | `TEXT` | No | `"weighted_percentile"`, `"zscore"`, or `"geometric_mean"` |
| `sector_neutral` | `INTEGER` | No | Boolean flag (`0` or `1`, default `0`) |
| `missing_policy` | `TEXT` | No | `"renormalize"` or `"exclude"` (default `"renormalize"`) |
| `factors_json` | `TEXT` | No | JSON array of `{metric_id, weight, direction}` |
| `filters_json` | `TEXT` | No | JSON array of filter specs (default `'[]'`) |
| `created_at` | `TEXT` | No | ISO-8601 UTC timestamp |
| `updated_at` | `TEXT` | No | ISO-8601 UTC timestamp |

### 3.2 Pydantic v2 contracts (`quant/scoring/schemas.py`)

- `FactorWeight`: `metric_id: str`, `weight: float` (`> 0`), `direction: Literal["higher", "lower"]`
- `UniverseFilter`: `field: str` (metric ID or metadata column such as `exchange`, `indices`, `sic`), `op: Literal["gt", "gte", "lt", "lte", "eq", "in", "between"]`, `value: Any`
- `ScoringModelSpec`: `id: Optional[str]`, `name: str`, `description: str = ""`, `method: Literal["weighted_percentile", "zscore", "geometric_mean"]`, `factors: List[FactorWeight]` (non-empty), `filters: List[UniverseFilter] = []`, `missing_policy: Literal["renormalize", "exclude"] = "renormalize"`, `sector_neutral: bool = False`, `exclude_sics: List[str] = []`, `two_stage_top_pct: Optional[float] = None`, `second_stage_metric: Optional[str] = None`
- `MetricBreakdown`: `metric_id`, `label`, `category`, `raw_value`, `normalized_score`, `weight`, `effective_weight`, `weighted_points`, `universe_median`, `sector_median`, `formula`
- `ScoredRow`: `rank`, `security_id`, `ticker`, `name`, `exchange`, `indices`, `sic`, `composite_score`, `piotroski_f`, `altman_z`, `beneish_m`, `metrics: Dict[str, Optional[float]]`, `missing_count: int`
- `ScoreResponse`: `snapshot_date`, `model_name`, `total_universe`, `filtered_count`, `scored_count`, `elapsed_ms`, `items: List[ScoredRow]`
- `AuditResponse`: `symbol`, `snapshot_date`, `model_name`, `composite_score`, `rank`, `breakdown: List[MetricBreakdown]`, `forensics: Dict[str, Any]`
- `CompareModelsResponse`: `snapshot_date`, `model_a`, `model_b`, `items: List[{ticker, name, score_a, rank_a, score_b, rank_b, score_delta, rank_delta}]`

---

## 4. Module specifications

### `quant/scoring/normalize.py`
Pure NumPy/pandas normalization primitives:
- `percentile_rank(values: pd.Series, direction: str) -> pd.Series`:
  - Uses mid-rank tie handling (`rank(method="average", pct=True)`) scaled to `[0.0, 100.0]`.
  - Higher raw values receive higher scores when `direction == "higher"`; inverted (`100.0 - pct` or `rank(ascending=False)`) when `direction == "lower"`. Preserves `NaN` for missing inputs.
- `zscore_winsorized(values: pd.Series, direction: str, clip_sigma: float = 3.0) -> pd.Series`:
  - Computes mean and sample std over non-null finite values (`50.0` for all present entries if `std == 0`).
  - Clips `z = (x - mean) / std` to `[-clip_sigma, +clip_sigma]`, flips sign if `direction == "lower"`, and maps linearly to `[0.0, 100.0]` (`50.0 + (z / clip_sigma) * 50.0`).
- `normalize_series(values: pd.Series, method: str, direction: str, *, sector_series: Optional[pd.Series] = None, min_group_size: int = 5) -> pd.Series`:
  - When `sector_series` is supplied (using 2-digit SIC major group), normalizes within each group having `>= min_group_size` non-null entries and falls back to universe-wide normalization for smaller groups.

### `quant/scoring/presets.py` and `config/scoring_presets.yaml`
Declarative definitions for all **9 preset models** (FR-1.2), all validated against `config/metrics.yaml`:

1. **`weighted_ranking`** — Balanced weighted percentile composite across `pe_ratio` (lower), `ev_to_ebitda` (lower), `fcf_yield` (higher), `roic` (higher), `operating_margin` (higher), `revenue_growth_1y` (higher), `debt_to_equity` (lower), and `momentum_12m_1m` (higher).
2. **`zscore_composite`** — ±3σ winsorized Z-score composite across core value, quality, health, and momentum factors.
3. **`balanced_geometric`** — Weighted geometric mean (`Π max(subscore_i, 1.0)^w_i`) across profitability, valuation, growth, balance-sheet health, and momentum ("no weak link").
4. **`magic_formula`** — Joel Greenblatt's Magic Formula: 50% `ebit_ev_yield` (higher) + 50% `roic` (higher), excluding Financials (`6000-6999`) and Utilities (`4900-4999`).
5. **`piotroski`** — Primary rank on `piotroski_f` (0–9 scaled to 0–100) paired with `fcf_yield` and `roa` tie-breakers.
6. **`income_dividends`** — `dividend_yield` (higher), `fcf_payout_ratio` (lower), `dividend_payout_ratio` (lower), `fcf_yield` (higher), `shareholder_yield` (higher).
7. **`low_volatility`** — `volatility_1y` (lower), `volatility_60d` (lower), `max_drawdown_1y` (higher / less negative), `atr_pct_14` (lower), `debt_to_equity` (lower).
8. **`garp`** — Peter Lynch GARP: `peg_ratio` (lower), `eps_growth_1y` (higher), `revenue_growth_1y` (higher), `roe` (higher), `debt_to_equity` (lower).
9. **`trending_value`** — James O'Shaughnessy two-stage Trending Value: first ranks on a 6-factor value composite (`pe_ratio`, `pb_ratio`, `ps_ratio`, `ev_to_ebitda`, `fcf_yield`, `shareholder_yield`), retains the top decile (`two_stage_top_pct=0.10`, or configurable top-20% for smaller universes), and ranks qualifiers by `return_6m` (`second_stage_metric`).

### `quant/scoring/engine.py`
Pure vectorized scoring engine:
- `apply_filters(df: pd.DataFrame, filters: Sequence[UniverseFilter], exclude_sics: Sequence[str] = ()) -> pd.DataFrame`:
  - Executes strictly **before** normalization (PRD FR-1.4), including SIC range exclusions (e.g. `6000-6999`) and index/exchange/metric filters (`gt`, `gte`, `lt`, `lte`, `eq`, `in`, `between`).
- `score_universe(snapshot_df: pd.DataFrame, model: ScoringModelSpec, *, filters: Optional[Sequence[UniverseFilter]] = None, missing_policy: Optional[str] = None) -> ScoreResult`:
  - Applies `apply_filters(...)` first.
  - Enforces missing-data policy:
    - `exclude`: drops rows missing any required model factor prior to normalization.
    - `renormalize`: keeps rows with at least one present factor, normalizing each factor column across present rows and rescaling effective weights per row to sum to `1.0`.
  - Computes `composite_score` (`0.0–100.0`), 1-based `rank`, and per-metric normalized matrices.
  - Supports `audit_symbol(snapshot_df, symbol, model, filters)` returning `AuditResponse` where `sum(b.weighted_points)` equals `composite_score` within `0.01` (additive methods; for `geometric_mean`, log-space contribution decomposition reconciles to `composite_score` within `0.01`), alongside `universe_median` and 2-digit SIC `sector_median`.
  - Supports `compare_models(snapshot_df, model_a, model_b, filters)` returning `CompareModelsResponse` with `score_delta` and `rank_delta`.

### `web/routes/screener.py` and `web/routes/portfolio.py`
Registered in `web/app.py`:
- `GET /api/quant/status` — returns latest snapshot date, row count, universe count, and quality report.
- `GET /api/screener/metrics` — returns all 107 metrics grouped by category.
- `GET /api/screener/presets` — returns all 9 preset definitions.
- `POST /api/screener/score` — scores the latest snapshot for a `preset_id` or inline `ScoringModelSpec`, supporting sort column/direction and `limit`/`offset` pagination.
- `POST /api/screener/score/{symbol}/audit` — returns `AuditResponse` for a single ticker under the submitted model/filters.
- `POST /api/screener/compare` — compares `model_a` and `model_b` side by side (`CompareModelsResponse`).
- `GET /api/screener/models`, `POST /api/screener/models`, `PUT /api/screener/models/{model_id}`, `DELETE /api/screener/models/{model_id}` — CRUD for custom models in SQLite `scoring_models`, validating every `metric_id` against `config/metrics.yaml`.
- `POST /api/portfolio/xray` (in `web/routes/portfolio.py`) — scores current open positions from `portfolio_ledger.compute_positions` against a chosen `preset_id` or `model_id`, returning position-weighted composite score, per-holding rank/score, and factor-category tilt vs. the universe median.

### SPA UI (`templates/index.html`, `static/js/app.js`, `static/js/screener.js`, `static/js/portfolio.js`)
- **`#/screener` view (`screener.js`):**
  - Sidebar navigation item (`Screener`) and route handler in `app.js`.
  - Top bar: preset selector, saved custom models dropdown (+ Save / Save As / Delete), missing-data policy toggle (`renormalize` vs. `exclude`), sector-neutral toggle, and Compare Mode toggle.
  - Filter bar: index filter (`All`, `SP500`, `NDX`), market cap floor, and addable metric range filters.
  - Weight builder: interactive sliders and higher/lower direction toggles for active factors, debounced at `150 ms`.
  - Windowed virtual data grid (~150 lines vanilla JS, no external table dependency) with column picker, sorting, forensic badges (`F`/`Z`/`M`), and quick actions (`Watchlist`, `Analyze` to queue a CrewAI run).
  - Clicking any composite score opens a right-hand **Score Audit Drawer** showing raw value, normalized sub-score, weight, effective weight, weighted points, sector median, universe median, and formula.
  - Persistent research-only / non-advisory disclaimer footer.
- **Portfolio Factor X-Ray (`portfolio.js`):**
  - Compact Factor X-Ray panel above/beside holdings showing portfolio weighted score under a selectable model, per-position factor scores, and category exposure vs. universe median.

### CrewAI `{quant_data}` Side Channel (`quant/scoring/prompt_context.py`, `crew/flow_crew.py`, `config/flow_tasks.yaml`)
- `build_quant_prompt_block(symbol: str, *, data_dir: Optional[Path] = None) -> str`:
  - Loads `get_symbol_snapshot(symbol)` + scores `weighted_ranking`, `zscore_composite`, and `magic_formula` across the snapshot.
  - Emits a compact deterministic block containing composite scores, universe ranks/percentiles, Piotroski F / Altman Z / Beneish M, and top valuation/profitability/growth/health metrics vs. universe medians; returns `"Quant snapshot not available."` when no snapshot exists or the symbol is absent.
- Wired into `StockAnalysisFlow._inputs()` as `"quant_data"` and referenced in the `fundamental` and `risk` stage prompts in `config/flow_tasks.yaml` (updating `_KNOWN_INPUTS` in `tests/test_flow_tasks_config.py`).

---

## 5. Delivery sequence

### B1 — Normalization, 9 presets, and scoring engine
1. Implement `quant/scoring/__init__.py`, `schemas.py`, `normalize.py`, `presets.py`, `engine.py`, and `config/scoring_presets.yaml`.
2. Add `tests/test_quant_normalize.py`, `tests/test_quant_presets.py`, and `tests/test_quant_scoring_engine.py` (including a `@pytest.mark.slow` benchmark verifying `< 100 ms` on 5,000 rows).
- **Exit:** All 9 presets work on toy and fixture snapshots, filter-before-scoring is verified, both missing policies behave as specified, and audit breakdowns reconcile within `0.01`.

### B2 — SQLite `scoring_models` and Screener / Quant / Portfolio X-Ray APIs
1. Add `scoring_models` schema and CRUD helpers to `web/db.py`.
2. Implement `web/routes/screener.py`, register it in `web/app.py`, and add `/api/portfolio/xray` to `web/routes/portfolio.py`.
3. Add `tests/test_web_screener.py` and `tests/test_web_portfolio_xray.py`.
- **Exit:** All screener, model CRUD, audit, comparison, status, and portfolio X-Ray endpoints pass `TestClient` tests; invalid metric IDs return `422`.

### B3 — Interactive `#/screener` SPA view and Portfolio Factor X-Ray UI
1. Add `#/screener` nav link and view container to `web/templates/index.html`, route in `web/static/js/app.js`, and styling in `web/static/css/app.css`.
2. Implement `web/static/js/screener.js` (windowed table, debounced sliders, filter bar, audit drawer, compare mode, watchlist/analyze handoff, research-only disclaimer).
3. Add the Factor X-Ray panel to `web/static/js/portfolio.js`.
- **Exit:** Screener, audit drawer, model comparison, custom model saving, and Portfolio X-Ray render cleanly against the live local server.

### B4 — CrewAI `{quant_data}` side channel
1. Implement `quant/scoring/prompt_context.py`.
2. Wire `quant_data` into `crew/flow_crew.py`, `config/flow_tasks.yaml`, and `_KNOWN_INPUTS` in `tests/test_flow_tasks_config.py`.
3. Add `tests/test_quant_prompt_context.py`.
- **Exit:** `test_flow_tasks_config.py` passes, and mocked flows inject deterministic quant context when a snapshot exists and degrade cleanly when absent.

### B5 — Full verification, live smoke check, and docs update
1. Smoke-test `/api/screener/score`, `/api/screener/compare`, and `/api/portfolio/xray` against the live 495-stock S&P 500 + Nasdaq-100 snapshot.
2. Update `AGENTS.md`, `docs/DESIGN.md`, and this spec status.
- **Exit:** Full `pytest tests/`, `black --check`, `isort --check-only`, and `flake8` pass with 0 failures.

---

## 6. Acceptance matrix

| Gate | Required checks |
|---|---|
| Normalization & filters | Mid-rank ties, ±3σ winsorization, sector-neutral fallback, and filter-before-normalization verified in `test_quant_normalize.py` and `test_quant_scoring_engine.py`. |
| 9 presets & missing rules | All 9 presets in `config/scoring_presets.yaml` produce expected hand-verified rankings; `exclude` vs. `renormalize` verified. |
| Auditability | `sum(b.weighted_points)` reconciles to `composite_score` within `0.01` across all methods. |
| Performance | Scoring 5,000 × 107 rows executes in `< 100 ms` server-side (`@pytest.mark.slow` benchmark). |
| Web API & persistence | Custom model CRUD, `422` metric validation, `/api/screener/*`, `/api/quant/status`, and `/api/portfolio/xray` pass `TestClient` tests. |
| CrewAI integration | `test_flow_tasks_config.py` passes; `{quant_data}` degrades cleanly when no snapshot exists. |
| Code quality | `pytest tests/`, `black --check`, `isort --check-only`, and `flake8` pass cleanly. |

---

## 7. Out of scope (deferred to Phases C–F)

- SEC Form 4, 13F Super Investor, Congressional STOCK Act trackers, price chart overlays, convergence signals, and factor/filing alert rules (**Phase C**).
- Month-end PIT backtest partitions, survivorship-aware backtester, and walk-forward / Monte Carlo validation (**Phase D**).
- NL-to-filter AI search, AST formula sandbox, 10-K/10-Q filing diffs, and tax-loss harvesting (**Phase E**).
- Rust/WASM in-browser compute and multi-tenant SaaS promotion (**Phase F**).
