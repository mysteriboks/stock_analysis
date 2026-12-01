"""Unit tests for quant.snapshot, quant.pipeline, CLI, and scheduler integration."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import duckdb
import pandas as pd
import requests

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.__main__ import main as quant_cli_main
from src.stock_analysis.quant.pipeline import run_pipeline
from src.stock_analysis.quant.sec_client import SecClient
from src.stock_analysis.quant.snapshot import (
    build_snapshot,
    get_latest_snapshot_meta,
    get_symbol_snapshot,
    prune_snapshots,
)
from src.stock_analysis.web import db, scheduler


def _mock_json_resp(payload: dict) -> MagicMock:
    r = MagicMock(spec=requests.Response)
    r.status_code = 200
    r.headers = {}
    r.json.return_value = payload
    r.raise_for_status.return_value = None
    return r


def test_pipeline_end_to_end_and_failed_gate_preserves_latest_json(capsys) -> None:
    sec_tickers = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [[320193, "Apple Inc.", "AAPL", "Nasdaq"]],
    }
    companyfacts = {
        "cik": 320193,
        "facts": {
            "us-gaap": {
                "Revenues": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 400_000_000_000.0,
                                "accn": "0001-26-0001",
                                "fy": 2025,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-02-01",
                            }
                        ]
                    }
                },
                "NetIncomeLoss": {
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-12-31",
                                "val": 100_000_000_000.0,
                                "accn": "0001-26-0001",
                                "fy": 2025,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-02-01",
                            }
                        ]
                    }
                },
                "Assets": {
                    "units": {
                        "USD": [
                            {
                                "end": "2025-12-31",
                                "val": 350_000_000_000.0,
                                "accn": "0001-26-0001",
                                "fy": 2025,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-02-01",
                            }
                        ]
                    }
                },
                "CommonStockSharesOutstanding": {
                    "units": {
                        "shares": [
                            {
                                "end": "2025-12-31",
                                "val": 15_000_000_000.0,
                                "accn": "0001-26-0001",
                                "fy": 2025,
                                "fp": "FY",
                                "form": "10-K",
                                "filed": "2026-02-01",
                            }
                        ]
                    }
                },
            }
        },
    }

    idx = pd.to_datetime(["2026-11-27", "2026-11-30"])
    yf_df = pd.DataFrame(
        {
            "Open": [220.0, 222.0],
            "High": [225.0, 226.0],
            "Low": [219.0, 221.0],
            "Close": [223.0, 225.0],
            "Adj Close": [223.0, 225.0],
            "Volume": [50_000_000, 55_000_000],
            "Dividends": [0.0, 0.0],
            "Stock Splits": [0.0, 0.0],
        },
        index=idx,
    )

    def _fake_get(url: str, **_kwargs):
        if "company_tickers_exchange.json" in url:
            return _mock_json_resp(sec_tickers)
        if "companyfacts" in url:
            return _mock_json_resp(companyfacts)
        if "submissions" in url:
            return _mock_json_resp(
                {
                    "filings": {
                        "recent": {"form": ["10-K"], "filingDate": ["2026-02-01"]}
                    }
                }
            )
        raise requests.ConnectionError("wiki offline -> seed fallback")

    client = SecClient(rps=10.0, email="ops@firm.org", sleep_fn=lambda _: None)
    with patch("src.stock_analysis.tools._http.SESSION.get", side_effect=_fake_get):
        with patch("src.stock_analysis.quant.prices.yf.download", return_value=yf_df):
            res = run_pipeline(
                as_of_date=date(2026, 11, 30),
                incremental=False,
                sec_client=client,
                min_rows=1,
            )

    assert res["quality"]["passed"] is True
    meta = get_latest_snapshot_meta()
    assert meta is not None
    assert meta["date"] == "2026-11-30"

    sym_snap = get_symbol_snapshot("AAPL")
    assert sym_snap is not None
    assert sym_snap["freshness"]["price_as_of"] == "2026-11-30"
    assert sym_snap["freshness"]["latest_filing_date"] == "2026-02-01"

    # DuckDB view queries cleanly
    duck_path = Path(settings.quant_data_dir) / "quant.duckdb"
    conn = duckdb.connect(str(duck_path), read_only=True)
    try:
        rows = conn.execute("SELECT ticker FROM latest_snapshot").fetchall()
    finally:
        conn.close()
    assert rows == [("AAPL",)]

    # CLI status prints latest snapshot
    assert quant_cli_main(["status"]) == 0
    captured = json.loads(capsys.readouterr().out)
    assert captured["latest_snapshot"]["date"] == "2026-11-30"

    # Fail a quality gate (min_rows=100) and verify latest.json is untouched + alert
    _snap_fail, fail_report = build_snapshot(
        as_of_date=date(2026, 12, 1),
        min_rows=100,
    )
    assert fail_report.passed is False
    assert get_latest_snapshot_meta()["date"] == "2026-11-30"
    alerts = db.list_alerts()
    assert any(a["symbol"] == "__QUANT__" for a in alerts)


def test_prune_snapshots_keeps_30_daily_and_all_month_ends() -> None:
    daily_dir = Path(settings.quant_data_dir) / "snapshots" / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    # 45 consecutive days across two months
    start = date(2026, 10, 15)
    for i in range(45):
        dt = start + timedelta(days=i)
        (daily_dir / f"{dt.isoformat()}.parquet").write_bytes(b"PAR1")

    removed = prune_snapshots(keep_daily=30)
    remaining = {p.stem for p in daily_dir.glob("*.parquet")}
    assert removed > 0
    assert "2026-10-31" in remaining  # month-end preserved even though >30 days old
    assert len(remaining) >= 30


def test_scheduler_registers_internal_quant_job() -> None:
    scheduler.stop()
    try:
        scheduler.start()
        assert scheduler._scheduler is not None
        job = scheduler._scheduler.get_job(scheduler._QUANT_SNAPSHOT_JOB_ID)
        assert job is not None
    finally:
        scheduler.stop()
