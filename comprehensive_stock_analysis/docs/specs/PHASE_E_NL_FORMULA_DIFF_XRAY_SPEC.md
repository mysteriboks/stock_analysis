# Phase E Spec — NL Search, Formula Sandbox, Filing Diff & X-Ray Completion

**Status:** Complete  
**Prepared:** 2026-12-01  
**Parent plan:** [QUANT_ENHANCEMENT_PLAN.md](../QUANT_ENHANCEMENT_PLAN.md), [QUANT_TECH_STACK.md](../QUANT_TECH_STACK.md)  
**Prerequisite:** Phases A–D complete

> [!IMPORTANT]
> **LLM isolation & safety.** Phase E introduces two lightweight LLM features — **Natural-Language-to-Filter Search** and an **optional Filing-Diff Summary** (off by default). Neither may ever touch the process-global `llm_budget`, `token_meter`, or `JobManager` used by CrewAI analyses. Both use a dedicated sliding-window rate limiter (`NL_SEARCH_MAX_CALLS_PER_HOUR`, default 60) and call LiteLLM directly with strict Pydantic v2 JSON-schema validation. The LLM never fabricates financial numbers or evaluates expressions.

---

## 1. Outcome

Complete the final planned local-app capabilities of the Quant Research Platform across four cohesive workstreams:

1. **Safe Formula Sandbox (`quant/formula.py`, PRD §3.6):** AST-verified mathematical expression evaluator over snapshot & PIT metric columns (`custom:<id>`), usable across the Screener, custom Scoring Models, and the Phase D Backtester. Zero `eval`/`exec`, strict character/node budgets, vectorized NumPy evaluation with safe NaN handling.
2. **Natural-Language-to-Filter Search (`quant/nl_search.py`, PRD §2.4):** Zero-LLM fast path for exact tickers, company names, sectors/industries, and preset names, backed by a single schema-constrained LLM call (`FilterAST`) with one validation-repair retry, YAML-externalized prompts (`config/nl_search.yaml`), query telemetry (`nl_search_log`), and editable filter chips in `#/screener`.
3. **10-K / 10-Q Filing Diff & Red-Flag Classifier (`quant/filing_diff.py`, PRD §3.5):** Compares Item 1A (Risk Factors) and Item 7 (MD&A) between a company's two most recent consecutive filings using sentence-level fuzzy matching (`difflib` ratio ≥ 0.85 = unchanged) and classifies added sentences against `config/red_flags.yaml` (litigation, going concern, liquidity/covenant, customer concentration, material weakness, cybersecurity, restatement). Surfaced beside the Beneish M-Score on the stock Overview page and in deep-run reports, with an opt-in LLM summary toggle.
4. **Portfolio X-Ray Completion (`tools/portfolio_ledger.py`, `web/routes/portfolio.py`, `portfolio.js`, PRD §3.3):** Persists X-Ray snapshots in `xray_snapshots` to display **factor exposure drift** over time, and adds a pure **Tax-Loss Harvesting (TLH) candidate scanner** over FIFO open lots with ±30-day IRS wash-sale window warnings derived from `transactions`.

---

## 2. Current contracts and constraints

| Area | Current implementation | Phase E constraint |
|---|---|---|
| Metric registry & scoring | `config/metrics.yaml` + `quant/scoring/engine.py` (`score_universe`) + `web/routes/screener.py` (`resolve_model_spec`). | `custom:<id>` formulas must materialize cleanly as numeric columns on snapshot/PIT DataFrames before `score_universe()` runs, without breaking `config/metrics.yaml` validation for built-in metrics. |
| LLM configuration | `config/settings.py` + `agents/base_agent.py` LiteLLM provider resolution; `llm_budget`/`token_meter` are process-global. | NL search & filing-diff summary must call `litellm.completion` directly through a small shared helper (`quant/llm_isolated.py`) using `NL_SEARCH_MODEL` (fallback `LLM_MODEL`) and an isolated hourly sliding-window limiter. |
| Prompt externalization | All prompts live in `config/*.yaml` (`agents.yaml`, `flow_tasks.yaml`). | No hardcoded prompt strings in Python — NL search system/repair prompts live in `config/nl_search.yaml`; filing-diff red-flag lexicon & optional summary prompt live in `config/red_flags.yaml`. |
| SEC filing sections | `tools/free_data_collection.py::_sec_extract_section` + `quant/sec_client.py` token-bucket EDGAR client. | Fetch filing submissions via `SecClient` (respecting `SEC_RATE_LIMIT_RPS` and `User-Agent`); reuse `_sec_extract_section` as keyless fallback (and `sec-api` when keyed). |
| Portfolio ledger | `tools/portfolio_ledger.py::compute_positions()` already returns FIFO `"lots": [{"qty", "cost_basis", "date"}]` per symbol with zero I/O. | Keep `portfolio_ledger.py` 100% pure (no DB/HTTP I/O). Add `find_tlh_candidates()` there; persist `xray_snapshots` in `web/db.py` and wire in `web/routes/portfolio.py`. |
| Offline testing | Tests patch `tools._http.SESSION.get`, mock LLM calls, and use temp `data/` / `quant/` dirs. | Zero live network or LLM calls in `tests/`. |

