"""Tests for GET /api/providers/status."""

from fastapi.testclient import TestClient

from src.stock_analysis.web.app import app

client = TestClient(app)


def test_providers_status_reports_yfinance_always_configured():
    r = client.get("/api/providers/status")
    assert r.status_code == 200
    body = r.json()
    assert body["yfinance"]["configured"] is True


def test_providers_status_reflects_missing_premium_keys(monkeypatch):
    from src.stock_analysis.config.settings import settings

    monkeypatch.setattr(settings, "fmp_api_key", None)
    monkeypatch.setattr(settings, "polygon_api_key", None)
    body = client.get("/api/providers/status").json()
    assert body["fmp"]["configured"] is False
    assert body["polygon"]["configured"] is False


def test_providers_status_reflects_configured_premium_key(monkeypatch):
    from src.stock_analysis.config.settings import settings

    monkeypatch.setattr(settings, "fmp_api_key", "test-key")
    body = client.get("/api/providers/status").json()
    assert body["fmp"]["configured"] is True


def test_llm_options_returns_latest_model_suggestions():
    r = client.get("/api/llm/options")
    assert r.status_code == 200
    body = r.json()
    assert body["default_provider"] == "openrouter"
    assert body["default_model"] == "openai/gpt-6-luna"
    by_id = {p["id"]: p["models"] for p in body["providers"]}
    assert "gpt-6-luna" in by_id["openai"]
    assert "gpt-6.2-sol" in by_id["openai"]
    assert "claude-sonnet-5-5" in by_id["anthropic"]
    assert "claude-haiku-5-5" in by_id["anthropic"]
    assert "gemini-4-neon" in by_id["gemini"]
    assert "gemini-4-hydrogen" in by_id["gemini"]
    assert "openai/gpt-6-luna" in by_id["openrouter"]
    assert "anthropic/claude-sonnet-5-5" in by_id["openrouter"]
    assert "google/gemini-4-neon" in by_id["openrouter"]
    cats = {c["id"]: c for c in body["categories"]}
    assert list(cats.keys()) == [
        "extraction",
        "quantitative",
        "narrative",
        "synthesis",
    ]
    assert cats["extraction"]["default_model"] == "openai/gpt-6-luna"
    assert cats["synthesis"]["default_model"] == "openai/gpt-6.2-sol"
