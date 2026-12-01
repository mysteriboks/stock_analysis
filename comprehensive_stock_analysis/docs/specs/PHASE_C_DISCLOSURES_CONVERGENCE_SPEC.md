# Phase C Spec — Regulatory Trackers, Overlays, Convergence & Factor Alerts

**Status:** Draft (Ready for Approval)  
**Prepared:** 2026-12-01  
**Parent plan:** [QUANT_ENHANCEMENT_PLAN.md](../QUANT_ENHANCEMENT_PLAN.md), [QUANT_TECH_STACK.md](../QUANT_TECH_STACK.md)  
**Prerequisite:** Phase A & Phase B complete (`data/quant/` live 495-stock snapshot + `quant/scoring/` + `#/screener` live)

---

## 1. Outcome

Extend Equity Lens with regulatory disclosure tracking, cross-signal convergence detection, chart overlays, and quantitative/disclosure alert rules:

1. **Form 4 Insider Trading Tracker** (`quant/disclosures/form4.py`) — EDGAR Atom feed poller + per-ticker submissions backfill, parsing `ownershipDocument` XML and separating open-market buys/sells (**P**/**S**) from equity-compensation mechanics (**M**/**F**/**G**/**A**), plus 90-day net insider buy aggregation (`net_insider_buy_90d`) fed into daily snapshots.
2. **Form 13F-HR Super Investor Tracker & OpenFIGI CUSIP Mapping** (`quant/disclosures/form13f.py`, `quant/disclosures/openfigi.py`, `config/super_investors.yaml`) — quarterly institutional infotable ingestion for curated value/activist managers with QoQ position deltas (`new`, `add`, `trim`, `unchanged`, `exit`) and permanent SQLite CUSIP→ticker caching.
3. **Provider-Gated Congress STOCK Act Tracker** (`quant/disclosures/congress.py`, `tools/providers/`) — FMP/Finnhub-backed disclosure sync following `MarketDataProvider`'s `{}` vs. `{"error": ...}` contract. **Never scrapes** Senate eFD or House Clerk PDFs; when unconfigured, returns an empty gap state and renders a clean provider-required badge in the UI.
4. **60-Day Convergence Signal Engine** (`quant/disclosures/convergence.py`) — daily cross-family detector scoring equities `0–4` across Insider Cluster, Super-Investor New/Add, Congress Purchase, and Top-Decile Quantitative Model rank, persisted with evidence IDs in `convergence_signals`.
5. **Disclosures UI & Price Chart Overlays** (`web/routes/disclosures.py`, `#/disclosures`, `static/js/priceChart.js`) — dedicated `#/disclosures` SPA view (Insiders / Super Investors / Convergence / Congress tabs) plus insider & congress buy/sell scatter markers on the stock Overview price chart.
6. **Factor & Disclosure Alert Rules** (`web/rules.py`, `web/routes/automation.py`, `static/js/automation.js`) — `score_cross_above`, `score_cross_below`, `insider_buy_above`, `super_investor_new_position`, and `convergence_at_least` evaluated deterministically after snapshot/ingestion runs and dispatched through existing `alerts.py` email/webhook/log channels.

---

## 2. Current contracts and constraints

