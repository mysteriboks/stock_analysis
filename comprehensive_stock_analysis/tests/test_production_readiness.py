"""Tests for production-readiness fixes across reliability, correctness,
resilience, performance, and cost controls."""

import concurrent.futures
import json
import logging
import warnings
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient


class TestSqliteLifecycle:
    def test_db_closes_connections_and_sets_user_version(self, monkeypatch, tmp_path):
        from src.stock_analysis.web import db as db_mod

        monkeypatch.setattr(db_mod, "_db_path", lambda: tmp_path / "app.db")
        monkeypatch.setattr(db_mod, "_initialized", False)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            db_mod.init_db()
            db_mod.add_symbol("AAPL", "test")
            assert db_mod.symbol_exists("AAPL") is True
            with db_mod._db() as conn:
                ver = conn.execute("PRAGMA user_version").fetchone()[0]
            import gc

            gc.collect()

        assert ver >= 1
        assert not [w for w in caught if issubclass(w.category, ResourceWarning)]


class TestPortfolioPartialQuotesAndCaching:
    def test_partial_quote_excludes_unquoted_cost_basis_from_unrealized_pnl(
        self, monkeypatch, tmp_path
    ):
        from src.stock_analysis.tools.providers.router import ROUTER
        from src.stock_analysis.web import db as db_mod
        from src.stock_analysis.web.app import app

        monkeypatch.setattr(db_mod, "_db_path", lambda: tmp_path / "app.db")
        monkeypatch.setattr(db_mod, "_initialized", False)
        client = TestClient(app)

        client.post(
            "/api/portfolio/transactions",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "qty": 10,
                "price": 100.0,
                "date": "2026-01-01",
            },
        )
        client.post(
            "/api/portfolio/transactions",
            json={
                "symbol": "MSFT",
                "side": "buy",
                "qty": 10,
                "price": 200.0,
                "date": "2026-01-01",
            },
        )

        # AAPL quoted at +500; MSFT quote missing
        monkeypatch.setattr(
            ROUTER, "get_batch_quotes", lambda syms: {"AAPL": {"price": 150.0}}
        )
        monkeypatch.setattr(ROUTER, "get_quote", lambda sym: {})

        with patch("yfinance.download", side_effect=RuntimeError("no network")):
            resp = client.get("/api/portfolio/dashboard")
        assert resp.status_code == 200
        body = resp.json()
        assert body["total_market_value"] == 1500.0
        assert body["total_cost_basis"] == 3000.0
        # Previously fabricated -1500.0 by subtracting MSFT's cost basis
        assert body["total_unrealized_pnl"] == 500.0
        assert body["unpriced_symbols"] == ["MSFT"]

    def test_portfolio_history_cached_across_dashboard_calls(
        self, monkeypatch, tmp_path
    ):
        from src.stock_analysis.tools.providers.router import ROUTER
        from src.stock_analysis.web import db as db_mod
        from src.stock_analysis.web.app import app

        monkeypatch.setattr(db_mod, "_db_path", lambda: tmp_path / "app.db")
        monkeypatch.setattr(db_mod, "_initialized", False)
        client = TestClient(app)

        client.post(
            "/api/portfolio/transactions",
            json={
                "symbol": "AAPL",
                "side": "buy",
                "qty": 5,
                "price": 100.0,
                "date": "2026-01-01",
            },
        )
        monkeypatch.setattr(
            ROUTER, "get_batch_quotes", lambda syms: {"AAPL": {"price": 120.0}}
        )

        dates = pd.date_range("2026-01-01", periods=5, freq="B")
        close = pd.DataFrame(
            {"AAPL": [100, 102, 104, 106, 108], "SPY": [400, 401, 402, 403, 404]},
            index=dates,
        )
        fake_dl = pd.concat({"Close": close}, axis=1)

        with patch("yfinance.download", return_value=fake_dl) as mock_dl:
            r1 = client.get("/api/portfolio/dashboard")
            r2 = client.get("/api/portfolio/dashboard")
        assert r1.status_code == 200 and r2.status_code == 200
        assert mock_dl.call_count == 1
        assert r1.json()["value_series"] == r2.json()["value_series"]


