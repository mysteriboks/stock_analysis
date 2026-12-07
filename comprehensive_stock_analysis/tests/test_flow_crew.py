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
        assert "Not available" in inputs["statements_10y_data"]
        assert "Not available" in inputs["transcript_data"]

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


class TestResumeReusesGatheredAndSynthesizedData:
    """Resume reuses data collection, recommendation, and report when valid."""

    def _flow(self, tmp_path, monkeypatch, resume=True):
        from src.stock_analysis.crew import flow_crew as fc

        monkeypatch.setattr(fc.settings, "report_output_dir", str(tmp_path))
        monkeypatch.setattr(fc.settings, "data_cache_ttl", 86400)
        flow = fc.StockAnalysisFlow(resume=resume)
        flow.state.symbol = "TEST"
        flow.state.asset_type = "stock"
        return flow, fc

    def test_collect_data_reuses_saved_raw_data_and_keeps_structured(
        self, tmp_path, monkeypatch
    ):
        from datetime import datetime

        flow, fc = self._flow(tmp_path, monkeypatch, resume=True)
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / "TEST_data.json").write_text(
            "{" + '"business":"ok",' * 20 + '"x":1}', encoding="utf-8"
        )

        def _fake_fetch_structured():
            flow.state.snapshot = {"as_of": datetime.now().isoformat(), "price": 100.0}
            data = dict(flow.state.data or {})
            data["structured"] = {"financials": {"rev": 10}}
            flow.state.data = data

        crew_calls = []
        monkeypatch.setattr(flow, "_fetch_structured", _fake_fetch_structured)
        monkeypatch.setattr(
            fc, "_run_crew", lambda *a, **k: crew_calls.append(1) or "new"
        )

        flow.collect_data()

        assert crew_calls == []
        assert "collect_data" in flow.state.resumed_stages
        assert flow.state.data["structured"] == {"financials": {"rev": 10}}
        assert '"business":"ok"' in flow.state.data["raw"]

    def test_collect_data_reuses_cache_when_use_data_cache_true(
        self, tmp_path, monkeypatch
    ):
        from datetime import datetime

        flow, fc = self._flow(tmp_path, monkeypatch, resume=False)
        flow._use_data_cache = True
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / "TEST_data.json").write_text(
            "{" + '"cached_field":"ok",' * 20 + '"x":1}', encoding="utf-8"
        )

        def _fake_fetch_structured():
            flow.state.snapshot = {"as_of": datetime.now().isoformat(), "price": 100.0}
            data = dict(flow.state.data or {})
            data["structured"] = {"financials": {"rev": 10}}
            flow.state.data = data

        crew_calls = []
        monkeypatch.setattr(flow, "_fetch_structured", _fake_fetch_structured)
        monkeypatch.setattr(flow, "_make_agent", lambda *a, **k: object())
        monkeypatch.setattr(fc, "Task", lambda **k: k)
        monkeypatch.setattr(
            fc, "_run_crew", lambda *a, **k: crew_calls.append(1) or '{"fresh": true}'
        )

        # With use_data_cache=True, fresh TEST_data.json skips DataCollectorAgent
        flow.collect_data()
        assert crew_calls == []
        assert flow.state.resumed_stages == []
        assert '"cached_field":"ok"' in flow.state.data["raw"]

        # With use_data_cache=False (Refresh), DataCollectorAgent runs fresh
        flow._use_data_cache = False
        flow.collect_data()
        assert len(crew_calls) == 1
        assert flow.state.data["raw"] == '{"fresh": true}'

    def test_data_collector_excludes_redundant_heavy_tools(self):
        from src.stock_analysis.agents.data_collector_agent import DataCollectorAgent
        from src.stock_analysis.tools.free_data_collection import (
            ParallelDataCollectionTool,
            YahooFinanceTool,
        )

        tools = DataCollectorAgent()._get_tools()
        assert not any(
            isinstance(t, (ParallelDataCollectionTool, YahooFinanceTool)) for t in tools
        )

    def test_synthesize_recommendation_reuses_when_no_upstream_stage_ran(
        self, tmp_path, monkeypatch
    ):
        import json

        flow, fc = self._flow(tmp_path, monkeypatch, resume=True)
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        rec_json = json.dumps({"recommendation": "BUY", "confidence": 0.8})
        (d / "TEST_investment_recommendation.json").write_text(
            rec_json, encoding="utf-8"
        )

        crew_calls = []
        monkeypatch.setattr(flow, "_make_agent", lambda *a, **k: object())
        monkeypatch.setattr(
            fc, "_run_crew", lambda *a, **k: crew_calls.append(1) or rec_json
        )

        flow.synthesize_recommendation()
        assert crew_calls == []
        assert "recommendation" in flow.state.resumed_stages
        assert (
            json.loads(flow.state.recommendation["result"])["recommendation"] == "BUY"
        )

        # If a specialist stage ran fresh, recommendation must re-synthesize.
        flow2, fc2 = self._flow(tmp_path, monkeypatch, resume=True)
        flow2._ran_stages.add("ownership")
        monkeypatch.setattr(flow2, "_make_agent", lambda *a, **k: object())
        monkeypatch.setattr(fc2, "Task", lambda **k: k)
        monkeypatch.setattr(
            fc2,
            "_run_crew",
            lambda *a, **k: crew_calls.append(1)
            or json.dumps({"recommendation": "HOLD"}),
        )
        flow2.synthesize_recommendation()
        assert len(crew_calls) == 1
        assert "recommendation" in flow2._ran_stages

    def test_generate_report_reuses_valid_narrative_unless_upstream_ran(
        self, tmp_path, monkeypatch
    ):
        flow, fc = self._flow(tmp_path, monkeypatch, resume=True)
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        md = (
            "## Thesis\nText\n\n## Financials\nMore text\n\n## Valuation\nFinal text "
            + ("x" * 200)
        )
        (d / "TEST_comprehensive_report.md").write_text(md, encoding="utf-8")

        crew_calls = []
        render_calls = []
        monkeypatch.setattr(flow, "_make_agent", lambda *a, **k: object())
        monkeypatch.setattr(fc, "Task", lambda **k: k)
        monkeypatch.setattr(flow, "_review_and_fix_report", lambda n: n)
        monkeypatch.setattr(flow, "_render_html", lambda: render_calls.append(1))
        monkeypatch.setattr(fc, "_run_crew", lambda *a, **k: crew_calls.append(1) or md)

        flow.generate_report()
        assert crew_calls == []
        assert len(render_calls) == 1
        assert "report" in flow.state.resumed_stages

        # If recommendation ran fresh, report narrative must re-run too.
        flow._ran_stages.add("recommendation")
        flow.generate_report()
        assert len(crew_calls) == 1
        assert len(render_calls) == 2


