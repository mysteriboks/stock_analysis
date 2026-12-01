# Quant Research Platform — Tech Stack Recommendation

Companion to [QUANT_ENHANCEMENT_PLAN.md](QUANT_ENHANCEMENT_PLAN.md). It recommends the stack for
the updated Equity Lens app (existing per-ticker CrewAI analysis + the new quant screener,
backtester, and disclosure trackers), compares it with the stack in the source PRD, and says when
to move to the heavier option.

**Status:** Approved — 2026-11-30 (decisions recorded in section 9).

## 1. Principles

1. **Extend, don't replace.** Keep what already works: FastAPI, SQLite (WAL), APScheduler, the no-build SPA, the provider `ROUTER`, and the shared `tools/_http.SESSION`.
2. **Zero-config local run.** `pip install` + `python -m stock_analysis.web` must still work with no external services. Redis, Postgres, and paid keys stay optional.
3. **One language on the server.** Python for pipeline, scoring, backtest, and API, so there is a single reference implementation to test.
4. **Add a dependency only when it removes real work** and its wheels install next to the pinned `crewai==1.14.5`.
5. **Deterministic numbers; the LLM only narrates or parses.**

## 2. Recommended stack

### 2.1 Layer-by-layer

| Layer | Recommendation | Status | Why (and what it replaces from the PRD) |
|---|---|---|---|
| Language / runtime | Python 3.12+ (the repo supports 3.10–3.13; the Dockerfile uses 3.11) | Existing | Bump the Docker base to 3.12 so it matches current dev (3.13). No change to the supported range. |
| API | FastAPI + Pydantic v2 + uvicorn (`workers=1`) | Existing | Same as PRD. `workers=1` stays: the analysis queue and global LLM meters are process-wide. |
| Agent framework | CrewAI 1.14.5 (pinned) via LiteLLM | Existing | Unchanged. Quant code does **not** depend on it. |
| App state DB | SQLite (WAL) at `data/app.db` | Existing | Replaces the PRD's Postgres 16 for single-user use. Holds watchlist, jobs, rules, models, disclosures. |
| Analytical store | **Parquet** files under `data/quant/` | New | Replaces PRD's S3/R2 Parquet partitions. Local disk, same format. |
| Analytical query engine | **DuckDB** (Python) | New | Replaces PRD's Polars + DuckDB-WASM. Reads Parquet directly, does as-of joins and window functions, and is zero-ops. |
| Columnar interchange | **PyArrow** | New | Required by DuckDB/pandas for fast Parquet I/O. Also the future Arrow-snapshot format for Phase F. |
| Dataframes / math | pandas, NumPy, SciPy | Existing | Reuse existing indicator code. No Polars: one dataframe API in the repo. |
| Batch orchestration | APScheduler + `quant/pipeline.py` (explicit steps, quality gates) + CLI | Existing + new code | Replaces Dagster. Revisit if jobs need retries, lineage, or multiple workers. |
| Event / polling | APScheduler interval jobs + SQLite tables | Existing | Replaces NATS JetStream. |
| Cache | Existing 3-tier (`tools/cache.py`): Redis (optional) → memory → disk | Existing | Redis stays optional. Do not make it a hard dependency. |
| HTTP | `tools/_http.SESSION` (+ a token-bucket wrapper for SEC) | Existing + small addition | All new network code goes through it so tests keep patching one place. |
| XML parsing | lxml | Existing | Form 4 / 13F / atom feeds. |
| Expression sandbox | Python stdlib `ast` | Stdlib | No `eval`; no new dependency. |
| NL search LLM | LiteLLM (already via CrewAI) with JSON-schema output, default OpenRouter | Existing | Same as PRD, but with an isolated rate limiter instead of `llm_budget`. |
| Frontend | Existing no-build SPA (vanilla JS ES modules) + Chart.js | Existing | Replaces Next.js/Tailwind/TanStack. See 2.2 for the two additions. |
| Price charts with markers | **TradingView Lightweight Charts** (vendored single file in `static/vendor/`) | New (optional) | Better than Chart.js for OHLC + insider/Congress markers (PRD FR-3.4). Apache-2.0; needs the attribution notice the library requires (**verify** at adoption). |
| Large tables | Hand-written windowed rendering (~150 lines) | New code | Replaces TanStack Table. A 3,000–5,000 row grid does not need a framework. |
| Auth / billing | None (local single-user) | — | Clerk/Stripe belong to Phase F only. |
| Testing | pytest, FastAPI `TestClient`, offline fixtures | Existing | Add `pytest-benchmark`-style timing via plain `time.perf_counter` tests marked `slow`. No new test dependency required. |
| Quality gates | black, isort, flake8 (blocking); mypy (advisory, but clean for `quant/`) | Existing | Unchanged. |
| Packaging / deploy | `pip` + `pyproject.toml`; Docker image (`python:3.12-slim`) | Existing | Add `duckdb`, `pyarrow`. Mount `data/` as a volume (already done). |