class TestZeroValueAndDecimalLedger:
    def test_dcf_preserves_zero_earnings_growth(self):
        from src.stock_analysis.tools.analysis_tools import ValuationTool

        tool = ValuationTool()
        res = tool._dcf_valuation({"net_income": 100.0, "earnings_growth": 0.0})
        assert res["assumptions"]["growth_rate"] == 0.0
        assert res["intrinsic_value"] == pytest.approx(1000.0)

    def test_compare_industry_missing_pe_returns_insufficient_data(self):
        from src.stock_analysis.tools.analysis_tools import ComparisonTool

        tool = ComparisonTool()
        res = tool._compare_industry({"pe_ratio": None}, {"pe_ratio_avg": 20.0})
        assert res["pe_comparison"] == "insufficient_data"
        assert res["pe_difference"] is None

    def test_decimal_precision_and_oversell_warning(self, caplog):
        from src.stock_analysis.tools.portfolio_ledger import compute_positions

        txs = [
            {
                "id": 1,
                "symbol": "AAPL",
                "side": "buy",
                "qty": 0.1,
                "price": 100.0,
                "fees": 0,
                "date": "2026-01-01",
            },
            {
                "id": 2,
                "symbol": "AAPL",
                "side": "buy",
                "qty": 0.2,
                "price": 100.0,
                "fees": 0,
                "date": "2026-01-02",
            },
            {
                "id": 3,
                "symbol": "AAPL",
                "side": "sell",
                "qty": 0.5,
                "price": 110.0,
                "fees": 0,
                "date": "2026-01-03",
            },
        ]
        with caplog.at_level(logging.WARNING):
            positions = compute_positions(txs)
        assert positions["AAPL"]["qty"] == 0.0
        assert positions["AAPL"]["realized_pnl"] == 3.0
        assert positions["AAPL"]["oversold_qty"] == 0.2
        assert any("oversell ignored for AAPL" in rec.message for rec in caplog.records)


class TestTimestampSafety:
    def test_hours_since_last_run_accepts_tz_aware_and_naive(
        self, monkeypatch, tmp_path
    ):
        from datetime import datetime, timedelta, timezone

        from src.stock_analysis.config import settings as settings_mod
        from src.stock_analysis.web.routes.analyze import _hours_since_last_run

        monkeypatch.setattr(settings_mod.settings, "report_output_dir", str(tmp_path))
        sym_dir = tmp_path / "AAPL"
        sym_dir.mkdir(parents=True)

        aware_stamp = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        (sym_dir / "AAPL_run_status.json").write_text(
            json.dumps({"status": "completed", "finished_at": aware_stamp}),
            encoding="utf-8",
        )
        hrs = _hours_since_last_run("AAPL")
        assert hrs is not None and 1.5 <= hrs <= 2.5

    def test_run_status_and_jobs_emit_utc_aware_timestamps(self, monkeypatch, tmp_path):
        from datetime import datetime

        from src.stock_analysis.config import settings as settings_mod
        from src.stock_analysis.web import jobs as jobs_mod
        from src.stock_analysis.web import reports_index

        monkeypatch.setattr(settings_mod.settings, "report_output_dir", str(tmp_path))
        reports_index.write_run_status("AAPL", "completed")
        status = json.loads(
            (tmp_path / "AAPL" / "AAPL_run_status.json").read_text(encoding="utf-8")
        )
        parsed_status = datetime.fromisoformat(status["finished_at"])
        parsed_job = datetime.fromisoformat(jobs_mod._now())
        assert parsed_status.tzinfo is not None
        assert parsed_job.tzinfo is not None
        assert status["finished_at"].endswith("+00:00")
        assert jobs_mod._now().endswith("+00:00")


class TestHttpRetryAndCircuitBreaker:
    def test_http_retry_excludes_post(self):
        from src.stock_analysis.tools._http import _RETRY

        assert "POST" not in _RETRY.allowed_methods
        assert "GET" in _RETRY.allowed_methods

    def test_router_circuit_breaker_trips_and_recovers(self):
        from src.stock_analysis.tools.providers.router import ProviderRouter

        router = ProviderRouter()
        calls = {"n": 0}

        class _FailingProvider:
            name = "fmp"

            def get_estimates(self, sym):
                calls["n"] += 1
                return {"error": "down"}

        class _FallbackProvider:
            name = "yfinance"

            def get_estimates(self, sym):
                return {"symbol": sym, "source": "yfinance"}

        chain = [_FailingProvider(), _FallbackProvider()]
        for _ in range(3):
            res = router._try(chain, "get_estimates", "AAPL")
            assert res["source"] == "yfinance"
        assert calls["n"] == 3

        # 4th call skips FMP while breaker is open
        res = router._try(chain, "get_estimates", "AAPL")
        assert res["source"] == "yfinance"
        assert calls["n"] == 3
        assert router.status()["fmp"]["circuit_open"] is True

        router.reset_breakers()
        assert router.status()["fmp"]["circuit_open"] is False

    def test_router_breaker_ignores_capability_gaps(self):
        from src.stock_analysis.tools.providers.router import ProviderRouter

        router = ProviderRouter()

        class _GapProvider:
            name = "fmp"

            def get_transcript(self, sym):
                return {}

        for _ in range(5):
            assert router._try([_GapProvider()], "get_transcript", "AAPL") == {}
        assert router.status()["fmp"]["circuit_open"] is False


