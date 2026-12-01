"""Offline unit tests for 60-day convergence signal computation."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.disclosures.convergence import compute_convergence
from src.stock_analysis.web import db


def _seed_top_decile_snapshot(qdir: Path) -> None:
    snap_dir = qdir / "snapshots" / "daily"
    snap_dir.mkdir(parents=True, exist_ok=True)
    snap_path = snap_dir / "2026-12-01.parquet"
    df = pd.DataFrame(
        [
            {
                "security_id": "id-nvda",
                "ticker": "NVDA",
                "name": "NVIDIA Corp",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3674",
                "earnings_yield": 0.06,
                "fcf_yield": 0.05,
                "roe": 0.65,
                "roic": 0.55,
                "net_margin": 0.50,
                "revenue_growth_1y": 0.80,
                "current_ratio": 3.5,
                "return_6m": 0.35,
            },
            {
                "security_id": "id-aapl",
                "ticker": "AAPL",
                "name": "Apple Inc",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "earnings_yield": 0.03,
                "fcf_yield": 0.03,
                "roe": 0.30,
                "roic": 0.25,
                "net_margin": 0.22,
                "revenue_growth_1y": 0.05,
                "current_ratio": 1.1,
                "return_6m": 0.10,
            },
            {
                "security_id": "id-ibm",
                "ticker": "IBM",
                "name": "IBM Corp",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "7370",
                "earnings_yield": 0.02,
                "fcf_yield": 0.02,
                "roe": 0.12,
                "roic": 0.10,
                "net_margin": 0.12,
                "revenue_growth_1y": 0.02,
                "current_ratio": 0.9,
                "return_6m": 0.01,
            },
        ]
    )
    pq.write_table(pa.Table.from_pandas(df, preserve_index=False), snap_path)
    (qdir / "snapshots" / "latest.json").write_text(
        json.dumps({"date": "2026-12-01", "path": str(snap_path), "row_count": 3}),
        encoding="utf-8",
    )


def test_compute_convergence_four_families_and_graceful_no_snapshot() -> None:
    today = date(2026, 12, 1)
    recent = (today - timedelta(days=10)).isoformat()
    qdir = Path(settings.quant_data_dir)
    _seed_top_decile_snapshot(qdir)

    # 1. Insider cluster: NVDA C-suite $150k buy; AAPL 2 distinct officers small buys
    db.insert_insider_trades(
        [
            {
                "id": "ins-1",
                "accession_no": "0001-26-000001",
                "line_no": 1,
                "symbol": "NVDA",
                "issuer_cik": "0001045810",
                "insider_name": "Huang Jen Hsun",
                "role_bucket": "CEO",
                "tx_code": "P",
                "is_open_market": True,
                "shares": 1000,
                "price": 150.0,
                "usd_value": 150000.0,
                "tx_date": recent,
                "filed_date": recent,
            },
            {
                "id": "ins-2",
                "accession_no": "0001-26-000002",
                "line_no": 1,
                "symbol": "AAPL",
                "issuer_cik": "0000320193",
                "insider_name": "Officer A",
                "role_bucket": "Officer",
                "tx_code": "P",
                "is_open_market": True,
                "shares": 100,
                "price": 200.0,
                "usd_value": 20000.0,
                "tx_date": recent,
                "filed_date": recent,
            },
            {
                "id": "ins-3",
                "accession_no": "0001-26-000003",
                "line_no": 1,
                "symbol": "AAPL",
                "issuer_cik": "0000320193",
                "insider_name": "Officer B",
                "role_bucket": "CFO",
                "tx_code": "P",
                "is_open_market": True,
                "shares": 100,
                "price": 200.0,
                "usd_value": 20000.0,
                "tx_date": recent,
                "filed_date": recent,
            },
        ]
    )

    # 2. Super-investor 13F new position for NVDA
    db.upsert_super_investor_holdings(
        [
            {
                "id": "h-1",
                "manager_cik": "0001536411",
                "manager_name": "Duquesne Family Office",
                "report_date": "2026-09-30",
                "filed_date": recent,
                "cusip": "67066G104",
                "symbol": "NVDA",
                "issuer_name": "NVIDIA CORP",
                "shares": 100000,
                "value_usd": 15000000.0,
                "weight_pct": 5.0,
                "action": "new",
            }
        ]
    )

    # 3. Congress purchase for NVDA
    db.insert_congress_trades(
        [
            {
                "id": "c-1",
                "source": "fmp",
                "disclosure_id": "ptr-nvda-1",
                "symbol": "NVDA",
                "member": "Sen Test",
                "chamber": "Senate",
                "tx_type": "purchase",
                "amount_range": "$50,001 - $100,000",
                "tx_date": recent,
                "disclosure_date": recent,
            }
        ]
    )

    results = compute_convergence(as_of_date=today, data_dir=qdir)
    by_sym = {r["symbol"]: r for r in results}

    assert by_sym["NVDA"]["score"] == 4
    assert by_sym["NVDA"]["quant_flag"] is True
    assert by_sym["NVDA"]["evidence"]["insider_trade_ids"] == ["ins-1"]
    assert by_sym["NVDA"]["evidence"]["holding_ids"] == ["h-1"]
    assert by_sym["NVDA"]["evidence"]["congress_trade_ids"] == ["c-1"]
    assert by_sym["AAPL"]["score"] == 1  # insider cluster only (2 officers)
    assert "IBM" not in by_sym

    persisted = db.list_convergence_signals(as_of_date=today.isoformat(), min_score=2)
    assert [p["symbol"] for p in persisted] == ["NVDA"]

    # Without snapshot, quant_flag degrades to False while remaining families score
    no_snap = compute_convergence(as_of_date=today, data_dir=qdir / "missing")
    nvda_no_snap = next(r for r in no_snap if r["symbol"] == "NVDA")
    assert nvda_no_snap["score"] == 3
    assert nvda_no_snap["quant_flag"] is False