class TestReportSelfReview:
    """Verify pre-finalization ReportReviewerAgent integration and safety guards."""

    def _flow(self, tmp_path, monkeypatch):
        from src.stock_analysis.crew import flow_crew as fc

        monkeypatch.setattr(fc.settings, "report_output_dir", str(tmp_path))
        flow = fc.StockAnalysisFlow()
        flow.state.symbol = "TEST"
        flow.state.asset_type = "stock"
        return flow, fc

    def _draft(self) -> str:
        return (
            "## Investment Thesis\nInitial thesis text.\n\n"
            "## Business Overview\nBusiness details "
            + ("x" * 200)
            + "\n\n## Valuation & Recommendation\nClosing valuation."
        )

    def test_passing_review_preserves_draft_and_writes_audit(
        self, tmp_path, monkeypatch
    ):
        import json

        from src.stock_analysis.models.stock_data import ReportReviewResult

        flow, fc = self._flow(tmp_path, monkeypatch)
        draft = self._draft()

        class _FakeResult:
            pydantic = ReportReviewResult(
                passed=True, issues_found=[], fixes_applied=[], revised_report=None
            )

        monkeypatch.setattr(flow, "_make_agent", lambda *a, **k: object())
        monkeypatch.setattr(fc, "Task", lambda **k: k)
        monkeypatch.setattr(fc, "_run_crew", lambda *a, **k: _FakeResult())

        out = flow._review_and_fix_report(draft)
        assert out == draft
        audit = json.loads((tmp_path / "TEST" / "TEST_self_review.json").read_text())
        assert audit["passed"] is True
        assert audit["revised_applied"] is False

    def test_failing_review_applies_fixes_before_saving_and_rendering(
        self, tmp_path, monkeypatch
    ):
        import json

        from src.stock_analysis.models.stock_data import ReportReviewResult

        flow, fc = self._flow(tmp_path, monkeypatch)
        draft = self._draft()
        fixed = draft.replace("Initial thesis text.", "Verified fixed thesis text.")

        class _FakeGenResult:
            pydantic = None

            def __str__(self):
                return draft

        class _FakeRevResult:
            pydantic = ReportReviewResult(
                passed=False,
                issues_found=["Price typo"],
                fixes_applied=["Corrected thesis wording"],
                revised_report=fixed,
            )

        seen_agents = []

        def _fake_make_agent(cls):
            seen_agents.append(cls)
            return object()

        call_idx = [0]

        def _fake_run_crew(*a, **k):
            call_idx[0] += 1
            return _FakeGenResult() if call_idx[0] == 1 else _FakeRevResult()

        rendered = []
        monkeypatch.setattr(flow, "_make_agent", _fake_make_agent)
        monkeypatch.setattr(fc, "Task", lambda **k: k)
        monkeypatch.setattr(fc, "_run_crew", _fake_run_crew)
        monkeypatch.setattr(flow, "_render_html", lambda: rendered.append(1))

        flow.generate_report()

        assert seen_agents == [fc.ReportGeneratorAgent, fc.ReportReviewerAgent]
        assert len(rendered) == 1
        saved = (tmp_path / "TEST" / "TEST_comprehensive_report.md").read_text(
            encoding="utf-8"
        )
        assert "Verified fixed thesis text." in saved
        audit = json.loads((tmp_path / "TEST" / "TEST_self_review.json").read_text())
        assert audit["passed"] is False
        assert audit["revised_applied"] is True
        assert audit["fixes_applied"] == ["Corrected thesis wording"]

    def test_truncated_revision_or_exception_keeps_original_draft(
        self, tmp_path, monkeypatch
    ):
        from src.stock_analysis.models.stock_data import ReportReviewResult

        flow, fc = self._flow(tmp_path, monkeypatch)
        draft = self._draft()

        class _BadRevResult:
            pydantic = ReportReviewResult(
                passed=False,
                issues_found=["bad"],
                fixes_applied=["attempted"],
                revised_report="## Investment Thesis\nToo short",
            )

        monkeypatch.setattr(flow, "_make_agent", lambda *a, **k: object())
        monkeypatch.setattr(fc, "Task", lambda **k: k)
        monkeypatch.setattr(fc, "_run_crew", lambda *a, **k: _BadRevResult())

        assert flow._review_and_fix_report(draft) == draft

        monkeypatch.setattr(
            fc,
            "_run_crew",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("reviewer error")),
        )
        assert flow._review_and_fix_report(draft) == draft