| Area | Current implementation | Phase C constraint |
|---|---|---|
| SEC EDGAR client | `quant/sec_client.py` enforces `SecClient` token-bucket (`SEC_RATE_LIMIT_RPS <= 10.0`), `User-Agent`, and `tools._http.SESSION`. | Reuse `SecClient` (or extend with `get_text` / `get_bytes` helpers) for all EDGAR Atom feeds, submissions JSON, Form 4 XML, and 13F infotable XML — zero direct `requests` calls. |
| Provider routing | `tools/providers/base.py` & `router.py` distinguish `{}` (capability gap) from `{"error": ...}` (failure). | Add `get_congress_trades` capability to `MarketDataProvider` / `ProviderBase`; implement on `FMPProvider` / Finnhub when keyed; return `{}` when keyless so Congress degrades cleanly. |
| SQLite persistence | `web/db.py` manages `data/app.db` (WAL mode, `busy_timeout=5000`) via idempotent `_SCHEMA`. | Add `insider_trades`, `cusip_ticker_cache`, `super_investor_holdings`, `congress_trades`, and `convergence_signals` to `_SCHEMA`, plus guarded `ALTER TABLE rules ADD COLUMN params TEXT DEFAULT '{}'` in `init_db()`. |
| Rules & alerts | `web/rules.py` evaluates `PRICE_RULE_TYPES`, `CALENDAR_RULE_TYPES`, and `POST_RUN_RULE_TYPES` with per-rule cooldowns and `alerts.py` dispatch. | Add `SCORE_RULE_TYPES` and `DISCLOSURE_RULE_TYPES` evaluated right after nightly snapshots and Form 4 / 13F / convergence jobs. Zero LLM calls. |
| Scheduler | `web/scheduler.py` loads user `schedules` + internal `_internal_quote_poll` and `_internal_quant_snapshot` jobs outside `JobManager`. | Add internal Form 4 interval job (`FORM4_POLL_MINUTES`), daily 13F check, daily Congress sync, and daily Convergence job — none touch `JobManager`, `llm_budget`, or `token_meter`. |
| Charts & SPA | `web/templates/index.html`, `static/js/app.js`, vanilla ES modules, Chart.js (`priceChart.js`) — no build step. | Add `#/disclosures` nav/view (`disclosures.js`), add optional scatter-marker overlay datasets to `renderPriceChart()` in `priceChart.js`, and extend `automation.js` rule inputs for `params`. |
| Settings | `config/settings.py` exposes `SEC_EDGAR_EMAIL`, `SEC_RATE_LIMIT_RPS`, `QUANT_*`, `FMP_API_KEY`, etc. | Add `FORM4_POLL_MINUTES` (default `10`), `OPENFIGI_API_KEY` (default `""`), and `QUANT_CONVERGENCE_MODEL` (default `"zscore_composite"`). |

---

## 3. Configuration and storage contracts

### 3.1 Settings (`config/settings.py`)

| Env variable | Field | Default | Notes |
|---|---|---|---|
| `FORM4_POLL_MINUTES` | `form4_poll_minutes` | `10` | Interval (minutes) for EDGAR Form 4 Atom feed polling when `QUANT_ENABLED=true` |
| `OPENFIGI_API_KEY` | `openfigi_api_key` | `""` | Optional API key raising OpenFIGI batch/rate limits for 13F CUSIP→ticker resolution |
| `QUANT_CONVERGENCE_MODEL` | `quant_convergence_model` | `zscore_composite` | Default scoring preset used for top-decile factor convergence checks |

### 3.2 SQLite Tables (`web/db.py`)

Added idempotently to `_SCHEMA`:

#### `insider_trades`
| Column | Type | Constraints / Semantics |
|---|---|---|
| `id` | `TEXT` | Primary key (UUID hex) |
| `accession_no` | `TEXT` | Non-null SEC accession number; **unique** on `(accession_no, line_no)` |
| `line_no` | `INTEGER` | Non-null transaction sequence within the Form 4 XML |
| `symbol` | `TEXT` | Uppercase issuer trading symbol |
| `issuer_cik` | `TEXT` | 10-digit zero-padded issuer CIK |
| `insider_name` | `TEXT` | Reporting owner name |
| `role_bucket` | `TEXT` | Normalized role: `"CEO"`, `"CFO"`, `"Officer"`, `"Director"`, `"10% Owner"`, `"Other"` |
| `officer_title` | `TEXT` | Raw `officerTitle` string |
| `is_director` | `INTEGER` | `0` / `1` |
| `is_ten_pct_owner` | `INTEGER` | `0` / `1` |
| `tx_code` | `TEXT` | SEC Form 4 code (`P`, `S`, `M`, `F`, `G`, `A`, `D`, etc.) |
| `is_open_market` | `INTEGER` | `1` iff `tx_code IN ('P', 'S')`, else `0` |
| `acq_disp` | `TEXT` | `"A"` (acquired) or `"D"` (disposed) |
| `shares` | `REAL` | Share count |
| `price` | `REAL` | Nullable execution price per share |
| `usd_value` | `REAL` | Computed `shares * price` (nullable when price missing) |
| `tx_date` | `TEXT` | `YYYY-MM-DD` transaction date |
| `filed_date` | `TEXT` | `YYYY-MM-DD` SEC filing/acceptance date |
| `edgar_url` | `TEXT` | Direct SEC EDGAR filing index/XML link |
| `created_at` | `TEXT` | ISO-8601 UTC timestamp |