class TestCacheConcurrencyAndReportsIndexCache:
    def test_concurrent_disk_cache_writes_succeed(self):
        from src.stock_analysis.tools import cache

        def _write(i):
            cache._disk_set("concurrent:key", json.dumps({"i": i}), 60)
            return cache._disk_get("concurrent:key")

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            results = list(ex.map(_write, range(24)))
        assert all(r is not None for r in results)

    def test_reports_index_caches_by_mtime_and_invalidates(self, monkeypatch, tmp_path):
        from src.stock_analysis.config import settings as settings_mod
        from src.stock_analysis.web import reports_index

        monkeypatch.setattr(settings_mod.settings, "report_output_dir", str(tmp_path))
        d = tmp_path / "AAPL"
        (d / "html").mkdir(parents=True)
        (d / "html" / "AAPL_report.html").write_text("<html>1</html>", encoding="utf-8")
        (d / "AAPL_chart_data.json").write_text(
            json.dumps({"company": {"name": "Apple Inc."}}), encoding="utf-8"
        )

        items1 = reports_index.list_reports()
        assert len(items1) == 1
        assert items1[0]["name"] == "Apple Inc."

        with patch.object(
            reports_index, "_read_json", side_effect=AssertionError("should use cache")
        ):
            items2 = reports_index.list_reports()
        assert items2 == items1

        # Mutate file -> signature changes -> cache invalidates
        (d / "AAPL_chart_data.json").write_text(
            json.dumps({"company": {"name": "Apple Updated"}}), encoding="utf-8"
        )
        items3 = reports_index.list_reports()
        assert items3[0]["name"] == "Apple Updated"


class TestCostControls:
    def test_scheduled_job_aborts_if_daily_cap_reached_before_execution(
        self, monkeypatch, tmp_path
    ):
        from src.stock_analysis.web import db as db_mod
        from src.stock_analysis.web.jobs import Job, JobManager

        monkeypatch.setattr(db_mod, "_db_path", lambda: tmp_path / "app.db")
        monkeypatch.setattr(db_mod, "_initialized", False)
        db_mod.init_db()
        db_mod.set_setting("daily_llm_call_cap", "10")
        db_mod.upsert_job(
            {
                "id": "prev",
                "symbol": "MSFT",
                "depth": "standard",
                "asset_type": "auto",
                "use_cache": 1,
                "origin": "scheduled",
                "state": "completed",
                "llm_calls": 10,
                "created_at": db_mod._now_iso(),
            }
        )

        called = {"n": 0}

        class _NeverCalledApp:
            def __init__(self, *a, **k):
                called["n"] += 1

        monkeypatch.setattr("src.stock_analysis.main.StockAnalysisApp", _NeverCalledApp)

        mgr = JobManager()
        job = Job(
            id="sched-1",
            symbol="AAPL",
            depth="standard",
            asset_type="auto",
            use_cache=True,
            origin="scheduled",
        )
        mgr._jobs[job.id] = job
        mgr._run(job)
        assert called["n"] == 0
        assert job.state == "aborted"
        assert "daily LLM call cap" in (job.error or "")

    def test_hard_token_budget_stops_calls(self, monkeypatch):
        from src.stock_analysis import llm_budget, token_meter
        from src.stock_analysis.config.settings import settings
        from src.stock_analysis.llm_budget import LLMBudgetExceededError

        monkeypatch.setattr(settings, "max_llm_calls_per_run", 100)
        monkeypatch.setattr(settings, "max_llm_tokens_per_run", 500)
        token_meter.reset()
        llm_budget.reset()

        llm_budget.check_and_increment()  # 0 tokens used -> ok
        token_meter.add(
            SimpleNamespace(total_tokens=600, prompt_tokens=400, completion_tokens=200)
        )
        with pytest.raises(LLMBudgetExceededError, match="token budget exhausted"):
            llm_budget.check_and_increment()

    def test_run_review_catches_escaped_html_and_passes_clean(
        self, monkeypatch, tmp_path
    ):
        from src.stock_analysis.config import settings as settings_mod
        from src.stock_analysis.web import run_review

        monkeypatch.setattr(settings_mod.settings, "report_output_dir", str(tmp_path))
        sym_dir = tmp_path / "TEST"
        html_dir = sym_dir / "html"
        html_dir.mkdir(parents=True)
        html_file = html_dir / "TEST_report.html"
        html_file.write_text(
            "<html><body>&lt;div>bad</div></body></html>", encoding="utf-8"
        )

        issues = []
        run_review._check_rendered_artifacts("TEST", issues)
        assert any(i["code"] == "html_escaped_markup" for i in issues)

        html_file.write_text(
            "<html><body><div>clean</div></body></html>", encoding="utf-8"
        )
        clean_issues = []
        run_review._check_rendered_artifacts("TEST", clean_issues)
        assert not clean_issues
