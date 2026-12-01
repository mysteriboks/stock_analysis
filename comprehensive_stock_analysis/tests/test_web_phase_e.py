"""FastAPI & ledger tests for Phase E (Formulas, NL Search, Filing Diff, X-Ray, TLH)."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from src.stock_analysis.config.settings import settings
from src.stock_analysis.tools.portfolio_ledger import find_tlh_candidates
from src.stock_analysis.web import db
from src.stock_analysis.web.app import app


def _seed_snapshot(qdir: Path) -> None:
    snap_dir = qdir / "snapshots" / "daily"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / "2026-12-01.parquet"
    pd.DataFrame(
        [
            {
                "security_id": "s1",
                "ticker": "AAPL",
                "name": "Apple Inc.",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "sector": "Technology",
                "market_cap": 3_000_000_000_000.0,
                "close_price": 180.0,
                "pe_ratio": 28.0,
                "ev_to_ebitda": 20.0,
                "fcf_yield": 0.04,
                "roic": 0.45,
                "operating_margin": 0.30,
                "revenue_growth_1y": 0.08,
                "debt_to_equity": 1.2,
                "return_6m": 0.12,
                "dividend_yield": 0.005,
                "piotroski_f": 8,
                "altman_z": 6.5,
                "beneish_m": -2.4,
            },
            {
                "security_id": "s2",
                "ticker": "MSFT",
                "name": "Microsoft Corporation",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "7372",
                "sector": "Technology",
                "market_cap": 3_100_000_000_000.0,
                "close_price": 410.0,
                "pe_ratio": 32.0,
                "ev_to_ebitda": 22.0,
                "fcf_yield": 0.03,
                "roic": 0.30,
                "operating_margin": 0.42,
                "revenue_growth_1y": 0.14,
                "debt_to_equity": 0.4,
                "return_6m": 0.15,
                "dividend_yield": 0.008,
                "piotroski_f": 7,
                "altman_z": 7.1,
                "beneish_m": -2.6,
            },
        ]
    ).to_parquet(snap_path, index=False)
    (qdir / "snapshots" / "latest.json").write_text(
        json.dumps({"date": "2026-12-01", "path": str(snap_path), "row_count": 2}),
        encoding="utf-8",
    )


def test_find_tlh_candidates_wash_sale_and_holding_term() -> None:
    txs = [
        # Long-term loss, no recent buy -> clear
        {
            "id": 1,
            "symbol": "AAPL",
            "side": "buy",
            "qty": 10,
            "price": 250.0,
            "fees": 0,
            "date": "2024-01-10",
        },
        # Short-term loss AND bought within 30 days -> wash-sale risk
        {
            "id": 2,
            "symbol": "MSFT",
            "side": "buy",
            "qty": 10,
            "price": 450.0,
            "fees": 0,
            "date": "2026-11-20",
        },
        # Profitable lot -> excluded
        {
            "id": 3,
            "symbol": "GOOGL",
            "side": "buy",
            "qty": 5,
            "price": 100.0,
            "fees": 0,
            "date": "2025-01-01",
        },
    ]
    prices = {"AAPL": 200.0, "MSFT": 380.0, "GOOGL": 180.0}
    res = find_tlh_candidates(
        txs, prices, min_loss_usd=250.0, min_loss_pct=5.0, as_of_date="2026-12-01"
    )
    assert res["count"] == 2
    assert res["wash_sale_flagged_count"] == 1
    by_sym = {c["symbol"]: c for c in res["candidates"]}
    assert by_sym["AAPL"]["term"] == "long_term"
    assert by_sym["AAPL"]["wash_sale_risk"] is False
    assert by_sym["AAPL"]["unrealized_loss"] == -500.0
    assert by_sym["MSFT"]["term"] == "short_term"
    assert by_sym["MSFT"]["wash_sale_risk"] is True
    assert by_sym["MSFT"]["unrealized_loss"] == -700.0


def test_formulas_crud_and_screener_scoring() -> None:
    _seed_snapshot(Path(settings.quant_data_dir))
    client = TestClient(app)

    # Reject unsafe formula
    bad = client.post("/api/formulas/validate", json={"expression": "roic.__class__"})
    assert bad.status_code == 422

    # Validate valid formula with preview
    val = client.post(
        "/api/formulas/validate", json={"expression": "roic * fcf_yield * 100"}
    )
    assert val.status_code == 200
    assert val.json()["preview"]["non_null"] == 2

    # Create formula
    created = client.post(
        "/api/formulas",
        json={
            "name": "ROIC x FCF",
            "expression": "roic * fcf_yield * 100",
            "direction": "higher",
        },
    )
    assert created.status_code == 201
    fid = created.json()["id"]
    metric_id = created.json()["metric_id"]
    assert metric_id == f"custom:{fid}"

    # Appears in /api/screener/metrics
    mets = client.get("/api/screener/metrics").json()
    assert any(m["id"] == metric_id for m in mets["items"])

    # Usable directly in /api/screener/score
    sc = client.post(
        "/api/screener/score",
        json={
            "model": {
                "name": "Custom Formula Test",
                "method": "weighted_percentile",
                "factors": [
                    {"metric_id": metric_id, "weight": 1.0, "direction": "higher"}
                ],
            }
        },
    )
    assert sc.status_code == 200
    assert sc.json()["items"][0]["ticker"] == "AAPL"

    # Delete formula
    assert client.delete(f"/api/formulas/{fid}").status_code == 204


def test_nl_search_and_xray_drift_and_tlh_api(monkeypatch) -> None:
    _seed_snapshot(Path(settings.quant_data_dir))
    client = TestClient(app)

    # Fast-path NL search
    nl = client.post("/api/screener/nl-search", json={"query": "AAPL"})
    assert nl.status_code == 200
    assert nl.json()["path"] == "fast_path"
    assert nl.json()["count"] == 1

    # Logs endpoint
    logs = client.get("/api/screener/nl-search/logs")
    assert logs.status_code == 200

    # Portfolio transactions -> X-Ray twice -> second call includes drift
    db.add_transaction(
        {
            "symbol": "AAPL",
            "side": "buy",
            "qty": 10,
            "price": 250.0,
            "fees": 0.0,
            "date": "2024-01-10",
            "note": "",
        }
    )
    xr1 = client.post("/api/portfolio/xray", json={"preset_id": "weighted_ranking"})
    assert xr1.status_code == 200
    assert xr1.json()["drift"] is None

    xr2 = client.post("/api/portfolio/xray", json={"preset_id": "weighted_ranking"})
    assert xr2.status_code == 200
    assert xr2.json()["drift"] is not None
    assert xr2.json()["drift"]["portfolio_score_delta"] == 0.0

    hist = client.get("/api/portfolio/xray/history?model_id=weighted_ranking")
    assert hist.status_code == 200
    assert hist.json()["count"] == 2

    # TLH endpoint with mocked ROUTER quotes
    from src.stock_analysis.tools import providers as prov_mod

    monkeypatch.setattr(
        prov_mod.ROUTER,
        "get_batch_quotes",
        lambda syms: {"AAPL": {"price": 180.0}},
    )
    tlh = client.get("/api/portfolio/tlh")
    assert tlh.status_code == 200
    assert tlh.json()["count"] == 1
    assert tlh.json()["candidates"][0]["symbol"] == "AAPL"


def test_filing_diff_api_endpoint(monkeypatch) -> None:
    client = TestClient(app)
    from src.stock_analysis.web.routes import filing_diff as fd_route

    monkeypatch.setattr(
        fd_route,
        "compute_filing_diff",
        lambda sym, form_type="10-K", summarize=False: {
            "symbol": sym,
            "form_type": form_type,
            "risk_delta_level": "elevated",
            "red_flags": [],
            "red_flag_counts": {},
            "item_1a": {"added_count": 1, "removed_count": 0},
            "item_7": {"added_count": 0, "removed_count": 0},
            "ai_summary": None,
        },
    )
    r = client.get("/api/filing-diff/AAPL?form_type=10-K")
    assert r.status_code == 200
    assert r.json()["symbol"] == "AAPL"
    assert r.json()["risk_delta_level"] == "elevated"