#### `cusip_ticker_cache`
| Column | Type | Constraints / Semantics |
|---|---|---|
| `cusip` | `TEXT` | Primary key (9-character uppercase CUSIP) |
| `ticker` | `TEXT` | Nullable resolved ticker symbol (null stored for verified unmapped CUSIPs to avoid re-querying) |
| `issuer_name` | `TEXT` | Issuer name |
| `source` | `TEXT` | `"security_master"`, `"openfigi"`, or `"manual"` |
| `resolved_at` | `TEXT` | ISO-8601 UTC timestamp |

#### `super_investor_holdings`
| Column | Type | Constraints / Semantics |
|---|---|---|
| `id` | `TEXT` | Primary key (UUID hex) |
| `manager_cik` | `TEXT` | Non-null 10-digit zero-padded manager CIK |
| `manager_name` | `TEXT` | Manager display name from `config/super_investors.yaml` |
| `report_date` | `TEXT` | `YYYY-MM-DD` quarter-end `periodOfReport` |
| `filed_date` | `TEXT` | `YYYY-MM-DD` 13F-HR filing date |
| `cusip` | `TEXT` | 9-char CUSIP; **unique** on `(manager_cik, report_date, cusip)` |
| `symbol` | `TEXT` | Nullable mapped ticker via `cusip_ticker_cache` |
| `issuer_name` | `TEXT` | Issuer name from `nameOfIssuer` |
| `shares` | `REAL` | Share / principal count |
| `value_usd` | `REAL` | Reported USD market value (normalized to dollars from SEC `$1,000s` convention where applicable; validated per schema version) |
| `weight_pct` | `REAL` | Percentage of manager's reported 13F portfolio (`0–100`) |
| `action` | `TEXT` | `"new"`, `"add"`, `"trim"`, `"unchanged"`, or `"exit"` |
| `qoq_share_change_pct` | `REAL` | Nullable QoQ share change percentage |
| `edgar_url` | `TEXT` | Direct SEC EDGAR 13F filing link |

#### `congress_trades`
| Column | Type | Constraints / Semantics |
|---|---|---|
| `id` | `TEXT` | Primary key (UUID hex) |
| `source` | `TEXT` | `"fmp"` or `"finnhub"`; **unique** on `(source, disclosure_id)` |
| `disclosure_id` | `TEXT` | Provider-stable unique disclosure identifier |
| `symbol` | `TEXT` | Uppercase ticker |
| `member` | `TEXT` | Politician / member full name |
| `chamber` | `TEXT` | `"House"` or `"Senate"` |
| `party` | `TEXT` | Optional party code |
| `owner` | `TEXT` | `"Self"`, `"Spouse"`, `"Dependent"`, or `"Joint"` |
| `tx_type` | `TEXT` | `"purchase"`, `"sale"`, or `"exchange"` |
| `amount_range` | `TEXT` | Official disclosure bracket string (e.g. `"$15,001 - $50,000"`) |
| `amount_low` | `REAL` | Parsed lower bound USD |
| `amount_high` | `REAL` | Parsed upper bound USD |
| `tx_date` | `TEXT` | `YYYY-MM-DD` transaction date |
| `disclosure_date` | `TEXT` | `YYYY-MM-DD` disclosure date |
| `lag_days` | `INTEGER` | `(disclosure_date - tx_date).days` |

#### `convergence_signals`
| Column | Type | Constraints / Semantics |
|---|---|---|
| `id` | `TEXT` | Primary key (UUID hex) |
| `as_of_date` | `TEXT` | `YYYY-MM-DD` evaluation date; **unique** on `(as_of_date, symbol)` |
| `symbol` | `TEXT` | Uppercase ticker |
| `score` | `INTEGER` | Integer `0–4` count of active convergence signal families in the 60-day window |
| `insider_flag` | `INTEGER` | `0` / `1` |
| `super_investor_flag` | `INTEGER` | `0` / `1` |
| `congress_flag` | `INTEGER` | `0` / `1` |
| `quant_flag` | `INTEGER` | `0` / `1` |
| `families_json` | `TEXT` | JSON summary of triggered families and key metrics |
| `evidence_json` | `TEXT` | JSON map of evidence IDs (`insider_trade_ids`, `holding_ids`, `congress_trade_ids`, `quant_rank`) |

