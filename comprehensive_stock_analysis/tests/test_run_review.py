"""Post-run display-contract review, and the derived YTD it sits alongside.

Context: an OpenAI structured-output rejection made the recommendation crew
fail on every run, so no <SYM>_investment_recommendation.json was written and
history tiles quietly lost their rating badge, target price and accent border.
Nothing surfaced it. These tests pin the checks that now would.
"""

import json

import pytest

from stock_analysis.web import run_review
from stock_analysis.web.reports_index import _ytd_return


@pytest.fixture
def report(tmp_path, monkeypatch):
    """A symbol whose artifacts live under a tmp reports root."""
    from stock_analysis.config import settings as settings_mod

    monkeypatch.setattr(settings_mod.settings, "report_output_dir", str(tmp_path))

    def _write(symbol="TEST", *, html=True, chart=None, rec=None):
        d = tmp_path / symbol
        (d / "html").mkdir(parents=True, exist_ok=True)
        if html:
            (d / "html" / f"{symbol}_report.html").write_text("x" * 5000)
        if chart is not None:
            (d / f"{symbol}_chart_data.json").write_text(json.dumps(chart))
        if rec is not None:
            (d / f"{symbol}_investment_recommendation.json").write_text(json.dumps(rec))
        return symbol

    return _write


GOOD_CHART = {
    "asset_type": "stock",
    "company": {"name": "Test Corp"},
    "key_stats": {"current_price": 100.0},
    "price_history": [{"date": "2025-01-02", "close": 90.0}],
}
GOOD_REC = {
    "recommendation": "BUY",
    "confidence": 0.8,
    "risk_level": "MEDIUM",
    "target_price": 120.0,
}


def _codes(result):
    return {i["code"] for i in result["issues"]}


class TestReviewPasses:
    def test_complete_run_is_clean(self, report):
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        result = run_review.review_run(sym)
        assert result["ok"] is True
        assert result["issues"] == []

    def test_numeric_strings_are_accepted(self, report):
        """Older files stored Decimal prices as JSON strings and the gallery
        coerces them with float() — flagging those would be crying wolf."""
        sym = report(chart=GOOD_CHART, rec={**GOOD_REC, "target_price": "120"})
        assert run_review.review_run(sym)["ok"] is True

    def test_absent_target_price_is_allowed(self, report):
        """The advisor may legitimately decline to set a target."""
        sym = report(chart=GOOD_CHART, rec={**GOOD_REC, "target_price": None})
        assert run_review.review_run(sym)["ok"] is True


class TestReviewCatchesRegressions:
    def test_missing_recommendation_is_an_error(self, report):
        """The exact regression that prompted this module."""
        sym = report(chart=GOOD_CHART, rec=None)
        result = run_review.review_run(sym)
        assert result["ok"] is False
        assert "recommendation_missing" in _codes(result)

    def test_prose_target_price_is_an_error(self, report):
        sym = report(
            chart=GOOD_CHART,
            rec={**GOOD_REC, "target_price": "115 (percentage-based target)"},
        )
        result = run_review.review_run(sym)
        assert result["ok"] is False
        assert "target_price_not_numeric" in _codes(result)

    def test_missing_html_is_an_error(self, report):
        sym = report(html=False, chart=GOOD_CHART, rec=GOOD_REC)
        assert "html_missing" in _codes(run_review.review_run(sym))

    def test_stub_html_is_a_warning(self, report, tmp_path):
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        (tmp_path / sym / "html" / f"{sym}_report.html").write_text("tiny")
        result = run_review.review_run(sym)
        assert "html_too_small" in _codes(result)
        assert result["ok"] is True, "a stub report is degraded, not fatal"

    def test_missing_chart_data_is_an_error(self, report):
        sym = report(chart=None, rec=GOOD_REC)
        assert "chart_data_missing" in _codes(run_review.review_run(sym))

    def test_non_numeric_current_price_is_an_error(self, report):
        chart = {**GOOD_CHART, "key_stats": {"current_price": "unavailable"}}
        sym = report(chart=chart, rec=GOOD_REC)
        assert "current_price_invalid" in _codes(run_review.review_run(sym))

    def test_empty_price_history_warns_only(self, report):
        chart = {**GOOD_CHART, "price_history": []}
        sym = report(chart=chart, rec=GOOD_REC)
        result = run_review.review_run(sym)
        assert "price_history_empty" in _codes(result)
        assert result["ok"] is True

    def test_out_of_range_confidence_warns(self, report):
        sym = report(chart=GOOD_CHART, rec={**GOOD_REC, "confidence": 87})
        assert "confidence_out_of_range" in _codes(run_review.review_run(sym))

    def test_unknown_recommendation_warns(self, report):
        sym = report(chart=GOOD_CHART, rec={**GOOD_REC, "recommendation": "ACCUMULATE"})
        result = run_review.review_run(sym)
        assert "recommendation_unrecognised" in _codes(result)
        assert result["ok"] is True

    def test_corrupt_json_reads_as_missing(self, report, tmp_path):
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        (tmp_path / sym / f"{sym}_investment_recommendation.json").write_text("{oops")
        assert "recommendation_missing" in _codes(run_review.review_run(sym))


