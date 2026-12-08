# EquityLens — Comprehensive Stock & ETF Analysis

A local-first equity and ETF research platform built on **CrewAI 1.x**, a **Parquet + DuckDB quantitative analytics sidecar**, and a **FastAPI + vanilla JS** single-user web workspace — working out of the box with free, keyless data sources (only an LLM API key is required).

---

## Features

### Multi-Agent AI Analysis Pipeline (CrewAI 1.x)
- **11 specialised agents** — Data Collector, Technical Analyst, Fundamental Analyst, Risk Analyst, Sentiment Analyst, Market Analyst, Industry Analyst, Competitor Analyst, Economic Analyst, Investment Advisor, and Report Generator.
- **Native `crewai.LLM`** — no LangChain wrapper; supports OpenAI, Anthropic, **OpenRouter** (including per-stage/category model selection across `extraction`, `synthesis`, etc.), Ollama, and any LiteLLM provider.
- **Per-run safety stops & observability** — `llm_budget.py` (`MAX_LLM_CALLS_PER_RUN`, default 300), `token_meter.py` spend tracking (`LLM_TOKEN_ALERT`), execution timeouts (`max_execution_time`), tool-result caching, and tool telemetry.
- **Pre-publish quality gates:**
  - **Recommendation guardrail (`synthesize_recommendation`):** validates rating vs. target implied return (`Hold` within ±25%, `Buy >= -10%`, `Sell <= +10%`, `0.4x–3.0x` tape band) with up to 2 automatic retries before saving.
  - **Self-review & surgical repair (`tools/self_review.py`):** deterministic audit against verified `ReportModel` figures (market cap, trailing P/E, EV/EBITDA, horizon tile, appendix consistency, prompt leaks). Clean drafts cost **0 extra LLM calls**; flagged drafts trigger at most 1 surgical repair pass before rendering HTML/PDF.
- **Resume failed/incomplete runs:** `POST /api/analyze` with `resume: true` (and CLI `--resume`) reuses `{SYM}_data.json`, cached structured data, and finished specialist markdown files instead of re-paying for completed stages.

### Deterministic Data & ETF Holdings
- **Structured data pipeline (`flow_crew.py` + `yf_summaries.py`):** fetches price snapshot, technicals, consensus targets & 30-day estimate revisions, 3-year financials, insider/institutional ownership, options put/call, and sentiment in parallel (`ThreadPoolExecutor`) with a single frozen price/as-of snapshot so every stage and exhibit cites the same numbers.
- **Free, keyless sources (with fallbacks):** Yahoo Finance, **SEC EDGAR** (10-K/10-Q MD&A/Risk Factors, XBRL `companyfacts`, Form 4, 13F-HR, and **Form N-PORT** ETF holdings), FRED (+ yfinance macro proxies), Stocktwits, Reddit (JSON → RSS fallback), CNN Fear & Greed, Google/Bing/Yahoo News RSS, and DuckDuckGo.
- **Full ETF Holdings (`tools/etf_holdings.py`):** fetches full ETF portfolios from keyless SEC Form N-PORT filings (matching by `company_tickers_mf.json` or fund name/family, backfilling yfinance foreign tickers like `005930.KQ`), with optional **FMP** (`FMP_API_KEY`) and **Polygon.io** (`POLYGON_API_KEY`) enrichment.

### Publication-Grade HTML & Typst PDF Reports
- **Deterministic renderers (`tools/report_tools.py`, `tools/pdf_report.py`, `tools/report_model.py`):** HTML reports and **Typst-typeset PDFs** both read the same `ReportModel` so cover metrics, charts, tables, and prose match.
- **PDF layout & exhibits:** cover KPI tiles (including `12–18 months` range horizons), inline SVG relative-return / FCF / valuation football-field / peer scatter charts, 3-year forecast & comps tables, **Top 10 ETF holdings** + a **separate Full Holdings Schedule page**, and Rating/Risk/Confidence + Valuation methodology appendices.

