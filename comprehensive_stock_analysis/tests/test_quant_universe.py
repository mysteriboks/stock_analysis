"""Unit tests for quant settings and quant.universe."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import duckdb
import pytest
import requests

from src.stock_analysis.config.settings import PROJECT_ROOT, Settings, settings
from src.stock_analysis.quant.sec_client import SecClient
from src.stock_analysis.quant.universe import (
    SECURITY_MASTER_SCHEMA,
    build_universe,
    fetch_index_constituents,
    is_excluded_ticker,
    load_security_master,
)


def _mock_json_response(payload: dict) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = 200
    resp.headers = {}
    resp.json.return_value = payload
    resp.raise_for_status.return_value = None
    return resp


def _mock_html_response(html_text: str) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = 200
    resp.headers = {}
    resp.text = html_text
    resp.raise_for_status.return_value = None
    return resp


def test_quant_settings_defaults_and_validators(monkeypatch) -> None:
    monkeypatch.delenv("QUANT_DATA_DIR", raising=False)
    s = Settings(QUANT_DATA_DIR="data/quant")
    assert Path(s.quant_data_dir) == (PROJECT_ROOT / "data" / "quant").resolve()
    assert s.quant_universe_indices == "SP500,NDX"
    assert s.sec_rate_limit_rps == 8.0

    with pytest.raises(ValueError):
        Settings(SEC_RATE_LIMIT_RPS=0)
    with pytest.raises(ValueError):
        Settings(SEC_RATE_LIMIT_RPS=10.5)


def test_is_excluded_ticker_filters_spacs_and_non_common() -> None:
    assert is_excluded_ticker("SPAC", "Blank Check Corp", sic="6770") is True
    assert is_excluded_ticker("ACME.WS", "Acme Corp") is True
    assert is_excluded_ticker("ACME-WT", "Acme Corp") is True
    assert is_excluded_ticker("BAC-P", "Bank of America") is True
    assert is_excluded_ticker("ACMEW", "Acme Corp Warrants") is True
    assert is_excluded_ticker("AAPL", "Apple Inc.", sic="3571") is False


def test_build_universe_sp500_and_ndx_union_dedup_and_dot_dash() -> None:
    sp500_html = """
    <table id="constituents">
      <tr><th>Symbol</th><th>Security</th></tr>
      <tr><td>AAPL</td><td>Apple Inc.</td></tr>
      <tr><td>BRK.B</td><td>Berkshire Hathaway</td></tr>
      <tr><td>JPM</td><td>JPMorgan Chase</td></tr>
    </table>
    """
    ndx_html = """
    <table id="constituents">
      <tr><th>Ticker</th><th>Company</th></tr>
      <tr><td>AAPL</td><td>Apple Inc.</td></tr>
      <tr><td>NVDA</td><td>NVIDIA Corp</td></tr>
    </table>
    """
    sec_payload = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [320193, "Apple Inc.", "AAPL", "Nasdaq"],
            [1067983, "BERKSHIRE HATHAWAY INC", "BRK-B", "NYSE"],
            [19617, "JPMORGAN CHASE & CO", "JPM", "NYSE"],
            [1045810, "NVIDIA CORP", "NVDA", "Nasdaq"],
            [999999, "OUTSIDE INDEX CORP", "OUTS", "NYSE"],
        ],
    }

    def _fake_get(url: str, **_kwargs):
        if "S%26P_500" in url:
            return _mock_html_response(sp500_html)
        if "Nasdaq-100" in url:
            return _mock_html_response(ndx_html)
        if "company_tickers_exchange.json" in url:
            return _mock_json_response(sec_payload)
        raise AssertionError(f"Unexpected URL: {url}")

    client = SecClient(rps=10.0, email="ops@firm.org", sleep_fn=lambda _: None)
    with patch("src.stock_analysis.tools._http.SESSION.get", side_effect=_fake_get):
        df = build_universe(client, as_of=date(2026, 11, 30))

    assert len(df) == 4
    by_ticker = df.set_index("ticker")
    assert by_ticker.loc["AAPL", "indices"] == "SP500,NDX"
    assert by_ticker.loc["BRK-B", "indices"] == "SP500"
    assert by_ticker.loc["JPM", "indices"] == "SP500"
    assert by_ticker.loc["NVDA", "indices"] == "NDX"
    assert "OUTS" not in by_ticker.index
    assert by_ticker.loc["AAPL", "cik"] == "0000320193"

    # Verify round-trip read and DuckDB query over Parquet.
    loaded = load_security_master()
    assert len(loaded) == 4
    parquet_path = Path(settings.quant_data_dir) / "security_master.parquet"
    import pyarrow.parquet as pq

    assert pq.read_schema(parquet_path).equals(SECURITY_MASTER_SCHEMA)
    rows = duckdb.sql(
        f"SELECT ticker, indices FROM read_parquet('{parquet_path}') ORDER BY ticker"
    ).fetchall()
    assert rows[0] == ("AAPL", "SP500,NDX")


def test_build_universe_exchange_fallback_and_identity_lifecycle() -> None:
    day1_payload = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [1326801, "Meta Platforms Inc", "FB", "Nasdaq"],
            [1652044, "Alphabet Inc.", "GOOG", "Nasdaq"],
            [1652044, "Alphabet Inc.", "GOOGL", "Nasdaq"],
            [777777, "Some SPAC Inc", "SPAC", "Nasdaq"],
            [888888, "Warrant Example", "ACME.WS", "Nasdaq"],
            [999999, "OTC Name", "OTCX", "OTC"],
            [111111, "Dropped Co", "DROP", "Nasdaq"],
        ],
    }
    day2_payload = {
        "fields": ["cik", "name", "ticker", "exchange"],
        "data": [
            [1326801, "Meta Platforms Inc", "META", "Nasdaq"],
            [1652044, "Alphabet Inc.", "GOOG", "Nasdaq"],
            [1652044, "Alphabet Inc.", "GOOGL", "Nasdaq"],
        ],
    }
    submissions_by_cik = {
        "0000777777": {"sic": "6770"},
        "0001326801": {"sic": "7370"},
        "0001652044": {"sic": "7370"},
        "0000111111": {"sic": "3571"},
    }

    payload_ref = [day1_payload]

    def _fake_get(url: str, **_kwargs):
        if "company_tickers_exchange.json" in url:
            return _mock_json_response(payload_ref[0])
        for cik, sub in submissions_by_cik.items():
            if f"CIK{cik}.json" in url:
                return _mock_json_response(sub)
        raise AssertionError(f"Unexpected URL: {url}")

    client = SecClient(rps=10.0, email="ops@firm.org", sleep_fn=lambda _: None)
    with patch("src.stock_analysis.tools._http.SESSION.get", side_effect=_fake_get):
        df1 = build_universe(
            client,
            indices=[],
            exchanges=["Nasdaq"],
            as_of=date(2026, 11, 29),
            fetch_sic=True,
        )

    assert set(df1["ticker"]) == {"FB", "GOOG", "GOOGL", "DROP"}
    fb_id = df1.loc[df1["ticker"] == "FB", "security_id"].iloc[0]
    goog_id = df1.loc[df1["ticker"] == "GOOG", "security_id"].iloc[0]
    googl_id = df1.loc[df1["ticker"] == "GOOGL", "security_id"].iloc[0]
    assert goog_id != googl_id

    payload_ref[0] = day2_payload
    with patch("src.stock_analysis.tools._http.SESSION.get", side_effect=_fake_get):
        df2 = build_universe(
            client,
            indices=[],
            exchanges=["Nasdaq"],
            as_of=date(2026, 11, 30),
            fetch_sic=True,
        )

    meta_row = df2[df2["ticker"] == "META"].iloc[0]
    assert meta_row["security_id"] == fb_id
    assert meta_row["first_seen"] == date(2026, 11, 29)
    assert meta_row["last_seen"] == date(2026, 11, 30)
    assert bool(meta_row["active"]) is True

    assert df2.loc[df2["ticker"] == "GOOG", "security_id"].iloc[0] == goog_id
    assert df2.loc[df2["ticker"] == "GOOGL", "security_id"].iloc[0] == googl_id

    drop_row = df2[df2["ticker"] == "DROP"].iloc[0]
    assert bool(drop_row["active"]) is False
    assert drop_row["last_seen"] == date(2026, 11, 29)


def test_fetch_index_constituents_falls_back_to_seed_on_network_error() -> None:
    with patch(
        "src.stock_analysis.tools._http.SESSION.get",
        side_effect=requests.ConnectionError("offline"),
    ):
        constituents = fetch_index_constituents(["SP500", "NDX"])

    assert "AAPL" in constituents["SP500"]
    assert "BRK-B" in constituents["SP500"]
    assert "NVDA" in constituents["NDX"]