class TestYtdReturn:
    def test_uses_last_close_of_prior_year_as_baseline(self):
        history = [
            {"date": "2025-12-31", "close": 100.0},
            {"date": "2026-06-30", "close": 110.0},
            {"date": "2026-08-11", "close": 120.0},
        ]
        assert _ytd_return(history) == pytest.approx(0.20)

    def test_falls_back_to_first_close_of_current_year(self):
        history = [
            {"date": "2026-01-05", "close": 50.0},
            {"date": "2026-08-11", "close": 75.0},
        ]
        assert _ytd_return(history) == pytest.approx(0.50)

    def test_negative_return(self):
        history = [
            {"date": "2025-12-30", "close": 200.0},
            {"date": "2026-08-11", "close": 150.0},
        ]
        assert _ytd_return(history) == pytest.approx(-0.25)

    def test_unsorted_input_is_handled(self):
        history = [
            {"date": "2026-08-11", "close": 120.0},
            {"date": "2025-12-31", "close": 100.0},
        ]
        assert _ytd_return(history) == pytest.approx(0.20)

    @pytest.mark.parametrize(
        "history",
        [
            None,
            [],
            [{"date": "2026-01-02", "close": 10.0}],  # single point
            [{"date": "2026-01-02", "close": 0}, {"date": "2026-08-01", "close": 5}],
            [{"close": 10.0}, {"close": 12.0}],  # no dates
            "not-a-list",
        ],
    )
    def test_unusable_input_returns_none(self, history):
        assert _ytd_return(history) is None

    def test_ignores_malformed_points(self):
        history = [
            {"date": "2025-12-31", "close": 100.0},
            "junk",
            {"date": "bad-date", "close": 5.0},
            {"date": "2026-08-11", "close": 110.0},
        ]
        assert _ytd_return(history) == pytest.approx(0.10)


class TestRecommendationSchemaIsOpenAiSafe:
    def test_no_lookaround_in_json_schema(self):
        """CrewAI hands this model to OpenAI as a structured-output schema, and
        OpenAI rejects regex lookaround. Decimal fields reintroduce it — this is
        the guard against that regression."""
        from stock_analysis.models.stock_data import InvestmentRecommendation

        schema = json.dumps(InvestmentRecommendation.model_json_schema())
        assert (
            "(?=" not in schema and "(?!" not in schema
        ), "lookaround in the schema will 400 the recommendation crew"


class TestDegradationsAreSurfaced:
    """A stage can fail, be worked around, and leave a *stale* artifact from an
    earlier run on disk — so the file checks alone would call it healthy. The
    flow's own degradation list is what closes that gap."""

    def test_degradations_become_issues(self, report):
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        result = run_review.review_run(
            sym, degradations=["recommendation: 400 invalid schema"]
        )
        assert "stage_degraded" in _codes(result)
        assert result["warning_count"] == 1

    def test_degradations_do_not_fail_an_otherwise_good_run(self, report):
        """Degraded but displayable — the report is still worth opening."""
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        result = run_review.review_run(sym, degradations=["html render: boom"])
        assert result["ok"] is True

    def test_no_degradations_is_clean(self, report):
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        assert run_review.review_run(sym, degradations=[])["issues"] == []

    def test_stale_artifact_plus_degradation_is_still_flagged(self, report):
        """The exact blind spot: a failed recommendation stage leaves last
        run's JSON in place, so every file check passes."""
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        assert run_review.review_run(sym)["issues"] == [], "file checks see nothing"
        flagged = run_review.review_run(sym, degradations=["recommendation: 400"])
        assert "stage_degraded" in _codes(flagged)


