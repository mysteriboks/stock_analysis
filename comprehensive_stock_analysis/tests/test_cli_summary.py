"""Tests for the CLI end-of-run console summary (main.py).

The BE run of 2026-08-24 completed degraded but the console never said so
clearly — "completed" printed while rating/narrative were missing, and the
flow's report path was looked up under the wrong key ("report_path" vs the
flow's "report"), so the fallback glob always ran. These pin the fixed
behaviour: an unambiguous ✓/⚠ banner, degradation lines, and the real
report path.
"""

import pytest

from src.stock_analysis.main import StockAnalysisApp


@pytest.fixture
def app(monkeypatch):
    """StockAnalysisApp with the flow stubbed out."""
    monkeypatch.setattr(
        "src.stock_analysis.crew.flow_crew.StockAnalysisFlow", lambda **k: None
    )
    return StockAnalysisApp(llm_provider=None, model=None)


def _run(app, result, capsys):
    app.crew = type(
        "Crew", (), {"analyze_stock": lambda self, symbol, **k: result}
    )()
    out = app.analyze_stock("BE")
    return out, capsys.readouterr().out


def test_clean_run_prints_success_banner_and_report_path(app, capsys):
    result = {
        "status": "completed",
        "degradations": [],
        "token_usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        "llm_calls": 1,
        "tool_usage": {},
        # Flow returns the HTML path under "report"
        "report": "/tmp/reports/BE/html/BE_report.html",
    }
    _, out = _run(app, result, capsys)
    assert "✓  BE analysis completed successfully." in out
    assert "/tmp/reports/BE/html/BE_report.html" in out
    assert "WITH GAPS" not in out


def test_degraded_run_prints_warning_banner_with_each_gap(app, capsys):
    result = {
        "status": "completed",
        "degradations": [
            "recommendation: Task execution failed: Unterminated string",
            "report narrative: malformed (fewer than 3 sections)",
        ],
        "token_usage": {},
        "llm_calls": 0,
        "tool_usage": {},
        "report": "",
    }
    _, out = _run(app, result, capsys)
    assert "⚠  BE analysis finished WITH GAPS:" in out
    assert "• recommendation: Task execution failed: Unterminated string" in out
    assert "• report narrative: malformed (fewer than 3 sections)" in out


def test_failed_run_prints_failure(app, capsys):
    result = {"status": "failed", "error": "boom"}
    _, out = _run(app, result, capsys)
    assert "Failed: boom" in out


def test_report_path_falls_back_to_glob_when_result_empty(app, capsys, tmp_path, monkeypatch):
    """Legacy safety net stays: no path in result → newest html in reports dir."""
    from src.stock_analysis.config import settings as settings_mod

    html_dir = tmp_path / "BE" / "html"
    html_dir.mkdir(parents=True)
    # sorted() glob picks lexicographically-last; name files so the newest
    # sorts last (mirrors the app's timestamped filenames).
    (html_dir / "BE_report_1.html").write_text("x")
    (html_dir / "BE_report_2.html").write_text("x")
    monkeypatch.setattr(
        settings_mod.settings, "report_output_dir", str(tmp_path)
    )

    result = {
        "status": "completed",
        "degradations": [],
        "token_usage": {},
        "llm_calls": 0,
        "tool_usage": {},
        "report": "",
    }
    _, out = _run(app, result, capsys)
    assert str(html_dir / "BE_report_2.html") in out
