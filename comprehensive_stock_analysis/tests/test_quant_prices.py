"""Unit tests for quant.prices and PolygonProvider.get_grouped_daily."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
import pyarrow.parquet as pq
import requests

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.prices import (
    CORP_ACTIONS_SCHEMA,
    PRICES_SCHEMA,
    backfill_prices,
    load_corp_actions,
    load_prices,
    update_prices,
)
from src.stock_analysis.tools.providers.polygon import PolygonProvider


def _sample_universe() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"security_id": "id-aapl", "ticker": "AAPL", "active": True},
            {"security_id": "id-msft", "ticker": "MSFT", "active": True},
        ]
    )


def test_update_prices_yfinance_partitions_and_corp_actions() -> None:
    idx = pd.to_datetime(["2025-12-31", "2026-01-02"])
    cols = pd.MultiIndex.from_product(
        [
            ["AAPL", "MSFT"],
            [
                "Open",
                "High",
                "Low",
                "Close",
                "Adj Close",
                "Volume",
                "Dividends",
                "Stock Splits",
            ],
        ]
    )
    data = [
        [
            180.0,
            182.0,
            179.0,
            181.0,
            180.5,
            1000,
            0.25,
            0.0,
            400.0,
            405.0,
            398.0,
            402.0,
            402.0,
            2000,
            0.0,
            0.0,
        ],
        [
            181.0,
            185.0,
            180.0,
            184.0,
            184.0,
            1200,
            0.0,
            2.0,
            403.0,
            408.0,
            401.0,
            407.0,
            407.0,
            2100,
            0.0,
            0.0,
        ],
    ]
    mock_raw = pd.DataFrame(data, index=idx, columns=cols)

    with patch("src.stock_analysis.quant.prices.yf.download", return_value=mock_raw):
        res = backfill_prices(
            _sample_universe(), years=1, as_of_date=date(2026, 1, 2), chunk_size=10
        )

    assert res["source"] == "yfinance"
    assert res["years_written"] == 2
    assert res["rows_written"] == 4
    assert res["corp_actions"] == 2

    p2025 = Path(settings.quant_data_dir) / "prices" / "year=2025.parquet"
    p2026 = Path(settings.quant_data_dir) / "prices" / "year=2026.parquet"
    assert p2025.exists() and p2026.exists()
    assert pq.read_schema(p2025).equals(PRICES_SCHEMA)

    corp_path = Path(settings.quant_data_dir) / "corp_actions.parquet"
    assert pq.read_schema(corp_path).equals(CORP_ACTIONS_SCHEMA)

    loaded = load_prices(years=[2026], security_ids=["id-aapl"])
    assert len(loaded) == 1
    assert loaded.iloc[0]["close"] == 184.0

    actions = load_corp_actions()
    assert set(actions["type"]) == {"dividend", "split"}


def test_polygon_grouped_daily_and_update_prices(monkeypatch) -> None:
    monkeypatch.setattr(settings, "polygon_api_key", "test-poly-key")
    resp = MagicMock(spec=requests.Response)
    resp.status_code = 200
    resp.headers = {}
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "results": [
            {"T": "AAPL", "o": 190.0, "h": 192.0, "l": 189.0, "c": 191.5, "v": 5000},
            {"T": "OTHER", "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.5, "v": 100},
        ]
    }

    with patch("src.stock_analysis.tools._http.SESSION.get", return_value=resp):
        provider = PolygonProvider("test-poly-key")
        grouped = provider.get_grouped_daily("2026-01-05")
        assert grouped["bars"]["AAPL"]["close"] == 191.5

        res = update_prices(
            _sample_universe(),
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 5),
        )

    assert res["source"] == "polygon"
    assert res["rows_written"] == 1
    loaded = load_prices(years=[2026])
    assert loaded.iloc[0]["close"] == 191.5
