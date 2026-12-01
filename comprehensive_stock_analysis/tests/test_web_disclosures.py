"""FastAPI TestClient tests for /api/disclosures/* routes."""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from src.stock_analysis.config.settings import settings
from src.stock_analysis.web import db
from src.stock_analysis.web.app import app

client = TestClient(app)


def _seed_disclosures() -> None:
    recent = (date.today() - timedelta(days=5)).isoformat()
    db.insert_insider_trades(
        [
            {
                "id": "i-1",
                "accession_no": "0001-26-000010",
                "line_no": 1,
                "symbol": "AAPL",
                "issuer_cik": "0000320193",
                "insider_name": "Tim Cook",
                "role_bucket": "CEO",
                "tx_code": "P",
                "is_open_market": True,
                "shares": 1000,
                "price": 225.0,
                "usd_value": 225000.0,
                "tx_date": recent,
                "filed_date": recent,
                "edgar_url": "https://www.sec.gov/Archives/edgar/data/320193/f4.xml",
            },
            {
                "id": "i-2",
                "accession_no": "0001-26-000011",
                "line_no": 1,
                "symbol": "AAPL",
                "issuer_cik": "0000320193",
                "insider_name": "Tim Cook",
                "role_bucket": "CEO",
                "tx_code": "M",
                "is_open_market": False,
                "shares": 5000,
                "price": 0.0,
                "usd_value": 0.0,
                "tx_date": recent,
                "filed_date": recent,
            },
        ]
    )
    db.upsert_super_investor_holdings(
        [
            {
                "id": "h-1",
                "manager_cik": "0001067983",
                "manager_name": "Berkshire Hathaway Inc",
                "report_date": "2026-09-30",
                "filed_date": recent,
                "cusip": "037833100",
                "symbol": "AAPL",
                "issuer_name": "APPLE INC",
                "shares": 400000000,
                "value_usd": 90000000000.0,
                "weight_pct": 28.5,
                "action": "new",
                "qoq_share_change_pct": None,
            }
        ]
    )
    db.upsert_convergence_signals(
        [
            {
                "id": "cv-1",
                "as_of_date": recent,
                "symbol": "AAPL",
                "score": 3,
                "insider_flag": True,
                "super_investor_flag": True,
                "congress_flag": False,
                "quant_flag": True,
                "families": {"insider_cluster": {"csuite_100k": True}},
                "evidence": {"insider_trade_ids": ["i-1"], "holding_ids": ["h-1"]},
            }
        ]
    )


def test_disclosures_insiders_and_filtering() -> None:
    _seed_disclosures()
    r = client.get("/api/disclosures/insiders", params={"symbol": "AAPL"})
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["items"][0]["tx_code"] == "P"

    r_all = client.get(
        "/api/disclosures/insiders",
        params={"symbol": "AAPL", "open_market_only": "false"},
    )
    assert r_all.status_code == 200
    assert r_all.json()["count"] == 2


def test_disclosures_super_investors_and_detail() -> None:
    _seed_disclosures()
    r = client.get("/api/disclosures/super-investors")
    assert r.status_code == 200
    j = r.json()
    berk = next(m for m in j["managers"] if m["cik"] == "0001067983")
    assert berk["positions_count"] == 1
    assert berk["new_count"] == 1
    assert j["consensus_buys"][0]["symbol"] == "AAPL"

    r_det = client.get("/api/disclosures/super-investors/0001067983")
    assert r_det.status_code == 200
    assert r_det.json()["count"] == 1
    assert r_det.json()["items"][0]["symbol"] == "AAPL"

    assert client.get("/api/disclosures/super-investors/9999999999").status_code == 404


def test_disclosures_congress_keyless_vs_populated(monkeypatch) -> None:
    monkeypatch.setattr(settings, "fmp_api_key", "")
    r_empty = client.get("/api/disclosures/congress")
    assert r_empty.status_code == 200
    assert r_empty.json()["available"] is False
    assert r_empty.json()["items"] == []

    recent = (date.today() - timedelta(days=5)).isoformat()
    db.insert_congress_trades(
        [
            {
                "id": "cg-1",
                "source": "fmp",
                "disclosure_id": "ptr-1",
                "symbol": "AAPL",
                "member": "Sen Demo",
                "chamber": "Senate",
                "tx_type": "purchase",
                "amount_range": "$15,001 - $50,000",
                "amount_low": 15001.0,
                "amount_high": 50000.0,
                "tx_date": recent,
                "disclosure_date": recent,
                "lag_days": 0,
            }
        ]
    )
    r_pop = client.get("/api/disclosures/congress")
    assert r_pop.status_code == 200
    assert r_pop.json()["available"] is True
    assert r_pop.json()["count"] == 1


def test_disclosures_convergence_and_timeline() -> None:
    _seed_disclosures()
    recent = (date.today() - timedelta(days=5)).isoformat()
    db.insert_congress_trades(
        [
            {
                "id": "cg-2",
                "source": "fmp",
                "disclosure_id": "ptr-2",
                "symbol": "AAPL",
                "member": "Rep Demo",
                "chamber": "House",
                "tx_type": "purchase",
                "amount_range": "$50,001 - $100,000",
                "tx_date": recent,
                "disclosure_date": recent,
            }
        ]
    )

    r_conv = client.get("/api/disclosures/convergence", params={"min_score": 3})
    assert r_conv.status_code == 200
    assert r_conv.json()["count"] == 1
    assert r_conv.json()["items"][0]["symbol"] == "AAPL"

    r_tl = client.get("/api/disclosures/AAPL/timeline", params={"period": "1y"})
    assert r_tl.status_code == 200
    tl = r_tl.json()
    assert len(tl["insider_markers"]) == 1
    assert len(tl["congress_markers"]) == 1
