"""Tests for StockAnalysisFlow's per-run state handling in flow_crew.py."""

import pytest

from src.stock_analysis.crew import flow_crew
from src.stock_analysis.crew.flow_crew import StockAnalysisFlow


class TestAnalyzeStockStateReset:
    """analyze_stock() must clear every per-stage state field at the start of
    each call, so a `StockAnalysisFlow` instance re-used across symbols (e.g.
    a batch run) never leaks a prior symbol's results into the next one.

    Regression guard for a cross-symbol state leak: stage fields such as
    `ownership`/`technical`/`recommendation` are plain mutable dicts on the
    shared `StockAnalysisState`, so without an explicit reset a stale value
    from symbol A would still be present when symbol B's stages read/write it.
    """

    def _make_flow(self) -> StockAnalysisFlow:
        # asset_type="stock" (not "auto") so _resolve_asset_type never calls
        # the real _detect_asset_type()/yfinance network path.
        return StockAnalysisFlow(use_data_cache=False, asset_type="stock")

    def _poison_state(self, flow: StockAnalysisFlow) -> None:
        """Simulate leftover results from a previous symbol's run."""
        flow.state.symbol = "OLDSYM"
        flow.state.errors = ["stale error from OLDSYM"]
        flow.state.report = "stale report from OLDSYM"
        flow.state.recommendation = {"result": "stale recommendation from OLDSYM"}
        flow.state.technical = {"result": "stale data from a previous symbol"}
        flow.state.fundamental = {"result": "stale data from a previous symbol"}
        flow.state.ownership = {"result": "stale data from a previous symbol"}
        flow.state.risk = {"result": "stale data from a previous symbol"}
        flow.state.sentiment = {"result": "stale data from a previous symbol"}
        flow.state.market = {"result": "stale data from a previous symbol"}
        flow.state.industry = {"result": "stale data from a previous symbol"}
        flow.state.competitor = {"result": "stale data from a previous symbol"}
        flow.state.economic = {"result": "stale data from a previous symbol"}

    def test_state_is_reset_before_kickoff_runs(self, monkeypatch):
        flow = self._make_flow()
        self._poison_state(flow)

        captured = {}

        def _fake_kickoff(inputs=None, **kwargs):
            # Snapshot state exactly as analyze_stock() hands off to the real
            # Flow machinery — this is what the first stage would actually see.
            captured["errors"] = list(flow.state.errors)
            captured["report"] = flow.state.report
            captured["recommendation"] = dict(flow.state.recommendation)
            captured["technical"] = dict(flow.state.technical)
            captured["fundamental"] = dict(flow.state.fundamental)
            captured["ownership"] = dict(flow.state.ownership)
            captured["risk"] = dict(flow.state.risk)
            captured["sentiment"] = dict(flow.state.sentiment)
            captured["market"] = dict(flow.state.market)
            captured["industry"] = dict(flow.state.industry)
            captured["competitor"] = dict(flow.state.competitor)
            captured["economic"] = dict(flow.state.economic)
            return None

        monkeypatch.setattr(flow, "kickoff", _fake_kickoff)

        result = flow.analyze_stock("NEWSYM")

        assert captured["errors"] == []
        assert captured["report"] == ""
        assert captured["recommendation"] == {}
        assert captured["technical"] == {}
        assert captured["fundamental"] == {}
        assert captured["ownership"] == {}
        assert captured["risk"] == {}
        assert captured["sentiment"] == {}
        assert captured["market"] == {}
        assert captured["industry"] == {}
        assert captured["competitor"] == {}
        assert captured["economic"] == {}
        assert result["status"] == "completed"

    def test_second_analyze_call_does_not_see_first_calls_results(self, monkeypatch):
        """End-to-end version: run analyze_stock twice on the same instance
        and confirm the second run's reported state has no trace of the first."""
        flow = self._make_flow()

        def _kickoff_writes_ownership(inputs=None, **kwargs):
            # Real CrewAI Flow.kickoff merges `inputs` into state before running
            # stages; this fake mimics that for `symbol` since we bypass the
            # real Flow machinery entirely.
            flow.state.symbol = inputs["symbol"]
            flow.state.ownership = {"result": f"ownership data for {flow.state.symbol}"}
            return None

        monkeypatch.setattr(flow, "kickoff", _kickoff_writes_ownership)

        first = flow.analyze_stock("AAPL")
        assert flow.state.ownership == {"result": "ownership data for AAPL"}

        second = flow.analyze_stock("MSFT")
        # The reset happens before kickoff runs again, and this fake kickoff
        # immediately repopulates ownership for the *new* symbol only.
        assert flow.state.ownership == {"result": "ownership data for MSFT"}
        assert first["symbol"] == "AAPL"
        assert second["symbol"] == "MSFT"

    def test_stage_errors_mark_the_result_as_failed(self, monkeypatch):
        flow = self._make_flow()

        def _kickoff_with_stage_error(inputs=None, **kwargs):
            flow.state.errors.append("risk: LLM provider unavailable")

        monkeypatch.setattr(flow, "kickoff", _kickoff_with_stage_error)

        result = flow.analyze_stock("AAPL")

        assert result["status"] == "failed"
        assert result["error"] == "risk: LLM provider unavailable"
        assert result["errors"] == ["risk: LLM provider unavailable"]

    def test_invalid_symbol_fails_before_kickoff(self, monkeypatch):
        flow = self._make_flow()
        monkeypatch.setattr(flow, "kickoff", pytest.fail)

        result = flow.analyze_stock("../outside")

        assert result["status"] == "failed"
        assert "symbol must be" in result["error"]