#### Guarded Migration on `rules` (`web/db.py`)
`init_db()` inspects `PRAGMA table_info(rules)` and executes `ALTER TABLE rules ADD COLUMN params TEXT NOT NULL DEFAULT '{}'` idempotently if absent.

---

## 4. Module specifications

### `quant/disclosures/form4.py`
- **`parse_form4_xml(xml_text: str, *, accession_no: str, filed_date: str, edgar_url: str) -> List[Dict[str, Any]]`**:
  - Uses stdlib `xml.etree.ElementTree` (zero extra heavy dependency; handles namespaces cleanly) to parse `ownershipDocument` non-derivative transactions (`nonDerivativeTransaction`, plus optional `nonDerivativeHolding` context).
  - Extracts issuer CIK (`normalize_cik`), issuer `tradingSymbol`, reporting owner name + relationship flags (`isDirector`, `isOfficer`, `isTenPercentOwner`, `officerTitle`), normalized `role_bucket` (`CEO` / `CFO` / `Officer` / `Director` / `10% Owner` / `Other`), `transactionCode`, `transactionDate`, `transactionShares`, `transactionPricePerShare`, and `transactionAcquiredDisposedCode`.
  - Sets `is_open_market = True` **only** for transaction codes `P` (Open-market purchase) and `S` (Open-market sale). Grants (`A`), option exercises (`M`), tax withholdings (`F`), gifts (`G`), and dispositions to issuer (`D`) are persisted with `is_open_market = False` for audit transparency and excluded from buy/sell signals.
- **Ingestion paths**:
  - `poll_recent_form4(limit: int = 100)`: queries EDGAR's Atom feed (`https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent&type=4&count=...&output=atom`) via `SecClient`, filters to tracked universe tickers/CIKs when present (or all parsed tickers with valid symbol), fetches XML documents not yet in `insider_trades`, and inserts idempotently (`INSERT OR IGNORE` on `(accession_no, line_no)`).
  - `backfill_form4_for_symbol(symbol: str, *, cik: str, days: int = 365)`: fetches EDGAR `submissions/CIK{cik10}.json` recent Form 4/5 filings via `SecClient` (or `sec-api.io` insider endpoint when `SEC_API_KEY` is configured), downloads unseen XMLs, and stores rows.
- **Snapshot signal helper**:
  - `compute_net_insider_buy_90d(as_of_date: date) -> Dict[str, float]`: computes 90-day open-market net USD flow (`sum(P usd_value) - sum(S usd_value)`) per symbol from `insider_trades`. Wired into `quant/snapshot.py` so `net_insider_buy_90d` is populated in daily snapshot Parquets (if added as a snapshot metric).

### `quant/disclosures/openfigi.py`
- **`resolve_cusips(cusips: Sequence[str], *, batch_size: int = 100) -> Dict[str, Optional[str]]`**:
  - Checks `cusip_ticker_cache` SQLite table first; returns cached mappings immediately.
  - Matches against local `security_master.parquet` issuer names / existing CUSIP hits before hitting network.
  - For unresolved CUSIPs, posts `[{"idType": "ID_CUSIP", "idValue": cusip}, ...]` (batches of 10 without key / 100 with `OPENFIGI_API_KEY`) to `https://api.openfigi.com/v3/mapping` via `tools._http.SESSION.post` with optional `X-OPENFIGI-APIKEY` header and rate-limit respect (`429` backoff).
  - Persists resolved ticker (preferring US common equity exchange codes `US`, `UN`, `UQ`, `UA`) — or `None` if unmapped — permanently into `cusip_ticker_cache`.

### `quant/disclosures/form13f.py` & `config/super_investors.yaml`
- **`config/super_investors.yaml`**:
  - Curated list of ~15–20 institutional 13F filers (e.g., Berkshire Hathaway, Pershing Square, Scion Asset Management, Baupost Group, Appaloosa, Greenlight Capital, Third Point, Tiger Global, Coatue, Duquesne Family Office, etc.) with **SEC-verified 10-digit CIKs** and manager categories.
