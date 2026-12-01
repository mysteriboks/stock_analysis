"""Unit & benchmark tests for the PIT backtest engine."""

from __future__ import annotations

import time
from datetime import date, timedelta
from typing import Dict, List

import numpy as np
import pandas as pd
import pytest

from src.stock_analysis.quant.backtest.engine import run_backtest
from src.stock_analysis.quant.backtest.schemas import BacktestRequest
from src.stock_analysis.quant.scoring.schemas import FactorWeight, ScoringModelSpec


def _toy_model() -> ScoringModelSpec:
    return ScoringModelSpec(
        name="Toy Factor",
        method="weighted_percentile",
        factors=[FactorWeight(metric_id="roic", weight=1.0, direction="higher")],
    )


def _make_daily_prices(price_points: List[tuple[str, date, float]]) -> pd.DataFrame:
    rows = [
        {
            "security_id": sid,
            "date": dt,
            "open": px,
            "high": px,
            "low": px,
            "close": px,
            "adj_close": px,
            "volume": 1_000_000,
        }
        for sid, dt, px in price_points
    ]
    return pd.DataFrame(rows)


def test_toy_universe_hand_verified_and_tbill_fallback() -> None:
    # 3 months: 2025-01 -> 2025-02 -> 2025-03 -> 2025-04 (3 return periods)
    # Universe has only 1 stock while top_n=10 -> 10% equity, 90% T-bill cash sleeve!
    pit = {
        "2025-01": pd.DataFrame([{"security_id": "s1", "ticker": "AAA", "roic": 0.5}]),
        "2025-02": pd.DataFrame([{"security_id": "s1", "ticker": "AAA", "roic": 0.5}]),
        "2025-03": pd.DataFrame([{"security_id": "s1", "ticker": "AAA", "roic": 0.5}]),
        "2025-04": pd.DataFrame([{"security_id": "s1", "ticker": "AAA", "roic": 0.5}]),
    }
    dates = [
        date(2025, 1, 31),
        date(2025, 2, 28),
        date(2025, 3, 31),
        date(2025, 4, 30),
    ]
    # Stock AAA goes 100 -> 120 (+20%), 120 -> 108 (-10%), 108 -> 118.8 (+10%)
    prices_df = _make_daily_prices(
        [
            ("s1", dates[0], 100.0),
            ("s1", dates[1], 120.0),
            ("s1", dates[2], 108.0),
            ("s1", dates[3], 118.8),
        ]
    )
    # T-bill daily = 0% for exact mental math; zero tx costs
    bm_df = pd.DataFrame(
        {
            "date": dates,
            "spy_close": [100.0, 101.0, 102.0, 103.0],
            "spy_adj_close": [100.0, 101.0, 102.0, 103.0],
            "spy_daily_ret": [0.0, 0.01, 0.0099, 0.0098],
            "tbill_annual_pct": [0.0, 0.0, 0.0, 0.0],
            "tbill_daily_ret": [0.0, 0.0, 0.0, 0.0],
        }
    )
    sm_df = pd.DataFrame([{"security_id": "s1", "ticker": "AAA", "active": True}])
    req = BacktestRequest(top_n=10, tx_cost_bps=0.0, lookback_years=5)
    res = run_backtest(
        _toy_model(),
        req=req,
        pit_months=pit,
        prices_df=prices_df,
        corp_actions_df=pd.DataFrame(),
        benchmarks_df=bm_df,
        security_master_df=sm_df,
    )
    # Each period: 0.10 * r_AAA + 0.90 * 0 -> +2.0%, -1.0%, +1.0%
    expected_total = ((1.02 * 0.99 * 1.01) - 1.0) * 100.0
    assert abs(res["metrics"]["total_return_pct"] - expected_total) < 0.05
    assert res["coverage"]["survivorship_biased"] is True


