# Third-Party Notices

EquityLens is distributed under the MIT License (see [LICENSE](LICENSE)). It bundles or depends on the third-party components listed below, each under its own license. This file is informational; the authoritative license text for each component ships with that component.

---

## Bundled Assets

| Component | Version | License | Copyright | Location |
|---|---|---|---|---|
| Inter (variable font) | 4.x | SIL Open Font License 1.1 | © The Inter Project Authors | `comprehensive_stock_analysis/src/stock_analysis/web/static/fonts/InterVariable.woff2` |
| Chart.js | 4.4.1 | MIT | © Chart.js Contributors | `comprehensive_stock_analysis/src/stock_analysis/web/static/vendor/chart.umd.min.js` |

---

## Direct Python Dependencies

Installed from PyPI at install time (not vendored). Licenses as declared in each package's metadata.

| Package | License |
|---|---|
| crewai, crewai-tools | MIT |
| openai | Apache-2.0 |
| anthropic | MIT |
| yfinance | Apache-2.0 |
| pandas | BSD-3-Clause |
| numpy | BSD-3-Clause (with bundled MIT/Zlib/0BSD/CC0 components) |
| requests | Apache-2.0 |
| beautifulsoup4 | MIT |
| lxml | BSD-3-Clause |
| feedparser | BSD-2-Clause |
| pydantic, pydantic-settings | MIT |
| python-dotenv | BSD-3-Clause |
| scipy | BSD-3-Clause |
| jinja2 | BSD-3-Clause |
| matplotlib | Matplotlib License (PSF-based) |
| openpyxl | MIT |
| typst | Apache-2.0 |
| markdown | BSD-3-Clause |
| pymdown-extensions | MIT |
| pytrends | Apache-2.0 |
| redis | MIT |
| fastapi | MIT |
| uvicorn | BSD-3-Clause |
| apscheduler | MIT |
| duckdb | MIT |
| pyarrow | Apache-2.0 |

No direct dependency is licensed under GPL, LGPL, or AGPL. Transitive dependencies should be audited with a tool such as `pip-licenses` as part of release packaging.

---

## Data Sources & Terms of Use

EquityLens retrieves market, filing, and sentiment data from the third-party services below at the user's request. **EquityLens does not license or redistribute this data.** Each user and deployer is responsible for complying with the terms of every provider they enable. Several free sources are unofficial or intended for personal, non-commercial use and may require a separate commercial license, or should be disabled, in commercial deployments.

| Source | Access | Notes |
|---|---|---|
| Yahoo Finance (via `yfinance`) | Unofficial, keyless | Personal-use terms; not affiliated with Yahoo. Default fallback provider. |
| SEC EDGAR (XBRL, Form 4, 13F, N-PORT) | Official, keyless | Public data; SEC fair-access policy requires a real contact email in the User-Agent (`SEC_EDGAR_EMAIL`) and ≤ 10 requests/second. |
| FRED (Federal Reserve Bank of St. Louis) | Official API | Subject to FRED API terms; set `FRED_API_KEY`. |
| Financial Modeling Prep (FMP) | Commercial API (optional) | Requires the user's own subscription (`FMP_API_KEY`). |
| Polygon.io | Commercial API (optional) | Requires the user's own subscription (`POLYGON_API_KEY`). |
| OpenFIGI | Official API | CUSIP → ticker mapping; subject to OpenFIGI terms. |
| Google News / Bing News / Yahoo Finance / Bloomberg RSS | Public RSS feeds | Headlines and links only; content remains the property of the publishers. |
| Google Trends (via `pytrends`) | Unofficial, best-effort | Not affiliated with Google. |
| Stocktwits, Reddit | Public endpoints, best-effort | Subject to each platform's API / developer terms. |
| CNN Fear & Greed Index | Public endpoint, best-effort | Market-wide sentiment indicator; property of CNN. |
| LLM providers (OpenAI, Anthropic, OpenRouter, etc.) | Commercial APIs | Requires the user's own API keys; prompts include retrieved market data. Subject to each provider's usage policies. |

All trademarks, service marks, and company names are the property of their respective owners. Their mention does not imply endorsement or affiliation.

---

## Disclaimer

EquityLens is research and analytical tooling for informational and educational purposes only. It does not provide investment, legal, or tax advice, and AI-generated content may be inaccurate. Data may be delayed, incomplete, or wrong. Verify independently and consult a qualified professional before making financial decisions.