- **`parse_13f_infotable_xml(xml_text: str) -> List[Dict[str, Any]]`**:
  - Parses SEC 13F `informationTable` XML (`infoTable` entries: `nameOfIssuer`, `titleOfClass`, `cusip`, `value`, `shrsOrPrnAmt/sshPrnamt`, `shrsOrPrnAmt/sshPrnamtType`, optional `putCall`).
  - Handles the SEC 2023+ transition cleanly: infotable `<value>` is normally reported in `$1,000s` (verified against total portfolio sanity bounds or XML schema version). Aggregates duplicate CUSIP rows (e.g., multiple investment discretion lines for common equity shares, keeping `putCall` metadata distinct or excluding options from share deltas).
- **`sync_super_investors(*, quarters: int = 2)`**:
  - Fetches each manager's `submissions/CIK{cik10}.json` via `SecClient`, finds recent `13F-HR` (and `13F-HR/A` amendments), locates the primary infotable XML file in the filing index, resolves CUSIPs via `openfigi.resolve_cusips()`, computes `weight_pct`, compares share counts against the prior quarter to assign `action` (`new`, `add`, `trim`, `unchanged`, plus explicit `exit` rows for positions dropped vs. prior quarter), and upserts into `super_investor_holdings`.

### `quant/disclosures/congress.py` & `tools/providers/`
- Add `get_congress_trades(self, symbol: Optional[str] = None, limit: int = 200) -> Dict[str, Any]` to `MarketDataProvider` / `ProviderBase` (`tools/providers/base.py`) and `ROUTER.get_congress_trades(...)` (`tools/providers/router.py`).
- Keyless default returns `{}` (genuine capability gap). When `FMP_API_KEY` (or `FINNHUB_API_KEY` if supported on configured plan) is set, normalizes FMP/Finnhub Senate & House disclosures into standard dicts and returns `{"trades": [...]}` or `{"error": ...}` on API failure.
- **`sync_congress_trades()`** in `quant/disclosures/congress.py`: calls `ROUTER.get_congress_trades()`, parses dollar amount brackets (`amount_low`, `amount_high`), computes `lag_days`, and inserts into `congress_trades`. Returns `{"available": False, "inserted": 0}` cleanly when no keyed provider is configured.

### `quant/disclosures/convergence.py`
- **`compute_convergence(as_of_date: Optional[date] = None, *, window_days: int = 60, model_id: Optional[str] = None) -> List[Dict[str, Any]]`**:
  - Evaluates all tracked tickers (plus any ticker active in `insider_trades` / `super_investor_holdings` / `congress_trades` within `[as_of_date - window_days, as_of_date]`):
    1. **Insider Cluster (`insider_flag`)**: within 60 days, `>= 2` distinct officers with open-market `P` buys **OR** `>= 1` C-suite (`CEO`/`CFO`) `P` buy with `usd_value >= 100_000`.
    2. **Super Investor (`super_investor_flag`)**: at least 1 tracked manager reported `action IN ('new', 'add')` in a filing with `filed_date` inside the 60-day window (plus quarter overlap).
    3. **Congress Purchase (`congress_flag`)**: at least 1 `"purchase"` disclosure inside the 60-day window (0 when no provider data exists).
    4. **Quant Top-Decile (`quant_flag`)**: latest validated snapshot score `>= 90th percentile` (`rank <= ceil(0.10 * scored_count)`) under `settings.quant_convergence_model` (default `zscore_composite`).
  - Sums active flags into `score` (`0..4`), records `families_json` + `evidence_json`, persists rows with `score >= 1` into `convergence_signals`, and returns ranked results (`score DESC`, then quant rank).