### 2.2 What to add, and nothing more

New runtime dependencies for Phases A–E:

| Package | Needed from | Notes |
|---|---|---|
| `duckdb` | Phase A | Verify the wheel installs on this platform and Python 3.13 **(verify)**. |
| `pyarrow` | Phase A | Same check. |
| TradingView Lightweight Charts (JS, vendored) | Phase C | Optional; Chart.js scatter overlay is the fallback. |

Everything else (lxml, pandas, NumPy, SciPy, APScheduler, FastAPI) is already a dependency.

**Gate before Phase A:** in a clean virtualenv, `pip install -e ".[dev]" duckdb pyarrow` must resolve
alongside `crewai[anthropic,google-genai]==1.14.5` and the full test suite must still pass. The
crewai pin exists because newer releases needed a lancedb build unavailable on this platform, so
do not assume a new wheel is safe.

## 3. Comparison with the PRD stack

| PRD choice | Recommendation here | Reason to differ | When the PRD choice becomes right |
|---|---|---|---|
| Next.js + TypeScript + Tailwind | Keep vanilla-JS SPA | No build toolchain, no JS tests today; rewriting the UI would dwarf the feature work | Multi-user product, a design system, or > ~10 complex views |
| Rust → WASM compute (`wasm-pack`) | Server-side Python (NumPy + DuckDB) | One verified implementation; 100 ms server rescoring on ~5,000 rows is fine locally | Hosted app where server round-trips or cost per recalculation matter (< 20 ms target) |
| Apache Arrow snapshot via CDN | Parquet on local disk | No CDN or public clients | Hosted app (same Arrow file format, so migration is cheap) |
| Polars | pandas (+ DuckDB for heavy joins) | Already the repo standard; avoids two dataframe dialects | If pandas becomes a measured bottleneck in the nightly job |
| Dagster | APScheduler + explicit pipeline | One machine, ~8 steps | Multiple workers, backfill UI, or lineage requirements |
| NATS JetStream | APScheduler + SQLite | Single process | Multiple services need decoupled fan-out |
| PostgreSQL 16 + S3/R2 | SQLite + local Parquet | Single user | Multi-user or multi-host deployment |
| Redis 7 (required) | Redis optional | Existing cache already degrades to memory/disk | Shared cache across multiple app instances |
| Clerk + Stripe | None | Local | Hosted product |
| DuckDB-WASM in browser | Server-side DuckDB | No browser compute | Offline / client-heavy backtests |

## 4. Data sources and providers

| Need | Keyless default | Optional upgrade | Integration point |
|---|---|---|---|
| Security universe | SEC `company_tickers_exchange.json` | FMP ETF/stock lists | `quant/universe.py` |
| Fundamentals (PIT) | SEC EDGAR companyfacts (XBRL, from ~2010) | FMP (as-reported statements) | `quant/sec_facts.py` via `ROUTER` |
| Prices | yfinance (batched) | Polygon grouped-daily; Alpaca | `quant/prices.py`, existing price chain |
| Delisted history | **None** | Paid source (Polygon, EODHD, FMP, Sharadar — **verify** terms) | `quant/backtest/pit_store.py` |
| Form 4 | EDGAR atom feed + XML | sec-api.io | `quant/disclosures/form4.py` |
| 13F | EDGAR infotable XML | — | `quant/disclosures/form13f.py` |
| CUSIP→ticker | OpenFIGI (keyless, low rate limit) | OpenFIGI key | `quant/disclosures/openfigi.py` |
| Congress trades | None (terms of official sources) | FMP or Finnhub (**verify** tier) | `congress.py`, hidden if absent |
| Risk-free / macro | FRED (existing key) | — | `quant/backtest/pit_store.py` |
| Benchmarks | yfinance SPY adjusted close | Polygon | `benchmarks.parquet` |

## 5. Runtime and deployment