---

## 3. Architecture & Data Flow

```mermaid
flowchart LR
    subgraph Sandbox["Formula Sandbox"]
        F_EXPR["User Expression<br/>(<= 500 chars, <= 200 AST nodes)"] --> F_AST["quant/formula.py<br/>AST Validator + NumPy Evaluator"]
        F_DB[(SQLite custom_formulas)] --> F_AST
        F_AST --> SNAP["Snapshot / PIT DataFrame<br/>+ custom:<id> columns"]
    end

    subgraph NL["NL-to-Filter Search"]
        Q["Natural Language Query"] --> FP{"Fast Path<br/>Ticker / Name / Sector / Preset?"}
        FP -- "Hit (0 LLM calls)" --> AST["Pydantic FilterAST"]
        FP -- "Miss" --> LIM["Isolated Hourly Limiter<br/>(NL_SEARCH_MAX_CALLS_PER_HOUR)"]
        LIM --> LLM["LiteLLM JSON-Schema Call<br/>+ 1 Repair Retry"]
        LLM --> AST
        AST --> LOG[(SQLite nl_search_log)]
        AST --> SCR["#/screener Chips + Score"]
    end

    subgraph Diff["Filing Diff & Red Flags"]
        EDGAR["SecClient Submissions<br/>(2 latest 10-K / 10-Q)"] --> EXT["Extract Item 1A & Item 7"]
        EXT --> FUZZ["Sentence Segment +<br/>difflib >= 0.85 Matcher"]
        FUZZ --> LEX["config/red_flags.yaml<br/>7-Category Classifier"]
        LEX --> UI_STOCK["Stock Overview + Deep Report"]
    end

    subgraph XRay["Portfolio X-Ray Completion"]
        TX[(SQLite transactions)] --> LEDGER["portfolio_ledger.py<br/>find_tlh_candidates() + Wash-Sale"]
        X_DB[(SQLite xray_snapshots)] --> DRIFT["Factor Drift Delta<br/>vs Prior Snapshot"]
        LEDGER --> UI_PORT["#/portfolio X-Ray & TLH"]
        DRIFT --> UI_PORT
    end
```

---

## 4. Storage, Schema & Configuration

### 4.1 New SQLite Tables (`web/db.py`)

Added idempotently to `_SCHEMA`:

```sql
CREATE TABLE IF NOT EXISTS custom_formulas (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    expression  TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    direction   TEXT NOT NULL DEFAULT 'higher',
    unit        TEXT NOT NULL DEFAULT 'number',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS nl_search_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    query       TEXT NOT NULL,
    path        TEXT NOT NULL,          -- 'fast_path' | 'llm' | 'error'
    status      TEXT NOT NULL,          -- 'ok' | 'zero_results' | 'validation_failed' | 'rate_limited'
    ast_json    TEXT,
    error       TEXT,
    result_count INTEGER,
    latency_ms  INTEGER,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_nl_log_created ON nl_search_log(created_at);

CREATE TABLE IF NOT EXISTS xray_snapshots (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    model_id            TEXT NOT NULL,
    model_name          TEXT NOT NULL,
    portfolio_score     REAL,
    category_scores_json TEXT NOT NULL, -- JSON dict {category: weighted_score}
    holdings_count      INTEGER NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_xray_model_created ON xray_snapshots(model_id, created_at);
```

### 4.2 New Settings (`config/settings.py`)