### `web/rules.py` + `web/routes/automation.py` + `web/schemas.py`
Add 5 Phase C rule types supporting structured `params` JSON in `rules`:
- `score_cross_above` (`params: {"model_id": "weighted_ranking"}`, `threshold: float`): fires when a symbol's score under the selected preset/model crosses `>= threshold` (and cooldown expired). Evaluated by `evaluate_score_rules()` immediately after nightly `_internal_quant_snapshot` completes.
- `score_cross_below` (`params: {"model_id": "weighted_ranking"}`, `threshold: float`): fires when score falls `<= threshold`.
- `insider_buy_above` (`params: {"c_suite_only": bool}`, `threshold: float` USD): fires after Form 4 ingest when an open-market `P` buy meets the USD floor (and C-suite filter if enabled).
- `super_investor_new_position` (`params: {"manager_cik": optional}`): fires after 13F sync when a tracked super investor initiates a `new` position in the watched symbol.
- `convergence_at_least` (`threshold: int` 2–4): fires after `compute_convergence()` when the symbol's convergence score meets/exceeds `threshold`.

All 5 dispatch through `_dispatch()` (`alerts._append_alert`, email, webhook) with cooldown checks — zero LLM calls.

### `web/routes/disclosures.py` & SPA (`#/disclosures` + `priceChart.js`)
Endpoints registered in `web/app.py`:
- `GET /api/disclosures/insiders` — query params: `symbol`, `role`, `tx_code`, `open_market_only=true`, `min_usd`, `days=90`, `limit=200`.
- `GET /api/disclosures/super-investors` — summary list of tracked managers + latest quarter stats + consensus top buys.
- `GET /api/disclosures/super-investors/{cik}` — manager holdings table with QoQ deltas & weights.
- `GET /api/disclosures/congress` — returns `{"available": bool, "items": [...]}` (`available: false` cleanly when no provider key exists).
- `GET /api/disclosures/convergence` — query params: `min_score=2`, `limit=100`.
- `GET /api/disclosures/{symbol}/timeline` — 5-year price series + date-aligned open-market insider (`P`/`S`) and Congress trade markers for chart overlay rendering.

Frontend (`web/templates/index.html`, `static/js/app.js`, `static/js/disclosures.js`, `static/js/priceChart.js`, `static/js/automation.js`):
- **Disclosures view (`#/disclosures`)**: left-sidebar link + 4 tabs (`Insiders`, `Super Investors`, `Convergence`, `Congress`), filter controls, sortable tables, direct SEC EDGAR filing links, clickable symbols opening `#/report/{SYM}`, and a graceful "Requires FMP or Finnhub key" state on the Congress tab when keyless.
- **Overview Price Chart Overlays (`priceChart.js` + `dashboard.js`)**: best-effort fetch of `/api/disclosures/{symbol}/timeline`; adds toggleable Chart.js scatter overlay datasets (`Insider Buy` ▲ green, `Insider Sell` ▼ red, `Congress Trade` ◆ accent) onto `renderPriceChart()` when markers exist (single-symbol mode), preserving existing multi-symbol Compare mode behavior unchanged.
- **Automation form (`automation.js`)**: exposes the 5 new rule types with conditional `Model` / `C-suite only` parameter fields.

---

## 5. Delivery sequence

### C1 — Storage migration, Form 4 XML parser & poller, and OpenFIGI CUSIP resolver
1. Add `FORM4_POLL_MINUTES`, `OPENFIGI_API_KEY`, and `QUANT_CONVERGENCE_MODEL` to `config/settings.py`.
2. Add the 5 disclosure/convergence tables and guarded `rules.params` migration to `web/db.py` + clean CRUD/query helpers.
3. Add XML/text helper on `quant/sec_client.py` and implement `quant/disclosures/form4.py` + `quant/disclosures/openfigi.py`.
4. Add offline fixture tests in `tests/test_quant_form4.py` and `tests/test_quant_openfigi.py`.
- **Exit:** Form 4 XML parses `P`/`S` vs `M`/`F`/`G`/`A`, deduplicates `(accession_no, line_no)`, normalizes roles, computes 90-day net buys, and OpenFIGI batches & caches CUSIP mappings offline cleanly.