- **Local (default):** one process, `python -m stock_analysis.web`. Nightly snapshot and pollers are scheduler jobs inside it. A CLI (`python -m stock_analysis.quant ...`) runs the same pipeline by hand or from cron.
- **Docker:** keep `app` (now `python:3.12-slim`). `redis` is optional. The existing `db` (PostgreSQL 15 in `docker-compose.yml`; the plan docs say 16) is **not used by the app today**, since persistence is SQLite. Leave it for Phase F or remove it.
- **Sizing (estimates, confirm by measurement):** raw EDGAR facts ≈ a few GB for ~5,000 CIKs; prices ≈ 1–2 GB for 20 years; daily snapshots tens of MB each. Plan for ~10 GB under `data/quant/` and apply the snapshot-retention rule in the enhancement plan.
- **Concurrency rules** (carry over from AGENTS.md): analysis jobs stay single-worker; quant pipeline, backtests, and pollers use their own executors and never touch `llm_budget`/`token_meter`.
- **Security:** unchanged local-only posture (`127.0.0.1`, no auth). Phase F requires `docs/PHASES.md` Phase 1 hardening first.

## 6. Performance targets (adapted from the PRD)

| Requirement | PRD target | Local target |
|---|---|---|
| Re-score 3,000–5,000 stocks | < 20 ms in browser | < 100 ms server time; sliders debounced 150 ms |
| 20-year monthly backtest | < 1.5 s (WASM/DuckDB-WASM) | < 5 s |
| Nightly batch | by 6:30 PM ET, < 15 min | Start 5:30 PM ET, incremental < 15 min |
| Form 4 freshness | 10-minute polling | Same (`FORM4_POLL_MINUTES`) |
| Snapshot size | 2–4 MB gzipped | Not constrained locally |

## 7. Migration path to the PRD stack (Phase F)

The local design keeps the seams where the PRD stack plugs in:

1. **Snapshot format:** daily Parquet is already columnar; export as Arrow/Brotli to a CDN unchanged.
2. **Scoring engine:** `quant/scoring` is pure functions over a dataframe with a declarative model spec (YAML/JSON), so it can be ported to Rust/WASM and verified against the Python implementation as the oracle.
3. **Storage:** `web/db.py` is the only SQLite touchpoint; swap in Postgres behind the same functions. Parquet directory → S3/R2 prefix.
4. **Orchestration:** `quant/pipeline.py` steps map one-to-one to Dagster assets.
5. **Events:** pollers write rows then call rule evaluators; replace the call with a NATS publish.
6. **Auth/billing:** add as middleware plus a `user_id` column; requires the security hardening first.

## 8. Risks and open checks

| Risk | Check / mitigation |
|---|---|
| `duckdb`/`pyarrow` wheel unavailable or conflicts with crewai pin | Install gate in section 2.2, before any Phase A code |
| Vanilla JS grid performance with 5,000 rows | Windowed rendering; benchmark in-browser; escalate to a small vendored library only if needed |
| Lightweight Charts licensing/attribution | Verify at adoption; Chart.js overlay is the fallback |
| Single-process load (nightly job + analysis + pollers) | Separate executors; pipeline I/O is network-bound; measure before adding processes |
| pandas slowdown on the full facts table | Do heavy joins in DuckDB; keep pandas for final per-snapshot math |
| Docker base mismatch (3.11 vs 3.13 dev) | Move image to 3.12+ and run tests in CI on the same version |

## 9. Resolved decisions (2026-11-30)

| # | Decision | Outcome |
|---|---|---|
| 1 | Frontend | **Keep the vanilla-JS SPA** plus optional vendored TradingView Lightweight Charts. No Next.js rewrite for Phases A–E. |
| 2 | Scoring and backtest compute | **Server-side Python** (NumPy/pandas + DuckDB) for v1. Rust/WASM deferred to Phase F. |
| 3 | Unused Postgres service | **Keep** the `db` service in `docker-compose.yml` for optional Phase F. |
| 4 | Docker base image | **Bump to `python:3.12-slim`** as part of Phase A setup. |

Data and scope decisions (keyless-only, S&P 500 + Nasdaq-100 initial universe, Congress tracker gated on a paid provider, `{quant_data}` CrewAI integration, OpenRouter Flash-class NL model, phase order A → E) are recorded in [QUANT_ENHANCEMENT_PLAN.md](QUANT_ENHANCEMENT_PLAN.md) section 12.
