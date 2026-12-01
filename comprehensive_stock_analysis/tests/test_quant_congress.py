"""Offline unit tests for provider-gated Congress STOCK Act tracker."""

from __future__ import annotations

from unittest.mock import MagicMock

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.disclosures.congress import (
    congress_provider_configured,
    parse_amount_range,
    sync_congress_trades,
)
from src.stock_analysis.web import db


def test_parse_amount_range_variants() -> None:
    assert parse_amount_range("$15,001 - $50,000") == (15001.0, 50000.0)
    assert parse_amount_range("$1,000,001 - $5,000,000") == (1000001.0, 5000000.0)
    assert parse_amount_range("Over $50,000,000") == (50000000.0, None)
    assert parse_amount_range("") == (None, None)


def test_sync_congress_degrades_cleanly_when_keyless(monkeypatch) -> None:
    monkeypatch.setattr(settings, "fmp_api_key", "")
    assert congress_provider_configured() is False

    called = []

    def fail_if_called(*args, **kwargs):
        called.append(args)
        raise AssertionError("No HTTP call should happen when keyless")

    monkeypatch.setattr("src.stock_analysis.tools._http.SESSION.get", fail_if_called)
    res = sync_congress_trades()
    assert res == {"available": False, "inserted": 0}
    assert called == []


def test_sync_congress_persists_fmp_payload_and_deduplicates(monkeypatch) -> None:
    monkeypatch.setattr(settings, "fmp_api_key", "fmp-test-key")
    assert congress_provider_configured() is True

    senate_rows = [
        {
            "symbol": "NVDA",
            "firstName": "Jane",
            "lastName": "Doe",
            "type": "Purchase",
            "amount": "$50,001 - $100,000",
            "owner": "Self",
            "transactionDate": "2026-11-01",
            "disclosureDate": "2026-11-16",
            "link": "https://efdsearch.senate.gov/ptr/123",
        }
    ]
    house_rows = [
        {
            "symbol": "AAPL",
            "representative": "John Smith",
            "type": "Sale (Full)",
            "amount": "$15,001 - $50,000",
            "owner": "Spouse",
            "transactionDate": "2026-11-05",
            "disclosureDate": "2026-11-19",
            "link": "https://disclosures-clerk.house.gov/ptr/456",
        }
    ]

    def fake_get(url, params=None, headers=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        if "senate" in url:
            resp.json.return_value = senate_rows
        else:
            resp.json.return_value = house_rows
        return resp

    monkeypatch.setattr("src.stock_analysis.tools._http.SESSION.get", fake_get)

    res1 = sync_congress_trades(limit=50)
    assert res1 == {"available": True, "inserted": 2}

    # Re-running with identical disclosures inserts 0 duplicates
    res2 = sync_congress_trades(limit=50)
    assert res2 == {"available": True, "inserted": 0}

    nvda = db.list_congress_trades(symbol="NVDA")
    assert len(nvda) == 1
    assert nvda[0]["tx_type"] == "purchase"
    assert nvda[0]["amount_low"] == 50001.0
    assert nvda[0]["amount_high"] == 100000.0
    assert nvda[0]["lag_days"] == 15
