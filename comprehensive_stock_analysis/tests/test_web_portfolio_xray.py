"""FastAPI TestClient tests for POST /api/portfolio/xray."""

from __future__ import annotations

from fastapi.testclient import TestClient

from src.stock_analysis.web.app import app
from tests.test_web_screener import _seed_snapshot

client = TestClient(app)


def test_portfolio_xray_empty_and_with_open_positions() -> None:
    # Empty portfolio returns null score cleanly
    r_empty = client.post("/api/portfolio/xray", json={"preset_id": "weighted_ranking"})
    assert r_empty.status_code == 200
    assert r_empty.json()["portfolio_score"] is None
    assert r_empty.json()["positions"] == []

    # Add open transactions for AAPL, MSFT, and an out-of-universe ticker ZZZZ
    for tx in (
        {
            "symbol": "AAPL",
            "side": "buy",
            "qty": 10,
            "price": 200.0,
            "date": "2026-01-10",
        },
        {
            "symbol": "MSFT",
            "side": "buy",
            "qty": 5,
            "price": 400.0,
            "date": "2026-01-15",
        },
        {
            "symbol": "ZZZZ",
            "side": "buy",
            "qty": 2,
            "price": 50.0,
            "date": "2026-01-20",
        },
    ):
        assert client.post("/api/portfolio/transactions", json=tx).status_code == 201

    _seed_snapshot()
    r_xray = client.post("/api/portfolio/xray", json={"preset_id": "weighted_ranking"})
    assert r_xray.status_code == 200
    body = r_xray.json()
    assert body["snapshot_date"] == "2026-12-01"
    assert body["portfolio_score"] is not None
    assert 0.0 <= body["portfolio_score"] <= 100.0
    by_sym = {p["symbol"]: p for p in body["positions"]}
    assert by_sym["AAPL"]["in_universe"] is True
    assert by_sym["MSFT"]["in_universe"] is True
    assert by_sym["ZZZZ"]["in_universe"] is False
    assert "valuation" in body["category_exposure"]
    assert "profitability" in body["category_exposure"]