| Setting | Env Var | Default | Purpose |
|---|---|---|---|
| `nl_search_max_calls_per_hour` | `NL_SEARCH_MAX_CALLS_PER_HOUR` | `60` | Isolated hourly cap shared by NL search & opt-in filing-diff summaries |
| `nl_search_model` | `NL_SEARCH_MODEL` | `openrouter/google/gemini-2.0-flash-001` | Fast/cheap model when `OPENROUTER_API_KEY` is set; falls back to active `LLM_PROVIDER`/`LLM_MODEL` when unset |
| `tlh_min_loss_usd` | `TLH_MIN_LOSS_USD` | `250.0` | Default minimum unrealized dollar loss to flag a TLH lot |
| `tlh_min_loss_pct` | `TLH_MIN_LOSS_PCT` | `5.0` | Default minimum unrealized percentage loss to flag a TLH lot |

---

## 5. Deliverables by Milestone

### Milestone E1 — Safe Formula Sandbox (`quant/formula.py`)

**Scope:**
- `src/stock_analysis/quant/formula.py`:
  - `validate_formula(expression: str, allowed_metrics: Set[str]) -> FormulaValidationResult`:
    - Enforces `len(expression) <= 500` and AST node count `<= 200`.
    - Parses with `ast.parse(expression, mode="eval")`.
    - Whitelisted AST node types **only**: `Expression`, `BinOp`, `UnaryOp`, `Call`, `Name`, `Constant` (int/float only — rejects str/bool/None/complex).
    - Whitelisted operators: `Add`, `Sub`, `Mult`, `Div`, `Pow` (exponent clamped or guarded against overflow), unary `UAdd`, `USub`.
    - Whitelisted functions: `abs`, `min`, `max`, `log` (natural log; `<= 0` → NaN), `sqrt` (`< 0` → NaN), `clip(x, lo, hi)`.
    - Explicitly rejects `Attribute`, `Subscript`, `Lambda`, `ListComp`, `DictComp`, `Import`, `Await`, `NamedExpr`, keyword arguments, unknown identifiers, and unknown function names with a clear `FormulaValidationError`.
    - Returns referenced metric IDs.
  - `evaluate_formula(expression: str, df: pd.DataFrame, *, allowed_metrics: Optional[Set[str]] = None) -> pd.Series`:
    - Re-validates AST, then evaluates recursively using vectorized NumPy arrays (`np.errstate(divide="ignore", invalid="ignore", over="ignore")`).
    - Divide-by-zero, `log(<=0)`, `sqrt(<0)`, and `±inf` convert cleanly to `np.nan`.
  - `materialize_custom_formulas(df: pd.DataFrame, formulas: Sequence[Dict[str, Any]]) -> pd.DataFrame`:
    - Adds `custom:<id>` columns to a copy of `df` for every requested/saved formula so both `score_universe()` (Screener & Backtester) and `audit_symbol()` treat custom formulas as first-class scorable metrics.
- `web/db.py`: CRUD helpers `list_custom_formulas`, `get_custom_formula`, `upsert_custom_formula`, `delete_custom_formula`.
- `web/routes/formulas.py` (mounted in `web/app.py`):
  - `GET /api/formulas` — list saved formulas.
  - `POST /api/formulas/validate` — dry-run validation + preview stats (non-null count, min/median/max on latest snapshot).
  - `POST /api/formulas` — validate & save formula (returns `custom:<id>`).
  - `PUT /api/formulas/{formula_id}` — update formula.
  - `DELETE /api/formulas/{formula_id}` — delete formula.
- Integration into `web/routes/screener.py` and `quant/backtest/engine.py`:
  - `GET /api/screener/metrics` appends saved `custom:<id>` formulas under category `"custom"`.
  - `POST /api/screener/score`, `POST /api/screener/score/{symbol}/audit`, `POST /api/screener/models`, and `run_backtest()` recognize `custom:<id>` metric IDs and materialize them before scoring.

### Milestone E2 — Natural-Language-to-Filter Search (`quant/nl_search.py`, `quant/llm_isolated.py`)

**Scope:**
- `src/stock_analysis/quant/llm_isolated.py`:
  - Thread-safe sliding-window rate limiter (`HourlyCallLimiter`, 3600 s window, default `settings.nl_search_max_calls_per_hour`).
  - `isolated_json_completion(system_prompt, user_prompt, *, response_model=None) -> str`: resolves `NL_SEARCH_MODEL` (if `OPENROUTER_API_KEY` is set) or falls back to `<LLM_PROVIDER>/<LLM_MODEL>`, invokes `litellm.completion` directly with `temperature=0.0`, never touches `llm_budget`/`token_meter`.
- `config/nl_search.yaml`:
  - Externalized system prompt (dynamically formatted with allowed metric IDs, sector names, preset IDs, and tracker fields) and validation-repair prompt.
