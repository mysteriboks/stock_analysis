"""FastAPI endpoint tests for the Phase D Backtester routes."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.backtest.runner import backtest_runner
from src.stock_analysis.web.app import app


def _seed_pit_store(qdir: Path) -> None:
    pit_dir = qdir / "pit" / "monthly"
    pit_dir.mkdir(parents=True, exist_ok=True)

    months = [
        ("2025-12", date(2025, 12, 31), 100.0, 50.0, 500.0),
        ("2026-01", date(2026, 1, 30), 110.0, 48.0, 505.0),
        ("2026-02", date(2026, 2, 27), 121.0, 49.0, 515.0),
    ]
    px_rows_2025 = []
    px_rows_2026 = []
    bm_rows = []
    for ym, dt, px_a, px_b, spy in months:
        pd.DataFrame(
            [
                {"security_id": "s1", "ticker": "AAA", "roic": 0.35},
                {"security_id": "s2", "ticker": "BBB", "roic": 0.12},
            ]
        ).to_parquet(pit_dir / f"{ym}.parquet", index=False)
        rows = [
            {
                "security_id": "s1",
                "date": dt,
                "open": px_a,
                "high": px_a,
                "low": px_a,
                "close": px_a,
                "adj_close": px_a,
                "volume": 1_000_000,
            },
            {
                "security_id": "s2",
                "date": dt,
                "open": px_b,
                "high": px_b,
                "low": px_b,
                "close": px_b,
                "adj_close": px_b,
                "volume": 1_000_000,
            },
        ]
        if dt.year == 2025:
            px_rows_2025.extend(rows)
        else:
            px_rows_2026.extend(rows)
        bm_rows.append(
            {
                "date": dt,
                "spy_close": spy,
                "spy_adj_close": spy,
                "spy_daily_ret": 0.005,
                "tbill_annual_pct": 2.0,
                "tbill_daily_ret": 0.00008,
            }
        )

    pd.DataFrame(
        [
            {
                "security_id": "s1",
                "ticker": "AAA",
                "active": True,
                "first_seen": date(2024, 1, 1),
                "last_seen": date(2026, 3, 1),
            },
            {
                "security_id": "s2",
                "ticker": "BBB",
                "active": True,
                "first_seen": date(2024, 1, 1),
                "last_seen": date(2026, 3, 1),
            },
        ]
    ).to_parquet(qdir / "security_master.parquet", index=False)

    (qdir / "prices").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(px_rows_2025).to_parquet(
        qdir / "prices" / "year=2025.parquet", index=False
    )
    pd.DataFrame(px_rows_2026).to_parquet(
        qdir / "prices" / "year=2026.parquet", index=False
    )
    pd.DataFrame(bm_rows).to_parquet(qdir / "benchmarks.parquet", index=False)


def test_backtest_api_end_to_end() -> None:
    client = TestClient(app)

    # Empty PIT store initially
    st0 = client.get("/api/backtest/status")
    assert st0.status_code == 200
    assert st0.json()["ready"] is False

    # Seed tiny PIT store
    _seed_pit_store(Path(settings.quant_data_dir))
    st1 = client.get("/api/backtest/status")
    assert st1.status_code == 200
    body_st = st1.json()
    assert body_st["ready"] is True
    assert body_st["pit_months"] == 3
    assert body_st["start_month"] == "2025-12"
    assert body_st["end_month"] == "2026-02"

    # Submit backtest with inline custom model
    payload = {
        "model": {
            "name": "API ROIC Test",
            "method": "weighted_percentile",
            "factors": [{"metric_id": "roic", "weight": 1.0, "direction": "higher"}],
        },
        "top_n": 10,
        "lookback_years": 5,
        "tx_cost_bps": 10.0,
        "run_walk_forward": False,
        "run_monte_carlo": True,
    }
    sub = client.post("/api/backtest", json=payload)
    assert sub.status_code == 202
    run_id = sub.json()["id"]

    fut = backtest_runner.get_future(run_id)
    assert fut is not None
    fut.result(timeout=10)

    # Fetch completed run + result
    res = client.get(f"/api/backtest/{run_id}")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "completed"
    assert data["result"] is not None
    assert data["result"]["metrics"]["months"] == 2
    assert data["result"]["monte_carlo"]["available"] is True

    # Trades endpoint & symbol filter
    tr_all = client.get(f"/api/backtest/{run_id}/trades")
    assert tr_all.status_code == 200
    assert tr_all.json()["total"] == 4

    tr_a = client.get(f"/api/backtest/{run_id}/trades?symbol=AAA")
    assert tr_a.status_code == 200
    assert tr_a.json()["total"] == 2
    assert all(t["ticker"] == "AAA" for t in tr_a.json()["items"])

    # List endpoint
    lst = client.get("/api/backtests")
    assert lst.status_code == 200
    assert any(item["id"] == run_id for item in lst.json()["items"])

    # Delete run
    d = client.delete(f"/api/backtest/{run_id}")
    assert d.status_code == 204
    assert client.get(f"/api/backtest/{run_id}").status_code == 404


def test_backtest_api_validation_and_404() -> None:
    client = TestClient(app)

    bad = client.post(
        "/api/backtest",
        json={"preset_id": "quality_compounder", "top_n": 15},
    )
    assert bad.status_code == 422

    assert client.get("/api/backtest/does-not-exist").status_code == 404
    assert client.get("/api/backtest/does-not-exist/trades").status_code == 404
    assert client.delete("/api/backtest/does-not-exist").status_code == 404