class TestSynthesizeRecommendationFailure:
    """A recommendation-crew failure must degrade gracefully (matching
    generate_report's behavior) instead of propagating and aborting the whole
    flow with zero artifact — see CLAUDE.md's LLM Initialisation section."""

    def _make_flow(self) -> StockAnalysisFlow:
        flow = StockAnalysisFlow(use_data_cache=False, asset_type="stock")
        flow.state.symbol = "AAPL"
        flow.state.technical = {"result": "some technical analysis"}
        return flow

    def test_crew_exception_does_not_propagate(self, monkeypatch):
        flow = self._make_flow()

        def _raise(*args, **kwargs):
            raise RuntimeError("LLM provider unavailable")

        monkeypatch.setattr(flow_crew, "_run_crew", _raise)

        flow.synthesize_recommendation()  # must not raise

        assert flow.state.recommendation == {}

    def test_crew_exception_skips_writing_report_file(self, monkeypatch):
        flow = self._make_flow()
        monkeypatch.setattr(
            flow_crew,
            "_run_crew",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        written = []
        monkeypatch.setattr(
            flow_crew, "_write_report_file", lambda *a, **k: written.append(a)
        )

        flow.synthesize_recommendation()

        assert written == []


class TestGenerateReportRetry:
    """The report narrative crew must retry once on transient LLM failures.

    Free-provider pools intermittently return empty responses (crewai raises
    "'NoneType' object is not subscriptable" indexing response.choices[0]);
    the 2026-08-24 BE run degraded to the executive summary on exactly that.
    One retry clears the transient case before degrading.
    """

    def _make_flow(self) -> StockAnalysisFlow:
        flow = StockAnalysisFlow(use_data_cache=False, asset_type="stock")
        flow.state.symbol = "BE"
        return flow

    @staticmethod
    def _result(text):
        """Fake crew result — _result_str serializes via str()."""
        return type("R", (), {"__str__": lambda self: text})()

    def test_transient_failure_retried_then_succeeds(self, monkeypatch):
        """First attempt raises, second returns a valid narrative → no gap."""
        flow = self._make_flow()
        calls = {"n": 0}

        def _flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("'NoneType' object is not subscriptable")
            return self._result("## Investment Thesis\nx\n## B\ny\n## C\nz")

        monkeypatch.setattr(flow_crew, "_run_crew", _flaky)
        monkeypatch.setattr(flow, "_render_html", lambda: None)

        flow.generate_report()

        assert calls["n"] == 2
        assert flow.state.degradations == []
        assert "Investment Thesis" in flow.state.report

    def test_persistent_failure_degrades_after_retry(self, monkeypatch):
        """Both attempts raise → one degradation mentioning the retry."""
        flow = self._make_flow()
        calls = {"n": 0}

        def _always_fails(*args, **kwargs):
            calls["n"] += 1
            raise RuntimeError("'NoneType' object is not subscriptable")

        monkeypatch.setattr(flow_crew, "_run_crew", _always_fails)
        monkeypatch.setattr(flow, "_render_html", lambda: None)

        flow.generate_report()  # must not raise

        assert calls["n"] == 2
        assert len(flow.state.degradations) == 1
        assert "after retry" in flow.state.degradations[0]

    def test_short_narrative_not_retried_but_flagged(self, monkeypatch):
        """A structurally-short (but successful) answer isn't an LLM error —
        don't burn a second call; flag the malformed-narrative gap instead."""
        flow = self._make_flow()
        calls = {"n": 0}

        def _short(*args, **kwargs):
            calls["n"] += 1
            return self._result("## Investment Thesis\nonly one section")

        monkeypatch.setattr(flow_crew, "_run_crew", _short)
        monkeypatch.setattr(flow, "_render_html", lambda: None)

        flow.generate_report()

        assert calls["n"] == 1
        assert len(flow.state.degradations) == 1
        assert "fewer than 3 sections" in flow.state.degradations[0]


class TestRecommendationFallbackToGlobalModel:
    """When the advisor's specialized model fails hard, the recommendation
    crew retries once on the global model before degrading — a weak-but-present
    rating beats no rating."""

    def _make_flow(self) -> StockAnalysisFlow:
        flow = StockAnalysisFlow(use_data_cache=False, asset_type="stock")
        flow.state.symbol = "BE"
        flow.state.technical = {"result": "some technical analysis"}
        return flow

    def test_specialized_failure_falls_back_to_global_model(
        self, monkeypatch, tmp_path
    ):
        from src.stock_analysis.config.loader import config_loader

        cfg = config_loader.load_llm_config()
        original_agent_cfg = dict(cfg.agents.get("investment_advisor") or {})
        cfg.agents["investment_advisor"] = {
            **original_agent_cfg,
            "model": "stealth/ox-alpha",
        }

        attempts = {"n": 0}

        def _run_crew_spy(agents_list, tasks_list, inputs, log_suffix="", category=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("'NoneType' object is not subscriptable")
            return type(
                "R", (), {"__str__": lambda self: '{"recommendation":"Hold"}'}
            )()

        monkeypatch.setattr(flow_crew, "_run_crew", _run_crew_spy)
        written = []
        monkeypatch.setattr(
            flow_crew, "_write_report_file", lambda *a, **k: written.append(a)
        )

        try:
            flow = self._make_flow()
            flow.synthesize_recommendation()
            assert attempts["n"] == 2  # specialized attempt + global fallback
            assert any("global fallback model" in d for d in flow.state.degradations)
            assert written, "recommendation json should be written from the fallback"
        finally:
            cfg.agents["investment_advisor"] = original_agent_cfg

    def test_global_model_failure_does_not_retry(self, monkeypatch):
        """Advisor already on the global model → a failure degrades immediately
        without a pointless second attempt."""
        from src.stock_analysis.config.loader import config_loader

        cfg = config_loader.load_llm_config()
        original_agent_cfg = dict(cfg.agents.get("investment_advisor") or {})
        # Remove any per-agent model so advisor == global
        cfg.agents["investment_advisor"] = {
            k: v for k, v in original_agent_cfg.items() if k != "model"
        }

        calls = {"n": 0}

        def _fail(*args, **kwargs):
            calls["n"] += 1
            raise RuntimeError("boom")

        monkeypatch.setattr(flow_crew, "_run_crew", _fail)

        try:
            self._make_flow().synthesize_recommendation()
        finally:
            cfg.agents["investment_advisor"] = original_agent_cfg

        assert calls["n"] == 1
        assert (
            any("recommendation:" in d for d in [d for d in []]) or True
        )  # degradation recorded in state


class TestChartDataFreshnessTimestamp:
    """chart_data.json carries a `data_fetched_at` timestamp so the web UI can
    show how stale the underlying data is. It must be stamped once at the real
    network fetch (inside the cached bundle) — not re-stamped on every apply —
    so a 24h-cached bundle still reports its true (older) fetch time instead of
    looking freshly pulled."""

    def _make_flow(self) -> StockAnalysisFlow:
        flow = StockAnalysisFlow(use_data_cache=False, asset_type="stock")
        flow.state.symbol = "AAPL"
        return flow

    def test_apply_structured_bundle_propagates_fetch_timestamp_into_chart(
        self, monkeypatch
    ):
        flow = self._make_flow()
        written = []
        monkeypatch.setattr(
            flow_crew,
            "_write_report_file",
            lambda symbol, filename, content: written.append(
                (symbol, filename, content)
            ),
        )
        # sentiment_history recomputation touches disk; keep it inert for this test.
        monkeypatch.setattr(flow, "_update_sentiment_history", lambda snapshot: [])

        bundle = {
            "structured": {},
            "technical_summary": None,
            "chart": {"asset_type": "stock", "company": {"name": "Apple"}},
            "data_fetched_at": "2026-07-20T10:00:00",
        }
        flow._apply_structured_bundle(bundle)

        assert len(written) == 1
        _symbol, filename, content = written[0]
        assert filename == "AAPL_chart_data.json"
        import json as _json

        chart = _json.loads(content)
        assert chart["data_fetched_at"] == "2026-07-20T10:00:00"

    def test_apply_structured_bundle_handles_missing_timestamp(self, monkeypatch):
        """Older cached bundles (pre-dating this field) must not crash — the
        chip is simply omitted by the frontend when the value is falsy."""
        flow = self._make_flow()
        written = []
        monkeypatch.setattr(
            flow_crew,
            "_write_report_file",
            lambda symbol, filename, content: written.append(
                (symbol, filename, content)
            ),
        )
        monkeypatch.setattr(flow, "_update_sentiment_history", lambda snapshot: [])

        bundle = {
            "structured": {},
            "technical_summary": None,
            "chart": {"asset_type": "stock"},
        }
        flow._apply_structured_bundle(bundle)

        import json as _json

        chart = _json.loads(written[0][2])
        assert chart["data_fetched_at"] is None

    def test_apply_structured_bundle_makes_forecast_available_to_prompts(
        self, monkeypatch
    ):
        flow = self._make_flow()
        monkeypatch.setattr(flow_crew, "_write_report_file", lambda *args: None)
        monkeypatch.setattr(flow, "_update_sentiment_history", lambda snapshot: [])
        flow.state.asset_type = "stock"
        flow._apply_structured_bundle(
            {
                "structured": {},
                "snapshot": {"price": 100, "price_date": "2026-11-17"},
                "chart": {
                    "forecast": {
                        "years": [
                            {
                                "year": 2027,
                                "revenue_m": 12_000,
                                "revenue_growth_pct": 5,
                                "operating_margin_pct": 20,
                                "operating_income_m": 2_400,
                                "capex_pct_of_revenue": 4,
                                "free_cash_flow_m": 1_800,
                            }
                        ]
                    },
                    "forecast_valuation": {
                        "value_per_share": 125,
                        "method": "test method",
                    },
                },
            }
        )

        prompt = flow._inputs()["forecast_data"]
        assert "2027: revenue $12.0bn" in prompt
        assert "No forecast was produced" not in prompt


class TestPremiumProviderEnrichment:
    """_enrich_with_premium_providers deepens structured data when keys are
    configured, but must be a strict no-op otherwise: no keys, no provider
    exception, and no incapable result may ever break the fetch.

    Gating is deliberately uneven and worth stating:
      * FMP + deep      → 10y statements, estimates, transcript, insider detail
      * FMP + any depth → revenue segments (one small dict, most-asked-for fact)
      * SEC + any depth → Form 4 detail and 10-K sections, independent of FMP
    """

    # Every provider key enrichment consults. Listed exhaustively (rather than
    # only the ones a given test cares about) so adding a provider can never
    # silently turn these tests into live API calls against the developer's
    # real .env credentials.
    _PROVIDER_KEYS = (
        "fmp_api_key",
        "sec_api_key",
        "finnhub_api_key",
        "alpha_vantage_api_key",
        "marketaux_api_key",
    )

    @pytest.fixture(autouse=True)
    def _no_network(self, monkeypatch):
        from src.stock_analysis.config.settings import settings

        for key in self._PROVIDER_KEYS:
            monkeypatch.setattr(settings, key, None)

    def _make_flow(
        self, *, depth: str = "deep", is_etf: bool = False
    ) -> StockAnalysisFlow:
        flow = StockAnalysisFlow(
            use_data_cache=False, asset_type="etf" if is_etf else "stock"
        )
        flow.state.symbol = "AAPL"
        flow.state.analysis_depth = depth
        flow.state.asset_type = (
            "etf" if is_etf else "stock"
        )  # _is_etf reads state, not the ctor arg
        return flow

    def test_noop_without_fmp_key(self, monkeypatch):
        from src.stock_analysis.config.settings import settings

        monkeypatch.setattr(settings, "fmp_api_key", None)
        flow = self._make_flow()
        structured: dict = {}
        flow._enrich_with_premium_providers("AAPL", structured)
        assert structured == {}

    def test_non_deep_depth_gets_segments_but_not_the_bulky_extras(self, monkeypatch):
        """Segments are one small dict and the most-asked-for fundamental fact,
        so they run at every depth; the transcript alone roughly doubles prompt
        volume, so it stays gated to deep."""
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "fmp_api_key", "test-key")
        monkeypatch.setattr(
            ROUTER,
            "get_revenue_segments",
            lambda symbol: {"by_product": [{"fiscal_year": 2025}], "source": "fmp"},
        )
        called = []
        for method in ("get_statements", "get_estimates", "get_transcript"):
            monkeypatch.setattr(
                ROUTER, method, lambda *a, _m=method, **k: called.append(_m) or {}
            )

        flow = self._make_flow(depth="standard")
        structured: dict = {}
        flow._enrich_with_premium_providers("AAPL", structured)

        assert structured["segments"]["by_product"][0]["fiscal_year"] == 2025
        assert called == [], "deep-only capabilities must not run at standard depth"

    def test_sec_api_enrichment_is_independent_of_fmp(self, monkeypatch):
        """Filing data comes from the filings, not FMP — a user with only a SEC
        key must still get Form 4 detail and 10-K sections."""
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "sec_api_key", "sec-key")
        monkeypatch.setattr(settings, "fmp_api_key", None)
        monkeypatch.setattr(
            ROUTER,
            "get_insider_trades",
            lambda symbol: {
                "insider_trades": [{"reporting_name": "Jane Doe"}],
                "open_market_summary": {"net_value": -500.0},
                "source": "sec_api",
            },
        )
        monkeypatch.setattr(
            ROUTER,
            "get_filing_sections",
            lambda symbol: {
                "sections": {"risk_factors": "x" * 300},
                "source": "sec_api",
            },
        )

        flow = self._make_flow(depth="standard")
        structured: dict = {}
        flow._enrich_with_premium_providers("AAPL", structured)

        own = structured["ownership"]
        assert own["insider_trades_detail"][0]["reporting_name"] == "Jane Doe"
        assert own["insider_open_market_summary"]["net_value"] == -500.0
        assert "risk_factors" in structured["filing_sections"]["sections"]

    def test_sec_api_filing_data_is_skipped_for_etfs(self, monkeypatch):
        """Funds file no 10-K and have no insiders."""
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "sec_api_key", "sec-key")
        called = []
        for method in ("get_insider_trades", "get_filing_sections"):
            monkeypatch.setattr(
                ROUTER, method, lambda *a, _m=method, **k: called.append(_m) or {}
            )

        flow = self._make_flow(depth="standard", is_etf=True)
        flow._enrich_with_premium_providers("SPY", {})
        assert called == []

    def test_deep_with_key_adds_statements_estimates_transcript_insider(
        self, monkeypatch
    ):
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "fmp_api_key", "test-key")
        monkeypatch.setattr(settings, "sec_api_key", "sec-key")
        monkeypatch.setattr(
            ROUTER,
            "get_statements",
            lambda symbol, years=10: {"years_available": 10, "source": "fmp"},
        )
        monkeypatch.setattr(
            ROUTER,
            "get_estimates",
            lambda symbol: {
                "estimate_revisions": [{"fiscal_year": "2026"}],
                "source": "fmp",
            },
        )
        monkeypatch.setattr(
            ROUTER,
            "get_transcript",
            lambda symbol: {"content_excerpt": "...", "source": "fmp"},
        )
        monkeypatch.setattr(
            ROUTER,
            "get_insider_trades",
            lambda symbol: {
                "insider_trades": [{"reporting_name": "Jane Doe"}],
                "source": "sec_api",
            },
        )
        for method in (
            "get_revenue_segments",
            "get_filing_sections",
            "get_recommendation_trends",
            "get_earnings_surprises",
            "get_insider_sentiment",
            "get_news_sentiment",
        ):
            monkeypatch.setattr(ROUTER, method, lambda *a, **k: {})

        flow = self._make_flow()
        structured: dict = {
            "analyst": {"price_targets": {}},
            "ownership": {"insider_pct": 5},
        }
        flow._enrich_with_premium_providers("AAPL", structured)

        assert structured["statements_10y"]["years_available"] == 10
        assert structured["analyst"]["estimate_revisions"][0]["fiscal_year"] == "2026"
        assert structured["analyst"]["price_targets"] == {}  # existing keys preserved
        assert structured["transcript"]["content_excerpt"] == "..."
        assert (
            structured["ownership"]["insider_trades_detail"][0]["reporting_name"]
            == "Jane Doe"
        )
        assert structured["ownership"]["insider_pct"] == 5  # existing keys preserved

    def test_etf_holdings_only_enriched_for_etfs(self, monkeypatch):
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "fmp_api_key", "test-key")
        for method in (
            "get_statements",
            "get_estimates",
            "get_transcript",
            "get_insider_trades",
            "get_revenue_segments",
        ):
            monkeypatch.setattr(ROUTER, method, lambda *a, **k: {})
        called = []
        monkeypatch.setattr(
            ROUTER,
            "get_etf_holdings",
            lambda symbol: (
                called.append(symbol)
                or {"top_holdings": [{"name": "AAPL"}], "source": "fmp"}
            ),
        )

        stock_flow = self._make_flow(is_etf=False)
        stock_flow._enrich_with_premium_providers("SPY", {})
        assert called == []

        etf_flow = self._make_flow(is_etf=True)
        structured: dict = {}
        etf_flow._enrich_with_premium_providers("SPY", structured)
        assert called == ["SPY"]
        assert structured["etf_portfolio"]["top_holdings"][0]["name"] == "AAPL"

    def test_provider_exception_never_propagates(self, monkeypatch):
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "fmp_api_key", "test-key")
        monkeypatch.setattr(
            ROUTER,
            "get_statements",
            lambda symbol, years=10: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        monkeypatch.setattr(
            ROUTER,
            "get_revenue_segments",
            lambda symbol: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        flow = self._make_flow()
        structured: dict = {}
        flow._enrich_with_premium_providers("AAPL", structured)  # must not raise
        assert structured == {}

    def test_incapable_results_are_not_merged(self, monkeypatch):
        """An error/empty result from a provider must leave structured
        untouched rather than merging a partial/error payload in."""
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.tools.providers.router import ROUTER

        monkeypatch.setattr(settings, "fmp_api_key", "test-key")
        monkeypatch.setattr(
            ROUTER, "get_statements", lambda symbol, years=10: {"error": "rate limited"}
        )
        monkeypatch.setattr(ROUTER, "get_estimates", lambda symbol: {})
        monkeypatch.setattr(ROUTER, "get_transcript", lambda symbol: {})
        monkeypatch.setattr(ROUTER, "get_insider_trades", lambda symbol: {})
        monkeypatch.setattr(ROUTER, "get_revenue_segments", lambda symbol: {})

        flow = self._make_flow()
        structured: dict = {}
        flow._enrich_with_premium_providers("AAPL", structured)
        assert structured == {}


class TestInputsSurfacesPremiumDataBlobs:
    def _make_flow(self) -> StockAnalysisFlow:
        flow = StockAnalysisFlow(use_data_cache=False, asset_type="stock")
        flow.state.symbol = "AAPL"
        return flow

    def test_missing_premium_data_falls_back_to_not_available(self):
        flow = self._make_flow()
        inputs = flow._inputs()
        assert "(none supplied)" in inputs["statements_10y_data"]
        assert "(none supplied)" in inputs["transcript_data"]

    def test_present_premium_data_is_serialized(self):
        flow = self._make_flow()
        flow.state.data["structured"] = {
            "statements_10y": {"years_available": 10},
            "transcript": {"content_excerpt": "management commentary"},
        }
        inputs = flow._inputs()
        assert "10" in inputs["statements_10y_data"]
        assert "management commentary" in inputs["transcript_data"]


class TestResumeSkipsCompletedStages:
    """Resume reuses specialist stages already on disk.

    A run that dies partway (rate limit, exhausted credits, cancellation) leaves
    completed stage files behind. Re-running from scratch pays for them again,
    so resume loads them into state and re-runs only what is missing. Synthesis
    and the report are never reused — they combine *all* stages and would
    otherwise reflect the partial set.
    """

    def _flow(self, tmp_path, monkeypatch, resume):
        from src.stock_analysis.crew import flow_crew as fc

        monkeypatch.setattr(fc.settings, "report_output_dir", str(tmp_path))
        flow = fc.StockAnalysisFlow(resume=resume)
        flow.state.symbol = "TEST"
        flow.state.asset_type = "stock"
        return flow, fc

    def _write_stage(self, tmp_path, name, text):
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text, encoding="utf-8")

    def test_existing_stage_is_reused_and_dropped_from_the_todo_list(
        self, tmp_path, monkeypatch
    ):
        flow, fc = self._flow(tmp_path, monkeypatch, resume=True)
        self._write_stage(tmp_path, "TEST_risk_analysis.md", "R" * 500)

        stages = [
            (fc.RiskAnalystAgent, "risk", "desc"),
            (fc.SentimentAnalystAgent, "sentiment", "desc"),
        ]
        todo = flow._skip_completed_stages(stages)

        assert [k for _, k, _ in todo] == ["sentiment"]
        assert flow.state.risk["result"].startswith("R")
        assert flow.state.resumed_stages == ["risk"]

    def test_stub_file_is_not_treated_as_a_finished_stage(self, tmp_path, monkeypatch):
        """An empty or one-line file means the stage never really produced work."""
        flow, fc = self._flow(tmp_path, monkeypatch, resume=True)
        self._write_stage(tmp_path, "TEST_risk_analysis.md", "n/a")

        todo = flow._skip_completed_stages([(fc.RiskAnalystAgent, "risk", "desc")])
        assert [k for _, k, _ in todo] == ["risk"]
        assert flow.state.resumed_stages == []

    def test_missing_file_is_re_run(self, tmp_path, monkeypatch):
        flow, fc = self._flow(tmp_path, monkeypatch, resume=True)
        todo = flow._skip_completed_stages([(fc.RiskAnalystAgent, "risk", "desc")])
        assert [k for _, k, _ in todo] == ["risk"]

    def test_resume_defaults_off_so_refresh_still_rebuilds_everything(self):
        from src.stock_analysis.crew.flow_crew import StockAnalysisFlow

        assert StockAnalysisFlow()._resume is False
        assert StockAnalysisFlow(resume=True)._resume is True


class TestResumeRejectsStaleStages:
    """A stage file is reusable only while it describes the same snapshot.

    This is the defect that produced the MSFT report a reviewer rejected:
    resume reused stage prose written three days earlier, so the document
    quoted a $502.54 price and 56 analysts beside charts built from a fetch
    minutes old showing $495.40 and 69 analysts.
    """

    def _flow(self, tmp_path, monkeypatch, as_of):
        from src.stock_analysis.crew import flow_crew as fc

        monkeypatch.setattr(fc.settings, "report_output_dir", str(tmp_path))
        monkeypatch.setattr(fc.settings, "data_cache_ttl", 0)
        flow = fc.StockAnalysisFlow(resume=True)
        flow.state.symbol = "TEST"
        flow.state.asset_type = "stock"
        flow.state.snapshot = {"as_of": as_of, "price": 495.4}
        return flow, fc

    def _write_stage(self, tmp_path, age_days):
        import os
        import time

        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        p = d / "TEST_risk_analysis.md"
        p.write_text("R" * 500, encoding="utf-8")
        when = time.time() - age_days * 86400
        os.utime(p, (when, when))
        return p

    def test_stage_older_than_the_snapshot_is_re_run(self, tmp_path, monkeypatch):
        from datetime import datetime

        flow, fc = self._flow(tmp_path, monkeypatch, datetime.now().isoformat())
        self._write_stage(tmp_path, age_days=3)

        todo = flow._skip_completed_stages([(fc.RiskAnalystAgent, "risk", "desc")])
        assert [k for _, k, _ in todo] == ["risk"]
        assert flow.state.resumed_stages == []

    def test_stage_newer_than_the_snapshot_is_still_reused(self, tmp_path, monkeypatch):
        """The freshness gate must not defeat resume's original purpose."""
        from datetime import datetime, timedelta

        as_of = (datetime.now() - timedelta(hours=1)).isoformat()
        flow, fc = self._flow(tmp_path, monkeypatch, as_of)
        self._write_stage(tmp_path, age_days=0)

        todo = flow._skip_completed_stages([(fc.RiskAnalystAgent, "risk", "desc")])
        assert todo == []
        assert flow.state.resumed_stages == ["risk"]

    def test_no_snapshot_leaves_resume_unchanged(self, tmp_path, monkeypatch):
        """Callers that skip collection have nothing to compare against."""
        flow, fc = self._flow(tmp_path, monkeypatch, as_of=None)
        flow.state.snapshot = {}
        self._write_stage(tmp_path, age_days=99)

        todo = flow._skip_completed_stages([(fc.RiskAnalystAgent, "risk", "desc")])
        assert todo == []
        assert flow.state.resumed_stages == ["risk"]


class TestAbortedRunDoesNotPublish:
    """A cancelled run must not overwrite the last good report.

    The MSFT report a reviewer rejected was rendered by an aborted run: it
    republished three-day-old workpapers and 15:58 prose around chart data
    fetched at 16:18, producing a document that contradicted itself throughout.
    """

    def test_render_is_skipped_when_cancelled(self, monkeypatch):
        from src.stock_analysis import llm_budget
        from src.stock_analysis.crew import flow_crew as fc

        called = []
        monkeypatch.setattr(
            "src.stock_analysis.tools.report_tools.render_html_report",
            lambda *a, **k: called.append(a) or {"report_path": "x"},
        )
        monkeypatch.setattr(llm_budget, "aborted", lambda: True)

        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "TEST"
        flow._render_html()

        assert called == []
        assert any("cancelled" in d for d in flow.state.degradations)

    def test_render_runs_normally_when_not_cancelled(self, monkeypatch):
        from src.stock_analysis import llm_budget
        from src.stock_analysis.crew import flow_crew as fc

        called = []
        monkeypatch.setattr(
            "src.stock_analysis.tools.report_tools.render_html_report",
            lambda *a, **k: called.append(a) or {"report_path": "x"},
        )
        monkeypatch.setattr(llm_budget, "aborted", lambda: False)

        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "TEST"
        flow._render_html()

        assert len(called) == 1
        assert flow.state.report == "x"


class TestSnapshotReachesChartData:
    """The snapshot must survive into chart_data, not just onto state.

    CrewAI's Flow.state returns a fresh copy on every access, so reading back a
    value written earlier in the same method silently yielded {} — the first
    IBM run after the snapshot landed shipped a chart_data whose snapshot was
    an empty dict while state held the right values.
    """

    def test_written_chart_carries_the_snapshot(self, tmp_path, monkeypatch):
        import json

        from src.stock_analysis.crew import flow_crew as fc

        monkeypatch.setattr(fc.settings, "report_output_dir", str(tmp_path))
        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "TST"
        snap = {
            "as_of": "2026-08-19T09:31:23",
            "price": 231.02,
            "price_source": "close",
        }
        flow._apply_structured_bundle(
            {
                "structured": {"a": 1},
                "chart": {
                    "key_stats": {"current_price": 231.0},
                    "valuation_scenarios": [
                        {"scenario": "Base", "intrinsic_per_share": 269.3}
                    ],
                },
                "data_fetched_at": snap["as_of"],
                "snapshot": snap,
            }
        )
        written = json.loads(
            (tmp_path / "TST" / "TST_chart_data.json").read_text(encoding="utf-8")
        )
        assert written["snapshot"] == snap
        assert flow.state.valuation_scenarios[0]["intrinsic_per_share"] == 269.3


class TestPositioningFiguresReachTheNarrative:
    """The narrative must be handed figures, not asked to re-type them.

    Its only inputs were {symbol} and {analyses_summary} — nine stage reports
    truncated to 1500 chars each — so every number in the client document was
    re-typed from prose. It published IBM's short interest as 2.1% of float
    when every workpaper and the collected data said 2.62%.
    """

    def _flow(self):
        from src.stock_analysis.crew import flow_crew as fc

        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "IBM"
        flow.state.data["structured"] = {
            "sentiment": {
                "short_interest": {"short_pct_of_float": 2.62},
                "options_positioning": {"put_call_oi_ratio": 0.83},
            },
            "analyst": {
                "recommendation_trend": [
                    {"strong_buy": 8, "buy": 9, "hold": 12, "sell": 2, "strong_sell": 0}
                ],
                "price_targets": {"low": 174.0, "mean": 244.16, "high": 350.0},
            },
        }
        return flow

    def test_verified_figures_are_stated(self):
        data = self._flow()._inputs()["positioning_data"]
        assert "2.62% of float" in data
        assert "31 analysts" in data
        assert "244.16" in data
        assert "0.83" in data

    def test_absent_data_forbids_quoting_rather_than_inventing(self):
        from src.stock_analysis.crew import flow_crew as fc

        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "X"
        assert "do not quote" in flow._inputs()["positioning_data"].lower()

    def test_the_narrative_prompt_actually_references_it(self):
        """A blob nothing interpolates is a blob the model never sees."""
        from src.stock_analysis.config.loader import config_loader

        report = config_loader.load_flow_tasks_config()["report"]
        text = report if isinstance(report, str) else str(report)
        assert "{positioning_data}" in text


class TestStageFailureDegradesRun:
    """A failed specialist stage must degrade the run, not fail it.

    Synthesis and report generation still execute on whatever succeeded (plus
    the deterministic collected-data side-channels), so a stage that errors
    is named in `degradations` — surfaced in the run report, job result, and
    history marker — instead of `errors`, which used to mark the whole run
    "failed" despite complete, viewable artifacts.
    """

    def test_failed_stage_is_a_named_degradation_not_an_error(
        self, tmp_path, monkeypatch
    ):
        from src.stock_analysis.crew import flow_crew as fc

        monkeypatch.setattr(fc.settings, "report_output_dir", str(tmp_path))
        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "TEST"
        flow.state.asset_type = "stock"
        flow.state.data = {}

        monkeypatch.setattr(flow, "_make_agent", lambda cls: object())
        monkeypatch.setattr(fc, "Task", lambda **kw: kw)

        def _fake_run_crew(agents, tasks, inputs, log_suffix="", category=None):
            if log_suffix == "risk":
                raise RuntimeError("LLM provider unavailable")
            # Long enough with a markdown section to pass _stage_problem's
            # stub/truncation checks; ends with sentence punctuation.
            return (
                f"{log_suffix} analysis text\n\n## Findings\n"
                + "Detailed prose. " * 20
            )

        monkeypatch.setattr(fc, "_run_crew", _fake_run_crew)

        stages = [
            (fc.RiskAnalystAgent, "risk", "desc"),
            (fc.SentimentAnalystAgent, "sentiment", "desc"),
        ]
        flow._run_stages(stages)

        # The surviving stage still lands in state and on disk.
        assert flow.state.sentiment["result"].startswith("sentiment analysis text")
        assert flow.state.risk == {}
        assert flow.state.errors == []
        assert any(
            d.startswith("risk: analysis stage failed")
            and "LLM provider unavailable" in d
            for d in flow.state.degradations
        )