- `src/stock_analysis/quant/nl_search.py`:
  - Pydantic v2 `FilterAST`:
    - `intent`: `"filter" | "ticker_lookup" | "preset"`
    - `tickers`: `List[str]` (exact symbol jump)
    - `preset_id`: `Optional[str]`
    - `sectors`: `List[str]`
    - `conditions`: `List[NLFilterCondition]` where `metric_id` is validated against known snapshot/custom/tracker metrics, `op ∈ {">", ">=", "<", "<=", "between", "in"}`, `value` / `values` are numeric/string literals.
    - `tracker_conditions`: optional structured flags (`net_insider_buy_90d_min`, `congress_buy_60d`, `super_investor_holders_min`, `convergence_score_min`).
    - `sort_by`: `Optional[str]`, `sort_dir`: `"desc" | "asc"`, `limit`: `int` (default 50).
    - `explanation`: concise human-readable summary of applied filters.
  - **Fast path (`try_fast_path(query, snapshot_df, presets)`):**
    - Zero LLM calls when the query matches: (a) an exact ticker in the universe (`"AAPL"`), (b) an exact/prefix company name (`"Microsoft"`), (c) a known sector name (`"Technology"`), or (d) a preset name/slug (`"Magic Formula"`, `"garp"`).
  - **LLM path (`parse_nl_query(query, ...)`):**
    - Checks `HourlyCallLimiter` (returns HTTP 429 on exhaustion).
    - Calls `isolated_json_completion`, parses & validates `FilterAST`.
    - On Pydantic `ValidationError` or JSON parse error, executes **at most 1 repair retry** feeding the exact validation error back; on second failure, logs to `nl_search_log` (`status="validation_failed"`) and raises `NLSearchValidationError` → HTTP **422**.
    - Guards against hallucinated numeric thresholds not grounded in the query or explicit qualitative mappings documented in `config/nl_search.yaml`.
  - `execute_nl_search(ast, snapshot_df, ...)`: applies filters & tracker joins, logs zero-result queries to `nl_search_log`, and returns `{ast, chips, path, count, items}`.
- `web/routes/nl_search.py`:
  - `POST /api/screener/nl-search` — `{query: str, execute: bool = True}` → returns `{path, ast, chips, count, items}` (422 on unparseable/invalid AST, 429 on hourly limit).
  - `GET /api/screener/nl-search/logs` — recent zero-result/failed queries for local prompt tuning.

### Milestone E3 — Filing Diff & Red-Flag Classifier (`quant/filing_diff.py`)

**Scope:**
- `config/red_flags.yaml`:
  - 7 structured categories with curated keyword/phrase patterns and severity weights:
    1. `litigation` (class action, subpoena, SEC investigation, DOJ, settlement, patent infringement)
    2. `going_concern` (substantial doubt, going concern, ability to continue)
    3. `liquidity_covenant` (debt covenant, default, forbearance, liquidity shortfall, credit facility breach)
    4. `customer_concentration` (single customer, largest customer, accounts for more than)
    5. `material_weakness` (material weakness, internal control over financial reporting, ineffective controls)
    6. `cybersecurity` (ransomware, data breach, unauthorized access, cybersecurity incident)
    7. `restatement` (restatement, restate, revision of previously issued financial statements)
  - Optional LLM summary prompt template (used only when `summarize=true`).
- `src/stock_analysis/quant/filing_diff.py`:
  - `fetch_consecutive_filings(symbol: str, *, form_type: str = "10-K", sec_client=None)` — resolves CIK via `security_master` or EDGAR submissions JSON, fetches the 2 most recent filings of `form_type` (`10-K` or `10-Q`), extracts Item 1A (Risk Factors) and Item 7 (MD&A; Item 2 for 10-Q) via `sec-api` when keyed or `_sec_extract_section` keyless fallback.
  - `diff_sections(old_text: str, new_text: str, *, similarity_threshold: float = 0.85) -> SectionDiff`:
    - Normalizes whitespace/boilerplate, splits into sentences (ignoring sentences < 30 chars).
    - Uses `difflib.SequenceMatcher` (exact hash match fast path + fuzzy ratio ≥ 0.85 = unchanged) to produce `added_sentences`, `removed_sentences`, `unchanged_count`, and `change_ratio`.
  - `classify_red_flags(added_sentences: Sequence[str], lexicon: Dict) -> List[RedFlagHit]`:
    - Tags each matching added sentence with category, matched phrases, and severity (`high` / `medium`).
    - Computes summary counts per category and overall `risk_delta_level` (`low` / `elevated` / `high`).
  - `compute_filing_diff(symbol: str, *, form_type: str = "10-K", summarize: bool = False) -> Dict[str, Any]`:
    - Disk-cached per `(symbol, form_type, latest_accession)` in `data/quant/filing_diffs/<SYM>_<form>.json` so repeat views are instant and zero-network.
    - When `summarize=True`, calls `isolated_json_completion` over the added red-flag sentences (capped at 6,000 chars) using the isolated hourly limiter.
