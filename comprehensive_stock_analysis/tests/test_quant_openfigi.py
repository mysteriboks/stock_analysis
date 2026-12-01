"""Offline tests for OpenFIGI batched CUSIP mapping and permanent SQLite cache."""

from __future__ import annotations

from unittest.mock import MagicMock

from src.stock_analysis.config.settings import settings
from src.stock_analysis.quant.disclosures.openfigi import resolve_cusips
from src.stock_analysis.web import db


def _mock_resp(status_code: int, payload: object) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload
    return resp


def test_resolve_cusips_batches_caches_and_prefers_us_common(monkeypatch) -> None:
    monkeypatch.setattr(settings, "openfigi_api_key", "figi-test-key")
    posts = []

    def fake_post(url, json=None, headers=None, timeout=None):
        posts.append((url, json, headers))
        # First call returns 429, second succeeds
        if len(posts) == 1:
            return _mock_resp(429, {})
        return _mock_resp(
            200,
            [
                {
                    "data": [
                        {
                            "ticker": "AAPL.L",
                            "exchCode": "LN",
                            "securityType2": "Common Stock",
                            "marketSector": "Equity",
                            "name": "APPLE INC",
                        },
                        {
                            "ticker": "AAPL",
                            "exchCode": "US",
                            "securityType2": "Common Stock",
                            "marketSector": "Equity",
                            "name": "APPLE INC",
                        },
                    ]
                },
                {"error": "No identifier found."},
            ],
        )

    monkeypatch.setattr("src.stock_analysis.tools._http.SESSION.post", fake_post)
    sleeps = []

    res = resolve_cusips(
        ["037833100", "999999999", "037833100"],
        sleep_fn=sleeps.append,
    )
    assert res == {"037833100": "AAPL", "999999999": None}
    assert sleeps == [1.0]
    assert posts[0][2]["X-OPENFIGI-APIKEY"] == "figi-test-key"

    # Subsequent call hits SQLite cache for BOTH mapped and verified unmapped CUSIPs
    posts.clear()
    res2 = resolve_cusips(["037833100", "999999999"])
    assert res2 == {"037833100": "AAPL", "999999999": None}
    assert posts == []
    assert db.get_cusip_mappings(["037833100", "999999999"]) == {
        "037833100": "AAPL",
        "999999999": None,
    }
