"""Unit tests for quant.sec_client."""

from __future__ import annotations

import logging
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest
import requests

from src.stock_analysis.quant import sec_client
from src.stock_analysis.quant.sec_client import SecClient, normalize_cik


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: List[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _make_response(
    status_code: int = 200,
    json_data: Any = None,
    headers: Dict[str, str] | None = None,
) -> MagicMock:
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.json.return_value = json_data if json_data is not None else {}

    def _raise_for_status() -> None:
        if status_code >= 400:
            err = requests.HTTPError(f"HTTP {status_code}", response=resp)
            raise err

    resp.raise_for_status.side_effect = _raise_for_status
    return resp


def test_normalize_cik_valid_and_invalid() -> None:
    assert normalize_cik(320193) == "0000320193"
    assert normalize_cik("320193") == "0000320193"
    assert normalize_cik("CIK0000320193") == "0000320193"
    with pytest.raises(ValueError):
        normalize_cik("")
    with pytest.raises(ValueError):
        normalize_cik("abc")
    with pytest.raises(ValueError):
        normalize_cik("12345678901")


def test_sec_client_warns_on_default_email_and_sets_user_agent(caplog) -> None:
    sec_client._warned_default_email = False
    with caplog.at_level(logging.WARNING):
        client = SecClient(email="contact@example.com")
    assert client.user_agent == "EquityLens contact@example.com"
    assert any("SEC_EDGAR_EMAIL" in rec.message for rec in caplog.records)

    custom = SecClient(email="quant@firm.org", app_name="MyResearch")
    assert custom.user_agent == "MyResearch quant@firm.org"


def test_sec_client_rate_limits_and_uses_http_session() -> None:
    clock = _FakeClock(0.0)
    client = SecClient(
        rps=5.0,
        email="ops@firm.org",
        clock=clock.time,
        sleep_fn=clock.sleep,
    )
    ok_resp = _make_response(200, {"ok": True})

    with patch("src.stock_analysis.tools._http.SESSION.get", return_value=ok_resp) as m:
        assert client.get_json("https://data.sec.gov/test1") == {"ok": True}
        assert client.get_json("https://data.sec.gov/test2") == {"ok": True}
        assert client.get_json("https://data.sec.gov/test3") == {"ok": True}

    assert m.call_count == 3
    # At 5 req/s, spacing is 0.2s between request 1->2 and 2->3.
    assert clock.sleeps == [pytest.approx(0.2), pytest.approx(0.2)]
    headers = m.call_args.kwargs["headers"]
    assert headers["User-Agent"] == "EquityLens ops@firm.org"


def test_sec_client_retries_429_and_500() -> None:
    clock = _FakeClock(0.0)
    client = SecClient(
        rps=10.0,
        email="ops@firm.org",
        max_retries=2,
        clock=clock.time,
        sleep_fn=clock.sleep,
    )
    resp_429 = _make_response(429, headers={"Retry-After": "1.5"})
    resp_503 = _make_response(503)
    resp_200 = _make_response(200, {"fields": [], "data": []})

    with patch(
        "src.stock_analysis.tools._http.SESSION.get",
        side_effect=[resp_429, resp_503, resp_200],
    ) as m:
        payload = client.fetch_company_tickers_exchange()

    assert payload == {"fields": [], "data": []}
    assert m.call_count == 3
    # 429 waited Retry-After=1.5s; 503 waited exponential 1.0s (attempt=1).
    assert 1.5 in clock.sleeps
    assert 1.0 in clock.sleeps


def test_sec_client_raises_after_exhausting_retries() -> None:
    clock = _FakeClock(0.0)
    client = SecClient(
        rps=10.0,
        email="ops@firm.org",
        max_retries=1,
        clock=clock.time,
        sleep_fn=clock.sleep,
    )
    resp_500 = _make_response(500)

    with patch(
        "src.stock_analysis.tools._http.SESSION.get",
        side_effect=[resp_500, resp_500],
    ):
        with pytest.raises(requests.HTTPError):
            client.fetch_submissions(320193)
