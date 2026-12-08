# EquityLens

**EquityLens** is a local-first, multi-agent equity and ETF research platform pairing an **11-agent AI analysis pipeline (CrewAI 1.x)** with a **local quantitative analytics sidecar (Parquet + DuckDB)** and a **FastAPI + vanilla JS web workspace**.

---

## Key Capabilities

- **Multi-Agent AI Analysis (`#/new`):** Runs *Quick*, *Standard*, or *Deep* research pipelines across 11 specialized analysts, with OpenRouter & per-stage model selection, live per-stage timers, historical runtime/ETA estimation, hard LLM-call budgets, 24h cross-run caching, and stage-level **Resume**.
- **Pre-Publish Quality Controls:** Native CrewAI recommendation guardrail (rating vs. target consistency), deterministic prose-vs-data audit + 1-pass surgical self-repair (`tools/self_review.py`), and post-run contract verification (`web/run_review.py`).
- **10-Tab Equity & ETF Dossier (`#/report/<SYMBOL>`):** Interactive Overview, News, 9-Model Scoring, Insiders & Congress, 13F Institutions, Earnings, Financials, Filing Diff & AI Report — plus full **SEC Form N-PORT** ETF holdings (**Top 10** on Overview and a searchable/filterable **Holdings** tab).
- **Publication-Grade PDF & HTML Reports:** Deterministic HTML reports plus Typst-typeset institutional PDFs featuring cover stat tiles, SVG exhibits, 3-year forecasts, peer comps, dedicated ETF full-holdings schedule pages, and methodology appendices.
- **Quant Screener, PIT Backtester & Disclosures:** 107 cross-sectional factors, Piotroski/Altman/Beneish forensics, natural-language screening, custom AST formula sandbox (`custom:<id>`), monthly point-in-time strategy backtester, Form 4 / 13F / Congress convergence tracking, FIFO portfolio ledger + factor X-Ray/TLH, and cron/alert automation.

---

## Quick Start

All commands run from `comprehensive_stock_analysis/`:

```bash
cd comprehensive_stock_analysis
pip install -e .

# Launch the local Web UI → http://127.0.0.1:8000
equitylens-web                  # or: python -m stock_analysis.web

# Run CLI analysis
equitylens AAPL                 # or: python -m stock_analysis.main AAPL
equitylens DRAM --depth standard
```

See [comprehensive_stock_analysis/README.md](comprehensive_stock_analysis/README.md) for full configuration, API endpoints, Quant CLI commands, and Docker instructions.

---

## License & Disclaimer

EquityLens is released under the [MIT License](LICENSE). Bundled assets, dependency licenses, and third-party data-source terms are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

EquityLens is research and analytical tooling for informational and educational purposes only. It is not investment, legal, or tax advice.