class TestFlowRecordsDegradations:
    def test_state_has_a_degradations_list(self):
        from stock_analysis.crew.flow_crew import StockAnalysisState

        assert StockAnalysisState().degradations == []

    def test_degradations_do_not_change_run_status(self):
        """Degrade-don't-fail is deliberate; visibility is the fix, not failing."""
        from stock_analysis.crew.flow_crew import StockAnalysisState

        state = StockAnalysisState()
        state.degradations.append("recommendation: boom")
        assert state.errors == [], "a degradation must not become a run error"


class TestPromptLeakDetection:
    """Instruction text must never reach the reader.

    A real MSFT report contained "The core reason is plain English: Microsoft
    owns…" — the model restating its brief ("the core reason in plain English")
    as prose. Every artifact existed and validated; the sentence was simply not
    English, which no structural check catches. This is the pass that does.
    """

    def _seed(self, tmp_path, monkeypatch, filename, text):
        from src.stock_analysis.config import settings as settings_mod

        monkeypatch.setattr(settings_mod.settings, "report_output_dir", str(tmp_path))
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / filename).write_text(text, encoding="utf-8")

    def _leaks(self, symbol="TEST"):
        from src.stock_analysis.web import run_review

        issues = []
        run_review._check_prompt_leaks(symbol, issues)
        return issues

    def test_catches_the_real_world_instruction_echo(self, tmp_path, monkeypatch):
        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_investment_recommendation.json",
            '{"reasoning": "The core reason is plain English: it owns the stack."}',
        )
        issues = self._leaks()
        assert issues and issues[0]["code"] == "instruction_echoed"

    def test_catches_uninterpolated_placeholder(self, tmp_path, monkeypatch):
        """A literal {financials_data} in output means interpolation failed."""
        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_fundamental_analysis.md",
            "Revenue trends are covered in {financials_data} for the period.",
        )
        issues = self._leaks()
        assert issues and issues[0]["code"] == "placeholder_uninterpolated"

    def test_catches_prompt_scaffolding(self, tmp_path, monkeypatch):
        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_risk_analysis.md",
            "RIGOR REQUIREMENTS:\n- Cite every claim.",
        )
        issues = self._leaks()
        assert issues and issues[0]["code"] == "prompt_scaffold_leaked"

    def test_clean_report_produces_no_findings(self, tmp_path, monkeypatch):
        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_fundamental_analysis.md",
            "Revenue was $130,497M in FY2025, up 11% year over year. "
            "In plain English, the business is compounding.",
        )
        assert self._leaks() == []

    def test_run_report_is_not_scanned(self, tmp_path, monkeypatch):
        """Operator output may quote prompt text freely."""
        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_run_report.md",
            "RIGOR REQUIREMENTS were not met by the sentiment stage.",
        )
        assert self._leaks() == []

    def test_leak_is_a_warning_not_an_error(self, tmp_path, monkeypatch):
        """The report is still displayable — this must not fail the run."""
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_investment_recommendation.json",
            '{"reasoning": "The core reason is plain English: x"}',
        )
        issues = []
        run_review._check_prompt_leaks("TEST", issues)
        assert all(i["severity"] == "warning" for i in issues)


class TestPipelineNarrationLeaks:
    """The three phrases a reviewer found in a shipped MSFT report."""

    def _seed(self, tmp_path, monkeypatch, name, text):
        from src.stock_analysis.config.settings import settings

        monkeypatch.setattr(settings, "report_output_dir", str(tmp_path))
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(text, encoding="utf-8")

    @pytest.mark.parametrize(
        "phrase",
        [
            "I cannot cite a source for this figure.",
            "per the data package provided in the prompt",
            "This is the first recorded recommendation for MSFT.",
        ],
    )
    def test_narration_is_flagged(self, tmp_path, monkeypatch, phrase):
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path, monkeypatch, "TEST_comprehensive_report.md", f"## X\n\n{phrase}\n"
        )
        issues = []
        run_review._check_prompt_leaks("TEST", issues)
        assert issues, f"not flagged: {phrase}"

    def test_operator_gaps_footer_is_not_a_leak(self, tmp_path, monkeypatch):
        """The gaps footer is stripped before rendering, so it must not trip."""
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            "TEST_fundamental_analysis.md",
            "## Analysis\n\nRevenue grew.\n\n"
            "## Data Sources & Gaps\n\n"
            "- Segment detail: not in the data package provided in the prompt.\n",
        )
        issues = []
        run_review._check_prompt_leaks("TEST", issues)
        assert issues == []