def test_delisting_exit_rules_and_transaction_costs() -> None:
    pit = {
        "2025-01": pd.DataFrame(
            [
                {"security_id": "s-bank", "ticker": "BKR", "roic": 0.9},
                {"security_id": "s-acq", "ticker": "ACQ", "roic": 0.8},
                {"security_id": "s-oth", "ticker": "OTH", "roic": 0.7},
            ]
        ),
        "2025-02": pd.DataFrame(
            [{"security_id": "s-acq", "ticker": "ACQ", "roic": 0.8}]
        ),
    }
    px_df = _make_daily_prices(
        [
            ("s-bank", date(2025, 1, 31), 100.0),
            ("s-bank", date(2025, 2, 10), 40.0),
            ("s-acq", date(2025, 1, 31), 100.0),
            ("s-acq", date(2025, 2, 14), 125.0),
            ("s-oth", date(2025, 1, 31), 100.0),
            ("s-oth", date(2025, 2, 14), 30.0),  # -70% trailing 20d -> treated as -100%
        ]
    )
    ca_df = pd.DataFrame(
        [
            {
                "security_id": "s-bank",
                "date": date(2025, 2, 10),
                "type": "delist_bankrupt",
                "value": 0.0,
            },
            {
                "security_id": "s-acq",
                "date": date(2025, 2, 14),
                "type": "delist_acquired",
                "value": 0.0,
            },
            {
                "security_id": "s-oth",
                "date": date(2025, 2, 14),
                "type": "delist_other",
                "value": 0.0,
            },
        ]
    )
    bm_df = pd.DataFrame(
        {
            "date": [date(2025, 1, 31), date(2025, 2, 28)],
            "spy_close": [100.0, 100.0],
            "spy_adj_close": [100.0, 100.0],
            "spy_daily_ret": [0.0, 0.0],
            "tbill_annual_pct": [0.0, 0.0],
            "tbill_daily_ret": [0.0, 0.0],
        }
    )
    sm_df = pd.DataFrame(
        [
            {"security_id": "s-bank", "ticker": "BKR", "active": False},
            {"security_id": "s-acq", "ticker": "ACQ", "active": False},
            {"security_id": "s-oth", "ticker": "OTH", "active": False},
        ]
    )
    req = BacktestRequest(top_n=10, tx_cost_bps=20.0, lookback_years=5)
    res = run_backtest(
        _toy_model(),
        req=req,
        pit_months=pit,
        prices_df=px_df,
        corp_actions_df=ca_df,
        benchmarks_df=bm_df,
        security_master_df=sm_df,
    )
    by_sym = {t["ticker"]: t for t in res["trades"]}
    assert by_sym["BKR"]["return_pct"] == -100.0
    assert by_sym["BKR"]["exit_reason"] == "delist_bankrupt"
    assert by_sym["ACQ"]["return_pct"] == 25.0
    assert by_sym["ACQ"]["exit_reason"] == "delist_acquired"
    assert by_sym["OTH"]["return_pct"] == -100.0
    assert by_sym["OTH"]["exit_reason"] == "delist_other"
    assert res["metrics"]["total_tx_cost_pct"] > 0
    assert res["coverage"]["survivorship_biased"] is False


@pytest.mark.slow
def test_20_year_240_month_backtest_under_5_seconds() -> None:
    rng = np.random.default_rng(7)
    n_secs = 40
    n_months = 241  # 20 full years of monthly rebalances
    sids = [f"s{i}" for i in range(n_secs)]

    month_dates: List[date] = []
    cur = date(2005, 1, 31)
    for _ in range(n_months):
        month_dates.append(cur)
        nxt = cur.replace(day=28) + timedelta(days=4)
        cur = (nxt.replace(day=1) + timedelta(days=31)).replace(day=1) - timedelta(
            days=1
        )

    pit: Dict[str, pd.DataFrame] = {}
    px_rows = []
    bm_rows = []
    for dt in month_dates:
        m_key = dt.strftime("%Y-%m")
        pit[m_key] = pd.DataFrame(
            {
                "security_id": sids,
                "ticker": [f"T{i:02d}" for i in range(n_secs)],
                "roic": rng.uniform(0.0, 0.5, size=n_secs),
            }
        )
        pxs = rng.uniform(50.0, 150.0, size=n_secs)
        for sid, px in zip(sids, pxs):
            px_rows.append(
                {
                    "security_id": sid,
                    "date": dt,
                    "open": float(px),
                    "high": float(px),
                    "low": float(px),
                    "close": float(px),
                    "adj_close": float(px),
                    "volume": 1_000_000,
                }
            )
        bm_rows.append(
            {
                "date": dt,
                "spy_close": 100.0,
                "spy_adj_close": 100.0,
                "spy_daily_ret": 0.005,
                "tbill_annual_pct": 2.0,
                "tbill_daily_ret": 0.00008,
            }
        )

    px_df = pd.DataFrame(px_rows)
    bm_df = pd.DataFrame(bm_rows)
    sm_df = pd.DataFrame(
        [
            {"security_id": sid, "ticker": f"T{i:02d}", "active": True}
            for i, sid in enumerate(sids)
        ]
    )

    t0 = time.perf_counter()
    res = run_backtest(
        _toy_model(),
        req=BacktestRequest(top_n=20, lookback_years=20),
        pit_months=pit,
        prices_df=px_df,
        corp_actions_df=pd.DataFrame(),
        benchmarks_df=bm_df,
        security_master_df=sm_df,
    )
    elapsed = time.perf_counter() - t0
    assert res["metrics"]["months"] == 240
    assert elapsed < 5.0