### Quant Sidecar, Screener, Backtester & Disclosures (`quant/`)
- **107-factor Quantitative Store (`quant/`):** local Parquet + DuckDB sidecar over `security_master`, XBRL `facts_as_of()` D+1 visibility, 9 preset scoring models, and Piotroski F-Score / Altman Z-Score / Beneish M-Score forensics.
- **Custom Formulas & NL Search:** vectorized AST formula sandbox (`custom:<id>`) and natural-language equity screening (`NL_SEARCH_MODEL`).
- **Point-in-Time Backtester (`quant/backtest/`):** monthly PIT strategy simulation with T-bill sleeve, transaction costs, walk-forward validation, and block-bootstrap Monte Carlo.
- **Disclosures & Filing Diff:** Form 4 open-market insider tracker, 13F Super Investor holdings, provider-gated Congress trades, 60-day convergence signals, and 10-K/10-Q Item 1A/7 red-flag diffing.

---

## Quick Start

```bash
cd comprehensive_stock_analysis
pip install -e .
```

Configure at least one LLM credential in `.env`:
```env
OPENROUTER_API_KEY=sk-or-...    # or OPENAI_API_KEY / ANTHROPIC_API_KEY
LLM_PROVIDER=openrouter         # optional provider override
LLM_MODEL=openrouter/free       # optional model override
SEC_EDGAR_EMAIL=you@domain.com  # required by SEC EDGAR fair-access User-Agent
FRED_API_KEY=demo               # optional FRED economic data
FMP_API_KEY=                    # optional (10y statements, transcripts, ETF holdings)
POLYGON_API_KEY=                # optional (quotes, daily bars, grouped daily)
```

### CLI

```bash
# Launch the local Web UI → http://127.0.0.1:8000
equitylens-web                       # or: python -m stock_analysis.web
python -m stock_analysis.web --port 9000

# Single stock or ETF analysis
equitylens AAPL                      # or: python -m stock_analysis.main AAPL
python -m stock_analysis.main AAPL
python -m stock_analysis.main AAPL --depth deep
python -m stock_analysis.main AAPL --no-cache
python -m stock_analysis.main DRAM                  # auto-detects ETF
python -m stock_analysis.main AAPL --llm-provider anthropic --model claude-sonnet-4-6

# Quant Analytical Store CLI
python -m stock_analysis.quant build-universe
python -m stock_analysis.quant backfill-facts
python -m stock_analysis.quant backfill-prices
python -m stock_analysis.quant build-snapshot
python -m stock_analysis.quant status
```

Reports are written to `reports/<SYMBOL>/` (markdown per specialist, `{SYM}_chart_data.json`, `html/{SYM}_report.html`, and `pdf/{SYM}_report.pdf`).

---

## Web UI (`http://127.0.0.1:8000`)

Single-user FastAPI + no-build vanilla JS/Chart.js workspace with persistent left sidebar, light/dark theme toggle, bundled Inter font, and SQLite persistence (`data/app.db`):

- **New Analysis (`#/new`):** Choose ticker, depth, asset type, cache, and `Resume finished stages`. Displays **pre-run expected runtime & stage breakdown** (`GET /api/analyze/estimate`), a **live 4-stage timer stepper** (`Data collection`, `Specialist analysis`, `Synthesis`, `Report`), smooth elapsed/remaining countdown chips, live tokens & LLM calls, queue chips, cooperative **Cancel**, and automatic re-attach on reload. Runs serialize cleanly through a persistent FIFO single-worker `JobManager`.
- **10-Tab Equity & ETF Dossier (`#/report/<SYMBOL>`):** Overview (AI banner, price chart + SMA overlays, Top 10 ETF holdings, scoring summary, returns vs. SPY, dividends, news, peers, fundamentals), News, Scoring (9 models), Insiders & Congress, Institutions & 13F, Earnings, Income Statement, Cash Flow, Balance Sheet, Filing Diff & AI Report (embedded HTML + PDF download) — plus a dedicated **Holdings (`N`)** tab for ETFs with search, category filters, and CSV export.
- **History & Compare (`#/history`, `#/compare`):** Gallery with rating/status badges (`Incomplete output` vs. `Review flagged`), sparklines, key metrics, per-card **Resume** / **Refresh**, and multi-symbol side-by-side comparison.
- **Screener (`#/screener`):** 107-metric ranking table, NL search bar, Formula Sandbox, live weight sliders, Universe Map, Audit Drawer, and Compare Mode.
- **Backtester (`#/backtest`) & Disclosures (`#/disclosures`):** Isolated PIT backtest runner with equity/drawdown charts and trade logs; Form 4 / 13F / Congress / 60-day convergence tables.
- **Portfolio (`#/portfolio`), Watchlist (`#/watchlist`), Automation (`#/automation`), Settings (`#/settings`):** FIFO cost-basis ledger, CSV import, benchmark alpha/beta/Sharpe, factor X-Ray + TLH lot scanner; cron schedules & multi-family alert rules; per-stage LLM provider/model configuration.