class TestNarrativeConsistency:
    """The synthesis stage can corrupt a figure that was right upstream.

    On an IBM run every workpaper and the collected data said short interest
    was 2.62% of float; the client-facing narrative said 2.1%. Every artifact
    existed and validated — the number was simply wrong, and nothing looked.
    """

    def _seed(self, tmp_path, monkeypatch, narrative, chart):
        import json

        from src.stock_analysis.config.settings import settings

        monkeypatch.setattr(settings, "report_output_dir", str(tmp_path))
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / "TEST_comprehensive_report.md").write_text(narrative, encoding="utf-8")
        (d / "TEST_chart_data.json").write_text(json.dumps(chart), encoding="utf-8")

    def test_short_interest_mismatch_is_flagged(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            "## X\n\nShort interest is about 2.1% of the float.\n",
            {"sentiment_snapshot": {"short_pct_of_float": 2.62}},
        )
        issues = []
        run_review._check_narrative_consistency("TEST", issues)
        assert [i["code"] for i in issues] == ["narrative_contradicts_data"]

    def test_rounding_is_not_a_contradiction(self, tmp_path, monkeypatch):
        """2.62 written as 2.6 is fine; 2.1 is not."""
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            "## X\n\nShort interest is 2.6% of float.\n",
            {"sentiment_snapshot": {"short_pct_of_float": 2.62}},
        )
        issues = []
        run_review._check_narrative_consistency("TEST", issues)
        assert issues == []

    def test_analyst_count_mismatch_is_flagged(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            "## X\n\nCoverage spans 56 analysts.\n",
            {"analyst": {"rating_counts": {"total_analysts": 69}}},
        )
        issues = []
        run_review._check_narrative_consistency("TEST", issues)
        assert [i["code"] for i in issues] == ["narrative_contradicts_data"]

    def test_partial_count_alongside_the_total_is_accepted(self, tmp_path, monkeypatch):
        """ "17 of 31 analysts" cites two numbers; one matching is enough."""
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            "## X\n\n17 of 31 analysts rate it Buy.\n",
            {"analyst": {"rating_counts": {"total_analysts": 31}}},
        )
        issues = []
        run_review._check_narrative_consistency("TEST", issues)
        assert issues == []

    def test_no_structured_counterpart_means_no_guessing(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path, monkeypatch, "## X\n\nShort interest is 2.1% of float.\n", {}
        )
        issues = []
        run_review._check_narrative_consistency("TEST", issues)
        assert issues == []


