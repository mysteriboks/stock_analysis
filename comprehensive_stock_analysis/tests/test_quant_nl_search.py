"""Unit tests for isolated LLM limiter and NL-to-Filter search."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from src.stock_analysis import llm_budget
from src.stock_analysis.quant.llm_isolated import (
    HourlyCallLimiter,
    RateLimitExceededError,
)
from src.stock_analysis.quant.nl_search import (
    NLSearchValidationError,
    execute_nl_search,
)


def _sample_snapshot() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "ticker": "AAPL",
                "name": "Apple Inc.",
                "sector": "Technology",
                "market_cap": 3_000_000_000_000.0,
                "close_price": 220.0,
                "pe_ratio": 30.0,
                "roic": 0.45,
                "net_insider_buy_90d": 0.0,
            },
            {
                "ticker": "MSFT",
                "name": "Microsoft Corporation",
                "sector": "Technology",
                "market_cap": 3_100_000_000_000.0,
                "close_price": 430.0,
                "pe_ratio": 32.0,
                "roic": 0.30,
                "net_insider_buy_90d": 250_000.0,
            },
            {
                "ticker": "XOM",
                "name": "Exxon Mobil",
                "sector": "Energy",
                "market_cap": 450_000_000_000.0,
                "close_price": 110.0,
                "pe_ratio": 13.0,
                "roic": 0.14,
                "net_insider_buy_90d": 0.0,
            },
        ]
    )


def test_nl_search_fast_path_zero_llm_calls() -> None:
    df = _sample_snapshot()
    calls = 0

    def _boom(_s: str, _u: str) -> str:
        nonlocal calls
        calls += 1
        raise AssertionError("LLM must not be called on fast path")

    r_ticker = execute_nl_search("AAPL", df, completion_fn=_boom)
    assert r_ticker["path"] == "fast_path"
    assert [i["ticker"] for i in r_ticker["items"]] == ["AAPL"]

    r_sector = execute_nl_search("tech", df, completion_fn=_boom)
    assert r_sector["path"] == "fast_path"
    assert r_sector["count"] == 2

    r_preset = execute_nl_search("Magic Formula", df, completion_fn=_boom)
    assert r_preset["path"] == "fast_path"
    assert r_preset["ast"]["preset_id"] == "magic_formula"
    assert calls == 0


def test_nl_search_llm_repair_retry_and_budget_isolation() -> None:
    df = _sample_snapshot()
    budget_before = llm_budget.used()
    bad_payload = json.dumps(
        {
            "intent": "filter",
            "conditions": [{"metric_id": "not_a_real_metric", "op": ">", "value": 0.2}],
        }
    )
    responses = iter(
        [
            bad_payload,
            json.dumps(
                {
                    "intent": "filter",
                    "sectors": ["Technology"],
                    "conditions": [{"metric_id": "roic", "op": ">", "value": 0.25}],
                    "tracker_conditions": {"net_insider_buy_90d_min": 100000},
                    "explanation": "Tech stocks with ROIC > 25% and insider buying",
                }
            ),
        ]
    )

    res = execute_nl_search(
        "tech stocks with roic over 25% and insider buying",
        df,
        completion_fn=lambda _s, _u: next(responses),
    )
    assert res["path"] == "llm"
    assert [i["ticker"] for i in res["items"]] == ["MSFT"]
    assert len(res["chips"]) >= 3
    # Never touches CrewAI global llm_budget
    assert llm_budget.used() == budget_before


def test_nl_search_double_failure_raises_validation_error() -> None:
    df = _sample_snapshot()
    logs = []

    with pytest.raises(NLSearchValidationError):
        execute_nl_search(
            "nonsense query",
            df,
            completion_fn=lambda _s, _u: "not valid json",
            log_fn=lambda **kw: logs.append(kw),
        )
    assert len(logs) == 1
    assert logs[0]["status"] == "validation_failed"


def test_hourly_call_limiter_enforces_cap() -> None:
    lim = HourlyCallLimiter(max_calls_per_hour=2)
    assert lim.acquire() == 1
    assert lim.acquire() == 2
    with pytest.raises(RateLimitExceededError):
        lim.acquire()
    lim.reset()
    assert lim.used_last_hour() == 0