### C2 — 13F Super Investors, Provider-Gated Congress Tracker, and Convergence Engine
1. Create `config/super_investors.yaml` with SEC-verified CIKs and implement `quant/disclosures/form13f.py`.
2. Add `get_congress_trades` capability to `tools/providers/` (`base.py`, `router.py`, `fmp.py`) and implement `quant/disclosures/congress.py`.
3. Implement `quant/disclosures/convergence.py` and wire `net_insider_buy_90d` into `quant/snapshot.py`.
4. Add offline tests in `tests/test_quant_form13f.py`, `tests/test_quant_congress.py`, and `tests/test_quant_convergence.py`.
- **Exit:** 13F QoQ deltas (`new`/`add`/`trim`/`exit`) verified on XML fixtures; Congress degrades cleanly to `{available: false}` when keyless; Convergence scores `0–4` deterministically with evidence IDs.

### C3 — Disclosures Web API, Disclosure/Factor Alert Rules, Scheduler, & CLI
1. Implement `web/routes/disclosures.py` and register in `web/app.py`.
2. Extend `web/rules.py`, `web/schemas.py`, and `web/routes/automation.py` for the 5 Phase C rule types using `rules.params`.
3. Add `quant/disclosures/pipeline.py`, CLI subcommands in `quant/__main__.py` (`poll-form4`, `sync-13f`, `sync-congress`, `compute-convergence`), and non-LLM scheduler jobs in `web/scheduler.py`.
4. Add `tests/test_web_disclosures.py` and extend `tests/test_rules.py` for all 5 new rule evaluators.
- **Exit:** All disclosure endpoints, rule CRUD/validation, and rule evaluators pass `TestClient` tests offline.

### C4 — `#/disclosures` SPA View, Price Chart Overlays, & Automation UI
1. Add Disclosures sidebar link & view HTML in `web/templates/index.html` and route `#/disclosures` in `web/static/js/app.js`.
2. Implement `web/static/js/disclosures.js` (4 tabs, filters, manager drill-down, convergence evidence badges, clean keyless Congress message).
3. Update `web/static/js/priceChart.js` and `dashboard.js` for toggleable Insider/Congress scatter markers on the stock Overview price chart.
4. Update `web/static/js/automation.js` & `app.css` to support creating/displaying the new factor and disclosure rules.
- **Exit:** All tabs, overlays, and rule creation forms render cleanly in light/dark themes.

### C5 — Verification & Documentation
1. Update `AGENTS.md`, `docs/DESIGN.md`, and this spec (`Status: Complete`).
2. Run `black --check`, `isort --check-only`, `flake8`, and full `pytest tests/`.
3. Optional small-sample live EDGAR verification (e.g., Form 4 + 13F sync for 1–2 tickers/managers via `SecClient`).
- **Exit:** Full test suite, lint checks, and docs updated with 0 failures.

---

## 6. Acceptance matrix

| Gate | Required checks |
|---|---|
| Form 4 accuracy | Open-market `P`/`S` separated from `M`/`F`/`G`/`A`; `(accession_no, line_no)` idempotency and 90-day net dollar buy verified in `test_quant_form4.py`. |
| 13F & CUSIP mapping | `infotable` XML weights, `$1,000s` normalization, QoQ `new`/`add`/`trim`/`exit` logic, and persistent OpenFIGI cache verified in `test_quant_form13f.py` and `test_quant_openfigi.py`. |
| Congress degradation | Missing API key returns empty capability gap cleanly without raising or scraping (`test_quant_congress.py`). |
| Convergence signals | 60-day window flags and `0–4` score computation with evidence links verified in `test_quant_convergence.py`. |
| Alert rules | All 5 new rule types (`score_cross_*`, `insider_buy_above`, `super_investor_new_position`, `convergence_at_least`) fire once per cooldown via `alerts.py` without touching `llm_budget` (`test_rules.py`). |
| Web API & UI | `/api/disclosures/*` endpoints pass `TestClient` checks (`test_web_disclosures.py`); `#/disclosures` and chart overlays degrade cleanly when empty. |
| Code quality | `pytest tests/`, `black --check`, `isort --check-only`, and `flake8` pass with zero failures. |

---

## 7. Out of scope (deferred to Phases D–F)

- Month-end PIT backtest partitions, survivorship-aware portfolio backtester, and walk-forward / Monte Carlo validation (**Phase D**).
- NL-to-filter AI search, AST formula sandbox, 10-K/10-Q filing diffs, and tax-loss harvesting (**Phase E**).
- Rust/WASM in-browser compute and multi-tenant SaaS promotion (**Phase F**).