class TestTargetWithoutAModel:
    """No valuation model is when a target needs the most scrutiny.

    The echo check returned early when no scenarios existed, so Amazon
    published $325.00 against a consensus mean of $326.84 — and a median of
    exactly $325.00 — with no valuation work behind it, and reviewed clean.
    """

    def _seed(self, tmp_path, monkeypatch, target, mean, scenarios=None):
        import json

        from src.stock_analysis.config.settings import settings

        monkeypatch.setattr(settings, "report_output_dir", str(tmp_path))
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        chart = {
            "asset_type": "stock",
            "company": {"name": "Test"},
            "key_stats": {"current_price": 265.8},
            "price_history": [{"date": "2026-08-18", "close": 265.8}],
            "analyst": {"price_targets": {"mean": mean}},
        }
        if scenarios:
            chart["valuation_scenarios"] = scenarios
        (d / "TEST_chart_data.json").write_text(json.dumps(chart), encoding="utf-8")
        (d / "TEST_investment_recommendation.json").write_text(
            json.dumps(
                {
                    "recommendation": "Buy",
                    "target_price": target,
                    "confidence": 0.8,
                    "risk_level": "High",
                }
            ),
            encoding="utf-8",
        )

    def test_consensus_target_with_no_model_is_flagged(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        self._seed(tmp_path, monkeypatch, target=325.0, mean=326.84)
        codes = [i["code"] for i in run_review.review_run("TEST")["issues"]]
        assert "target_is_consensus_without_a_model" in codes

    def test_an_independent_target_with_no_model_is_fine(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        self._seed(tmp_path, monkeypatch, target=290.0, mean=326.84)
        codes = [i["code"] for i in run_review.review_run("TEST")["issues"]]
        assert "target_is_consensus_without_a_model" not in codes


class TestFiguresMustReconcile:
    """A reader checks a note with a calculator.

    A reviewer divided Amazon's printed operating income by its printed revenue,
    got 11.2% against a stated 13.7%, and stopped trusting the document. The
    figures were both correct — one trailing-twelve-month, one fiscal-year — and
    neither said so.
    """

    def _seed(self, tmp_path, monkeypatch, *, stated_margin, mcap_cover, mcap_peer):
        import json

        from src.stock_analysis.config.settings import settings

        monkeypatch.setattr(settings, "report_output_dir", str(tmp_path))
        d = tmp_path / "TEST"
        d.mkdir(parents=True, exist_ok=True)
        (d / "TEST_chart_data.json").write_text(
            json.dumps(
                {
                    "asset_type": "stock",
                    "company": {"name": "Test"},
                    "key_stats": {"current_price": 265.8, "market_cap": mcap_cover},
                    "price_history": [{"date": "2026-08-18", "close": 265.8}],
                    "peers": [
                        {
                            "symbol": "TEST",
                            "market_cap_b": mcap_peer,
                            "operating_margin_pct": stated_margin,
                        }
                    ],
                    "financials": {
                        "annual_income": {
                            "2025-12-31": {
                                "revenue_m": 716924.0,
                                "operating_income_m": 79975.0,
                            }
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        (d / "TEST_investment_recommendation.json").write_text(
            json.dumps(
                {
                    "recommendation": "Buy",
                    "target_price": 290.0,
                    "confidence": 0.8,
                    "risk_level": "High",
                }
            ),
            encoding="utf-8",
        )

    def test_margin_that_contradicts_the_statements_is_flagged(
        self, tmp_path, monkeypatch
    ):
        from src.stock_analysis.web import run_review

        # 79,975 / 716,924 = 11.2%, not 13.7%.
        self._seed(
            tmp_path,
            monkeypatch,
            stated_margin=13.7,
            mcap_cover=2.8194e12,
            mcap_peer=2819.4,
        )
        codes = [i["code"] for i in run_review.review_run("TEST")["issues"]]
        assert "margin_does_not_reconcile_with_statements" in codes

    def test_a_margin_that_ties_out_is_silent(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        self._seed(
            tmp_path,
            monkeypatch,
            stated_margin=11.2,
            mcap_cover=2.8194e12,
            mcap_peer=2819.4,
        )
        codes = [i["code"] for i in run_review.review_run("TEST")["issues"]]
        assert "margin_does_not_reconcile_with_statements" not in codes

    def test_two_market_caps_in_one_document_are_flagged(self, tmp_path, monkeypatch):
        from src.stock_analysis.web import run_review

        # $2,820.5B on the cover against $2,818.6B in the table.
        self._seed(
            tmp_path,
            monkeypatch,
            stated_margin=11.2,
            mcap_cover=2.8205e12,
            mcap_peer=2818.6,
        )
        codes = [i["code"] for i in run_review.review_run("TEST")["issues"]]
        assert "market_cap_disagrees_within_the_document" in codes


class TestQuantitativeExhibitsAndMarkdownTables:
    """Verify deterministic exhibit sanity checks and Markdown table validation."""

    def test_wacc_mismatch_and_duplicate_sensitivity_rows_flagged(self, report):
        chart = {
            **GOOD_CHART,
            "valuation_scenarios": [
                {"scenario": "Base", "discount_pct": 7.5, "intrinsic_per_share": 264.76}
            ],
            "dcf_sensitivity": {
                "discount_rates": [5.17, 7.17, 9.17],
                "growth_rates": [4.7, 6.7, 8.7],
                "values": [
                    [229.72, 264.76, 303.78],
                    [229.72, 264.76, 303.78],
                    [157.76, 182.78, 210.58],
                ],
                "base": {"discount_pct": 7.17, "growth_pct": 6.7},
            },
            "forecast_valuation": {"discount_pct": 7.17},
        }
        sym = report(chart=chart, rec=GOOD_REC)
        result = run_review.review_run(sym)
        codes = _codes(result)
        assert "wacc_exhibit_mismatch" in codes
        assert "dcf_sensitivity_duplicate_rows" in codes
        assert result["ok"] is False

    def test_runaway_capex_and_swapped_forecast_columns_flagged(self, report):
        chart = {
            **GOOD_CHART,
            "forecast": {
                "assumptions": {"base_revenue_m": 50600.0},
                "years": [
                    {
                        "year": 2027,
                        "revenue_m": 50600.0,
                        "revenue_growth_pct": 0.0,
                        "operating_margin_pct": 23.6,
                        "operating_income_m": 11941.6,
                        "capex_pct_of_revenue": 275.2,
                    },
                    {
                        "year": 2028,
                        "revenue_m": 54200.0,
                        # Swapped growth & margin (real growth ~7.1%, margin ~24.7%)
                        "revenue_growth_pct": 24.7,
                        "operating_margin_pct": 7.1,
                        "operating_income_m": 13360.7,
                        "capex_pct_of_revenue": 423.9,
                    },
                ],
            },
        }
        sym = report(chart=chart, rec=GOOD_REC)
        result = run_review.review_run(sym)
        codes = _codes(result)
        assert "forecast_capex_runaway" in codes
        assert "forecast_math_mismatch" in codes

    def test_clean_aligned_exhibits_produce_no_exhibit_issues(self, report):
        chart = {
            **GOOD_CHART,
            "valuation_scenarios": [
                {"scenario": "Base", "discount_pct": 7.5, "intrinsic_per_share": 264.76}
            ],
            "dcf_sensitivity": {
                "discount_rates": [7.5, 8.5, 9.5],
                "growth_rates": [4.7, 6.7, 8.7],
                "values": [
                    [229.72, 264.76, 303.78],
                    [190.00, 218.00, 249.00],
                    [157.76, 182.78, 210.58],
                ],
                "base": {"discount_pct": 7.5, "growth_pct": 6.7},
            },
            "forecast_valuation": {"discount_pct": 7.5},
            "forecast": {
                "assumptions": {"base_revenue_m": 50554.6},
                "years": [
                    {
                        "year": 2029,
                        "revenue_m": 54154.4,
                        "revenue_growth_pct": 7.1,
                        "operating_margin_pct": 24.7,
                        "operating_income_m": 13360.7,
                        "capex_pct_of_revenue": 1.6,
                    }
                ],
            },
        }
        sym = report(chart=chart, rec={**GOOD_REC, "target_price": 264.76})
        result = run_review.review_run(sym)
        assert result["ok"] is True
        assert result["issues"] == []

    def test_markdown_table_malformed_and_sparse_cells_detected(self, report, tmp_path):
        sym = report(chart=GOOD_CHART, rec=GOOD_REC)
        md_path = tmp_path / sym / f"{sym}_comprehensive_report.md"
        md_path.write_text(
            "## Peer Comparison\n\n"
            "|\n"
            "| Company | Mkt Cap | Op Margin |\n"
            "| :--- | :---: | :---: |\n"
            "| Oracle | — | 34.3% |\n"
            "| Amazon | $2,750B | — | extra |\n",
            encoding="utf-8",
        )
        result = run_review.review_run(sym)
        codes = _codes(result)
        assert "markdown_table_malformed" in codes
        assert "markdown_table_sparse_cells" in codes

        md_path.write_text(
            "## Peer Comparison\n\n"
            "| Company | Mkt Cap | Op Margin |\n"
            "| :--- | :---: | :---: |\n"
            "| Oracle | $500B | 34.3% |\n"
            "| Amazon | $2,750B | 11.2% |\n",
            encoding="utf-8",
        )
        clean_codes = _codes(run_review.review_run(sym))
        assert "markdown_table_malformed" not in clean_codes
        assert "markdown_table_sparse_cells" not in clean_codes
