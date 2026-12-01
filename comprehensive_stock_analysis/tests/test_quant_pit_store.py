"""Tests for point-in-time month-end Parquet partitions and benchmarks."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from src.stock_analysis.quant.backtest.pit_store import (
    build_benchmarks,
    build_pit_monthly_partitions,
    load_benchmarks,
    load_pit_months,
)
from src.stock_analysis.quant.prices import PRICES_SCHEMA
from src.stock_analysis.quant.sec_facts import FACTS_SCHEMA
from src.stock_analysis.quant.universe import SECURITY_MASTER_SCHEMA


def _seed_pit_fixtures(qdir: Path) -> None:
    qdir.mkdir(parents=True, exist_ok=True)
    sm = pd.DataFrame(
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
                "first_seen": date(2024, 1, 1),
                "last_seen": date(2026, 12, 1),
                "delist_reason": None,
            },
            {
                "security_id": "id-delist",
                "ticker": "GONE",
                "cik": "0000999999",
                "name": "Gone Corp",
                "exchange": "NYSE",
                "indices": None,
                "sic": "3571",
                "asset_type": "equity",
                "active": False,
                "first_seen": date(2024, 1, 1),
                "last_seen": date(2026, 2, 15),
                "delist_reason": "delist_bankrupt",
            },
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(sm, schema=SECURITY_MASTER_SCHEMA, preserve_index=False),
        qdir / "security_master.parquet",
    )

    # Prices across Jan–Mar 2026
    p_rows = []
    cur = date(2025, 11, 1)
    while cur <= date(2026, 3, 31):
        if cur.weekday() < 5:
            p_rows.append(
                {
                    "security_id": "id-aapl",
                    "date": cur,
                    "open": 100.0,
                    "high": 102.0,
                    "low": 99.0,
                    "close": 100.0,
                    "adj_close": 100.0,
                    "volume": 2_000_000,
                }
            )
            if cur <= date(2026, 2, 15):
                p_rows.append(
                    {
                        "security_id": "id-delist",
                        "date": cur,
                        "open": 50.0,
                        "high": 51.0,
                        "low": 49.0,
                        "close": 50.0,
                        "adj_close": 50.0,
                        "volume": 500_000,
                    }
                )
        cur += timedelta(days=1)
    (qdir / "prices").mkdir(parents=True, exist_ok=True)
    pq.write_table(
        pa.Table.from_pandas(
            pd.DataFrame(p_rows), schema=PRICES_SCHEMA, preserve_index=False
        ),
        qdir / "prices" / "year=2025.parquet",
    )
    pq.write_table(
        pa.Table.from_pandas(
            pd.DataFrame(p_rows), schema=PRICES_SCHEMA, preserve_index=False
        ),
        qdir / "prices" / "year=2026.parquet",
    )

    # XBRL facts: initial FY2025 revenue=100B (filed 2026-01-15),
    # restatement to 999B filed 2026-02-20 -> MUST be invisible in 2026-01!
    (qdir / "facts").mkdir(parents=True, exist_ok=True)
    aapl_facts = pd.DataFrame(
        [
            {
                "cik": "0000320193",
                "tag": "Revenues",
                "taxonomy": "us-gaap",
                "unit": "USD",
                "fy": 2025,
                "fp": "FY",
                "form": "10-K",
                "period_start": date(2025, 1, 1),
                "period_end": date(2025, 12, 31),
                "value": 100_000_000_000.0,
                "filed": date(2026, 1, 15),
                "accn": "0001-26-1",
            },
            {
                "cik": "0000320193",
                "tag": "Revenues",
                "taxonomy": "us-gaap",
                "unit": "USD",
                "fy": 2025,
                "fp": "FY",
                "form": "10-K/A",
                "period_start": date(2025, 1, 1),
                "period_end": date(2025, 12, 31),
                "value": 999_000_000_000.0,
                "filed": date(2026, 2, 20),
                "accn": "0001-26-2",
            },
            {
                "cik": "0000320193",
                "tag": "EntityCommonStockSharesOutstanding",
                "taxonomy": "dei",
                "unit": "shares",
                "fy": 2025,
                "fp": "FY",
                "form": "10-K",
                "period_start": None,
                "period_end": date(2025, 12, 31),
                "value": 1_000_000_000.0,
                "filed": date(2026, 1, 15),
                "accn": "0001-26-1",
            },
        ]
    )
    pq.write_table(
        pa.Table.from_pandas(aapl_facts, schema=FACTS_SCHEMA, preserve_index=False),
        qdir / "facts" / "cik=0000320193.parquet",
    )


def test_build_pit_enforces_zero_lookahead_and_delisted_inclusion(
    tmp_path: Path,
) -> None:
    qdir = tmp_path / "quant"
    _seed_pit_fixtures(qdir)

    res = build_pit_monthly_partitions(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 3, 31),
        data_dir=qdir,
        apply_liquidity_gate=False,
    )
    assert res["months_written"] == 3

    loaded = load_pit_months(data_dir=qdir)
    assert sorted(loaded.keys()) == ["2026-01", "2026-02", "2026-03"]

    # Jan includes GONE (delisted Feb 15) and sees pre-restatement revenue (100B)
    jan = loaded["2026-01"]
    assert set(jan["ticker"]) == {"AAPL", "GONE"}
    aapl_jan_rev = float(jan.loc[jan["ticker"] == "AAPL", "revenue_ttm"].iloc[0])
    assert aapl_jan_rev == 100_000_000_000.0

    # Feb & Mar exclude GONE (last_seen < Feb 28) and see restatement 999B
    feb = loaded["2026-02"]
    assert set(feb["ticker"]) == {"AAPL"}
    aapl_feb_rev = float(feb.loc[feb["ticker"] == "AAPL", "revenue_ttm"].iloc[0])
    assert aapl_feb_rev == 999_000_000_000.0


def test_build_benchmarks_offline_mock(monkeypatch, tmp_path: Path) -> None:
    qdir = tmp_path / "quant"
    spy_mock = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"]),
            "Close": [500.0, 505.0, 510.0],
            "Adj Close": [500.0, 505.0, 510.0],
        }
    ).set_index("Date")
    monkeypatch.setattr(
        "src.stock_analysis.quant.backtest.pit_store.yf.download",
        lambda *a, **k: spy_mock,
    )
    resp = MagicMock()
    resp.status_code = 200
    resp.text = "DATE,DTB3\n2026-01-02,4.5\n2026-01-05,4.5\n"
    monkeypatch.setattr("src.stock_analysis.tools._http.get", lambda *a, **k: resp)

    df = build_benchmarks(data_dir=qdir, years=1)
    assert len(df) == 3
    assert abs(float(df["tbill_annual_pct"].iloc[-1]) - 4.5) < 1e-6

    reloaded = load_benchmarks(qdir)
    assert len(reloaded) == 3