---

## Configuration (`config/settings.py`)

| Variable | Default | Purpose |
|---|---|---|
| `LLM_PROVIDER` / `LLM_MODEL` | from `llm_config.yaml` | Global LLM provider & model override (OpenAI, Anthropic, OpenRouter, etc.) |
| `FRED_API_KEY` | `demo` | Federal Reserve economic indicators |
| `SEC_EDGAR_EMAIL` | `contact@example.com` | User-Agent contact required by SEC EDGAR ToS |
| `FMP_API_KEY` / `POLYGON_API_KEY` | unset | Optional premium providers (app works fully without them) |
| `REPORT_OUTPUT_DIR` / `DATA_OUTPUT_DIR` / `QUANT_DATA_DIR` | `<project>/reports`, `data`, `data/quant` | Anchored to project root |
| `MAX_WORKERS` | `4` | Concurrency for structured fetch and specialist stages |
| `MAX_LLM_CALLS_PER_RUN` | `300` | Hard per-run LLM call cap (`llm_budget.py`) |
| `LLM_TOKEN_ALERT` | `0` | Log WARNING if tokens/run exceed N (0 = off) |
| `DATA_CACHE_TTL` | `86400` | Cross-run data-bundle cache TTL in seconds (`0` disables) |
| `REDIS_URL` | `redis://localhost:6379/0` | Optional Redis tier (memory + disk `.tool_cache/` active when absent) |
| `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `8000` | Local web UI bind address |
| `QUANT_ENABLED` | `true` | Enable nightly quant snapshot & dossier enrichment |

---

## Linting

Run from `comprehensive_stock_analysis/` using the project `.venv` (which pins `crewai==1.14.5`):

```bash
black --check src/
isort --check src/
flake8 src/
```

---

## Project Structure

```
comprehensive_stock_analysis/
├── src/stock_analysis/
│   ├── agents/          # 11 specialist agents (extend BaseAgent)
│   ├── config/          # agents.yaml, flow_tasks.yaml, llm_config.yaml, quant configs, settings.py
│   ├── crew/            # flow_crew.py (Flow + guardrails + self-review gate), event_listener.py
│   ├── models/          # Pydantic v2 data & InvestmentRecommendation models
│   ├── quant/           # Parquet + DuckDB store, scoring (9 presets), disclosures, PIT backtester,
│   │                    #   dossier.py, formula.py, nl_search.py, filing_diff.py
│   ├── web/             # FastAPI app, jobs.py (FIFO queue + duration estimator), progress.py (StageTracker),
│   │                    #   run_review.py, scheduler.py, rules.py, db.py (SQLite), routes/, static/, templates/
│   └── tools/           # data collectors, yf_summaries, etf_holdings (SEC N-PORT), providers router,
│                        #   analysis/calculation/portfolio/backtest tools, cache, _http,
│                        #   report_model.py, report_tools.py (HTML), pdf_report.py (Typst PDF), self_review.py
├── docker-compose.yml   # app + Redis
├── Dockerfile
├── pyproject.toml
└── requirements.txt
```

---

## Docker

```bash
cp .env.example .env            # add your LLM key and SEC_EDGAR_EMAIL
docker compose up --build       # web UI → http://127.0.0.1:8000 (host loopback only)
docker compose run --rm app python -m stock_analysis.main AAPL
```

The stack runs the app plus an optional Redis cache. Reports, data, and logs persist to `./reports`, `./data`, and `./logs`.

---

## License

Released under the [MIT License](../LICENSE). Bundled assets, dependency licenses, and third-party data-source terms are listed in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

---

## Disclaimer

This tool is for educational and research purposes only. It does not constitute financial advice. Always consult a qualified financial advisor before making investment decisions. Past performance does not guarantee future results.