- `web/routes/filing_diff.py` (or route on `disclosures.py` / `results.py`):
  - `GET /api/filing-diff/{symbol}?form_type=10-K&summarize=false` — returns structured diff, red-flag hits, filing dates/EDGAR URLs, and optional summary.
- Deep-run report integration:
  - `crew/flow_crew.py` / `tools/report_tools.py`: on deep runs (best-effort, never blocks the flow), attaches cached/fetched `filing_diff` summary alongside Beneish M-Score in `chart_data` and HTML report.

### Milestone E4 — Portfolio X-Ray Drift & Tax-Loss Harvesting (`portfolio_ledger.py`, `routes/portfolio.py`, `portfolio.js`)

**Scope:**
- `src/stock_analysis/tools/portfolio_ledger.py` (pure functions, zero I/O):
  - `find_tlh_candidates(transactions: List[Dict[str, Any]], prices: Dict[str, float], *, min_loss_usd: float = 250.0, min_loss_pct: float = 5.0, as_of_date: Optional[str] = None) -> Dict[str, Any]`:
    - Reuses `compute_positions(transactions)` to inspect every open FIFO lot.
    - Flags lots where `unrealized_pnl <= -min_loss_usd` AND `unrealized_pnl_pct <= -min_loss_pct`.
    - Classifies holding period: `short_term` (≤ 365 days) vs `long_term` (> 365 days).
    - **Wash-sale check:** scans `transactions` for any `buy` of the same symbol within `[as_of - 30d, as_of + 30d]` (excluding the lot's own purchase date if older than 30 days) and sets `wash_sale_risk: bool` + `wash_sale_reason`.
    - Returns `{candidates: [...], total_harvestable_loss: float, wash_sale_flagged_count: int}`.
- `web/db.py`:
  - `save_xray_snapshot(model_id, model_name, portfolio_score, category_scores, holdings_count)`
  - `list_xray_snapshots(model_id, limit=20)`
- `web/routes/portfolio.py`:
  - Enhance `POST /api/portfolio/xray` to:
    1. Load the previous `xray_snapshots` row for the same `model_id` (if any) and compute `drift` (`portfolio_score_delta`, per-category `delta`, `prior_snapshot_at`).
    2. Persist a new `xray_snapshots` row (deduplicated if identical within the same day or explicit `save_snapshot=true`).
  - Add `GET /api/portfolio/xray/history?model_id=...` — returns historical `xray_snapshots` for drift sparkline/table.
  - Add `GET /api/portfolio/tlh?min_loss_usd=250&min_loss_pct=5` — live-prices open lots via `ROUTER` and returns `find_tlh_candidates(...)` output.

### Milestone E5 — SPA UI, CLI, Full Tests & Docs

**Scope:**
- **Screener UI (`static/js/screener.js`, `templates/index.html`, `app.css`):**
  - NL Search bar at top of `#/screener` ("Ask in plain English, e.g. *tech stocks with ROIC > 20% and insider buying*"), displaying parsed conditions as removable/editable chips, fast-path vs LLM badge, and one-click actions: **Apply to Screener**, **Save as Model**, **Add Top Results to Watchlist**.
  - **Formula Sandbox modal/drawer** in `#/screener`: expression input with allowed-functions cheat sheet, live `Validate & Preview` button (shows min/median/max & non-null count), save as `custom:<id>`, and delete saved formulas.
- **Stock Overview UI (`static/js/dashboard.js`, `templates/index.html`):**
  - **Filing Diff & Red Flags** panel next to the Piotroski/Altman/Beneish forensic scores: form selector (`10-K` / `10-Q`), category badge summary, expandable added/removed sentences for Item 1A & Item 7, EDGAR links, and an opt-in **"Summarize Changes (AI)"** button (off by default).
- **Portfolio UI (`static/js/portfolio.js`, `templates/index.html`):**
  - **Factor Drift** delta badges on the X-Ray panel (vs. prior saved snapshot) + drift history table.
  - **Tax-Loss Harvesting** panel listing open lots eligible for harvesting, holding term (`ST`/`LT`), unrealized loss ($ and %), and wash-sale warning badges.
- **CLI (`quant/__main__.py`):**
  - `python -m stock_analysis.quant filing-diff <SYMBOL> [--form 10-K|10-Q]`
  - `python -m stock_analysis.quant eval-formula "<EXPR>"`
- **Docs:** update [AGENTS.md](file:///Users/home/code/stock_analysis/AGENTS.md), [DESIGN.md](file:///Users/home/code/stock_analysis/comprehensive_stock_analysis/docs/DESIGN.md) (§10), and mark this spec `Complete`.

---

## 6. Security & Isolation Guardrails

1. **Formula Sandbox:** Never calls `eval()`, `exec()`, `compile()` on arbitrary code, or `getattr()`. Rejects any AST node outside the strict arithmetic/function allowlist, any expression > 500 chars or > 200 AST nodes, and any identifier not in the metric registry.
2. **LLM Budget Isolation:** `quant/llm_isolated.py` never imports `llm_budget`, `token_meter`, or `JobManager`. Running NL search or a filing-diff summary while a CrewAI analysis is active has zero effect on the analysis's budget or telemetry.
3. **No Hallucinated Numbers:** `FilterAST` only emits filter criteria; all numeric metrics, rankings, and counts come deterministically from the Parquet snapshot / SQLite disclosures tables.
4. **SEC Fair Access:** All filing fetches go through `SecClient` (`tools._http.SESSION`) with the configured `User-Agent` and `SEC_RATE_LIMIT_RPS` ceiling.
5. **Research-Only Disclaimers:** TLH panel includes a clear *"Informational estimate only — not tax advice; consult a tax professional before executing wash-sale-sensitive trades"* note; screener retains its research-only disclaimer.

---

## 7. Test Plan (All Offline)

| Test File | Coverage |
|---|---|
| `tests/test_quant_formula.py` | Valid arithmetic + functions (`abs`, `min`, `max`, `log`, `sqrt`, `clip`); divide-by-zero / negative-log → NaN; rejects attribute access (`x.__class__`), `__import__`, lambdas, comprehensions, subscripts, >500 chars, >200 AST nodes, unknown metric IDs; end-to-end `custom:<id>` scoring + backtest integration. |
| `tests/test_quant_nl_search.py` | Fast path (exact ticker, company name, sector, preset) makes **zero** LLM calls; mocked LLM returns valid `FilterAST`; invalid first response triggers single repair retry and succeeds; double invalid fails with 422 and logs to `nl_search_log`; hourly limiter enforces cap (429) without touching `llm_budget`. |
| `tests/test_quant_filing_diff.py` | Consecutive 10-K fixture diffing with fuzzy match ≥ 0.85 unchanged; red-flag classification across all 7 categories in `config/red_flags.yaml`; disk cache reuse; optional mocked LLM summary respects isolated limiter. |
| `tests/test_portfolio_ledger.py` | Additions for `find_tlh_candidates()`: FIFO lot filtering by `$` and `%` thresholds, short-term vs long-term classification, ±30-day wash-sale detection (positive and negative cases). |
| `tests/test_web_phase_e.py` | FastAPI `TestClient` tests for `/api/formulas` CRUD + validate, `/api/screener/nl-search` (fast path + mocked LLM + 422 + logs), `/api/filing-diff/{symbol}`, `/api/portfolio/xray` drift persistence + `/api/portfolio/xray/history`, and `/api/portfolio/tlh`. |

---

## 8. Exit Criteria

1. Custom formulas validate safely, persist in `custom_formulas`, and work end-to-end in Screener scoring, Audit Drawer, and Backtester.
2. NL search resolves tickers/sectors/presets on the zero-LLM fast path, maps complex natural-language queries to validated `FilterAST` chips (or returns a clear 422), and never touches `llm_budget`/`token_meter`.
3. Filing diff extracts Item 1A & Item 7 from consecutive filings, flags all 7 red-flag categories accurately, and renders on the stock Overview page next to forensic scores.
4. Portfolio X-Ray displays factor drift vs. prior snapshots and lists TLH candidates with accurate ±30-day wash-sale warnings.
5. `black --check`, `isort --check`, `flake8`, and full `pytest tests/` pass with 0 failures.
