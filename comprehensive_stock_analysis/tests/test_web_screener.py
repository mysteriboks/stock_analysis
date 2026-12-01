"""FastAPI TestClient tests for /api/screener/* and /api/quant/status."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from fastapi.testclient import TestClient

from src.stock_analysis.config.settings import settings
from src.stock_analysis.web.app import app

client = TestClient(app)


def _seed_snapshot() -> None:
    qdir = Path(settings.quant_data_dir)
    snap_dir = qdir / "snapshots" / "daily"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / "2026-12-01.parquet"

    uni = pd.DataFrame(
        [
            {
                "security_id": "id-aapl",
                "ticker": "AAPL",
                "cik": "0000320193",
                "name": "Apple Inc.",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "asset_type": "equity",
                "active": True,
            },
            {
                "security_id": "id-msft",
                "ticker": "MSFT",
                "cik": "0000789019",
                "name": "Microsoft Corp",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "7372",
                "asset_type": "equity",
                "active": True,
            },
            {
                "security_id": "id-jpm",
                "ticker": "JPM",
                "cik": "0000019617",
                "name": "JPMorgan Chase",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "6021",
                "asset_type": "equity",
                "active": True,
            },
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(uni, preserve_index=False),
        qdir / "security_master.parquet",
    )

    snap = pd.DataFrame(
        [
            {
                "security_id": "id-aapl",
                "ticker": "AAPL",
                "name": "Apple Inc.",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "market_cap": 3_500_000_000_000.0,
                "close_price": 230.0,
                "pe_ratio": 32.0,
                "ev_to_ebitda": 24.0,
                "fcf_yield": 0.035,
                "ebit_ev_yield": 0.04,
                "roic": 0.45,
                "roe": 0.90,
                "roa": 0.28,
                "operating_margin": 0.31,
                "net_margin": 0.26,
                "revenue_growth_1y": 0.08,
                "debt_to_equity": 1.4,
                "current_ratio": 1.0,
                "return_6m": 0.15,
                "momentum_12m_1m": 0.20,
                "dividend_yield": 0.005,
                "piotroski_f": 8,
                "altman_z": 11.2,
                "beneish_m": -2.5,
                "forensics_json": json.dumps({"piotroski": {"value": 8}}),
            },
            {
                "security_id": "id-msft",
                "ticker": "MSFT",
                "name": "Microsoft Corp",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "7372",
                "market_cap": 3_200_000_000_000.0,
                "close_price": 430.0,
                "pe_ratio": 34.0,
                "ev_to_ebitda": 25.0,
                "fcf_yield": 0.028,
                "ebit_ev_yield": 0.038,
                "roic": 0.29,
                "roe": 0.36,
                "roa": 0.19,
                "operating_margin": 0.44,
                "net_margin": 0.35,
                "revenue_growth_1y": 0.14,
                "debt_to_equity": 0.3,
                "current_ratio": 1.3,
                "return_6m": 0.10,
                "momentum_12m_1m": 0.12,
                "dividend_yield": 0.007,
                "piotroski_f": 7,
                "altman_z": 8.9,
                "beneish_m": -2.6,
                "forensics_json": json.dumps({"piotroski": {"value": 7}}),
            },
            {
                "security_id": "id-jpm",
                "ticker": "JPM",
                "name": "JPMorgan Chase",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "6021",
                "market_cap": 650_000_000_000.0,
                "close_price": 230.0,
                "pe_ratio": 13.0,
                "ev_to_ebitda": None,
                "fcf_yield": 0.07,
                "ebit_ev_yield": None,
                "roic": None,
                "roe": 0.17,
                "roa": 0.013,
                "operating_margin": 0.40,
                "net_margin": 0.30,
                "revenue_growth_1y": 0.11,
                "debt_to_equity": 1.1,
                "current_ratio": None,
                "return_6m": 0.22,
                "momentum_12m_1m": 0.28,
                "dividend_yield": 0.022,
                "piotroski_f": 6,
                "altman_z": None,
                "beneish_m": None,
                "forensics_json": json.dumps({"piotroski": {"value": 6}}),
            },
        ]
    )
    pq.write_table(pa.Table.from_pandas(snap, preserve_index=False), snap_path)
    (qdir / "snapshots" / "latest.json").write_text(
        json.dumps(
            {
                "date": "2026-12-01",
                "path": str(snap_path),
                "row_count": 3,
                "quality_report": {"passed": True, "row_count": 3},
            }
        ),
        encoding="utf-8",
    )


def test_screener_status_metrics_presets_and_404_without_snapshot() -> None:
    r_missing = client.post(
        "/api/screener/score", json={"preset_id": "weighted_ranking"}
    )
    assert r_missing.status_code == 404

    _seed_snapshot()
    r_status = client.get("/api/quant/status")
    assert r_status.status_code == 200
    assert r_status.json()["universe_active"] == 3
    assert r_status.json()["latest_snapshot"]["date"] == "2026-12-01"

    r_metrics = client.get("/api/screener/metrics")
    assert r_metrics.status_code == 200
    assert r_metrics.json()["total"] >= 107

    r_presets = client.get("/api/screener/presets")
    assert r_presets.status_code == 200
    assert len(r_presets.json()["items"]) == 9


def test_screener_score_audit_compare_and_422_validation() -> None:
    _seed_snapshot()

    # Unknown metric_id rejected with 422
    bad = client.post(
        "/api/screener/score",
        json={
            "model": {
                "name": "Bad",
                "factors": [{"metric_id": "not_a_metric", "weight": 1.0}],
            }
        },
    )
    assert bad.status_code == 422

    # Score with NDX filter
    r_score = client.post(
        "/api/screener/score",
        json={
            "preset_id": "weighted_ranking",
            "filters": [{"field": "indices", "op": "eq", "value": "NDX"}],
        },
    )
    assert r_score.status_code == 200
    body = r_score.json()
    assert body["filtered_count"] == 2
    assert {it["ticker"] for it in body["items"]} == {"AAPL", "MSFT"}

    # Audit breakdown sums to composite_score within 0.01
    r_audit = client.post(
        "/api/screener/score/AAPL/audit",
        json={"preset_id": "weighted_ranking"},
    )
    assert r_audit.status_code == 200
    audit = r_audit.json()
    assert (
        abs(
            sum(b["weighted_points"] for b in audit["breakdown"])
            - audit["composite_score"]
        )
        <= 0.01
    )

    # Compare two models
    r_cmp = client.post(
        "/api/screener/compare",
        json={
            "model_a": {"preset_id": "weighted_ranking"},
            "model_b": {"preset_id": "magic_formula"},
        },
    )
    assert r_cmp.status_code == 200
    assert r_cmp.json()["total_compared"] == 2  # JPM excluded by Magic Formula


def test_saved_scoring_models_crud_and_scoring() -> None:
    _seed_snapshot()

    r_create = client.post(
        "/api/screener/models",
        json={
            "name": "My Quality Screen",
            "method": "weighted_percentile",
            "factors": [
                {"metric_id": "roic", "weight": 0.6, "direction": "higher"},
                {"metric_id": "pe_ratio", "weight": 0.4, "direction": "lower"},
            ],
        },
    )
    assert r_create.status_code == 201
    mid = r_create.json()["id"]

    # Duplicate name -> 409
    r_dup = client.post(
        "/api/screener/models",
        json={
            "name": "My Quality Screen",
            "factors": [{"metric_id": "roic", "weight": 1.0}],
        },
    )
    assert r_dup.status_code == 409

    # Score using saved model_id
    r_score = client.post("/api/screener/score", json={"model_id": mid})
    assert r_score.status_code == 200
    assert r_score.json()["model_name"] == "My Quality Screen"

    # Update & Delete
    r_upd = client.put(
        f"/api/screener/models/{mid}",
        json={"description": "Updated", "sector_neutral": True},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["sector_neutral"] is True

    r_del = client.delete(f"/api/screener/models/{mid}")
    assert r_del.status_code == 204
    assert client.get("/api/screener/models").json() == []


def test_screener_score_sorting_by_ticker_and_metric() -> None:
    _seed_snapshot()

    r_asc = client.post(
        "/api/screener/score",
        json={"preset_id": "weighted_ranking", "sort_by": "ticker", "sort_dir": "asc"},
    )
    assert r_asc.status_code == 200
    assert [it["ticker"] for it in r_asc.json()["items"]] == ["AAPL", "JPM", "MSFT"]

    r_desc = client.post(
        "/api/screener/score",
        json={"preset_id": "weighted_ranking", "sort_by": "ticker", "sort_dir": "desc"},
    )
    assert r_desc.status_code == 200
    assert [it["ticker"] for it in r_desc.json()["items"]] == ["MSFT", "JPM", "AAPL"]

    r_pe = client.post(
        "/api/screener/score",
        json={
            "preset_id": "weighted_ranking",
            "sort_by": "pe_ratio",
            "sort_dir": "asc",
        },
    )
    assert r_pe.status_code == 200
    assert [it["ticker"] for it in r_pe.json()["items"]] == ["JPM", "AAPL", "MSFT"]
