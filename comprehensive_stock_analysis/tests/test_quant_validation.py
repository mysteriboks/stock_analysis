"""Unit tests for Walk-Forward Optimization, seeded Monte Carlo, and BacktestRunner."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Dict

import numpy as np
import pandas as pd

from src.stock_analysis.quant.backtest.runner import BacktestRunner
from src.stock_analysis.quant.backtest.schemas import BacktestRequest
from src.stock_analysis.quant.backtest.validation import (
    run_monte_carlo,
    run_walk_forward,
)
from src.stock_analysis.quant.scoring.schemas import FactorWeight, ScoringModelSpec
from src.stock_analysis.web import db


def _toy_model() -> ScoringModelSpec:
    return ScoringModelSpec(
        name="WF Toy",
        method="weighted_percentile",
        factors=[FactorWeight(metric_id="roic", weight=1.0, direction="higher")],
    )


def test_monte_carlo_seeded_determinism() -> None:
    p = [0.02, -0.01, 0.03, 0.015, -0.005, 0.025] * 6
    s = [0.01, -0.005, 0.01, 0.008, -0.002, 0.01] * 6

    mc1 = run_monte_carlo(p, s, n_simulations=200, block_size=6, seed=42)
    mc2 = run_monte_carlo(p, s, n_simulations=200, block_size=6, seed=42)
    assert mc1 == mc2
    assert mc1["available"] is True
    assert mc1["cagr_percentiles"]["p5"] <= mc1["cagr_percentiles"]["p95"]
    assert mc1["prob_beat_spy_pct"] > 50.0


def test_walk_forward_rolling_windows() -> None:
    n_months = 26
    pit: Dict[str, pd.DataFrame] = {}
    px_rows = []
    bm_rows = []
    cur = date(2024, 1, 31)
    sids = [f"s{i}" for i in range(15)]

    for m_i in range(n_months):
        m_key = cur.strftime("%Y-%m")
        pit[m_key] = pd.DataFrame(
            {
                "security_id": sids,
                "ticker": [f"S{i:02d}" for i in range(15)],
                "roic": np.linspace(0.5, 0.1, 15),
            }
        )
        for j, sid in enumerate(sids):
            px = 100.0 * ((1.01 + (0.005 if j < 10 else -0.002)) ** m_i)
            px_rows.append(
                {
                    "security_id": sid,
                    "date": cur,
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "adj_close": px,
                    "volume": 1_000_000,
                }
            )
        bm_rows.append(
            {
                "date": cur,
                "spy_close": 100.0 * (1.005**m_i),
                "spy_adj_close": 100.0 * (1.005**m_i),
                "spy_daily_ret": 0.005,
                "tbill_annual_pct": 1.0,
                "tbill_daily_ret": 0.00004,
            }
        )
        nxt = cur.replace(day=28) + timedelta(days=4)
        cur = (nxt.replace(day=1) + timedelta(days=31)).replace(day=1) - timedelta(
            days=1
        )

    wf = run_walk_forward(
        pit,
        _toy_model(),
        prices_df=pd.DataFrame(px_rows),
        corp_actions_df=pd.DataFrame(),
        benchmarks_df=pd.DataFrame(bm_rows),
        security_master_df=pd.DataFrame(
            [
                {"security_id": s, "ticker": f"S{i:02d}", "active": True}
                for i, s in enumerate(sids)
            ]
        ),
        in_sample_months=12,
        oos_months=6,
        candidates=(10, 20),
    )
    assert wf["available"] is True
    assert len(wf["windows"]) >= 2
    assert len(wf["oos_equity_curve"]) > 6


def test_backtest_runner_lifecycle_isolated(tmp_path) -> None:
    qdir = tmp_path / "quant_bt"
    pit_dir = qdir / "pit" / "monthly"
    pit_dir.mkdir(parents=True, exist_ok=True)
    # Minimal 2 months + prices so runner succeeds cleanly
    for ym, px in (("2026-01", 100.0), ("2026-02", 110.0)):
        pd.DataFrame([{"security_id": "s1", "ticker": "AAA", "roic": 0.5}]).to_parquet(
            pit_dir / f"{ym}.parquet", index=False
        )

    pd.DataFrame(
        [
            {
                "security_id": "s1",
                "ticker": "AAA",
                "active": True,
                "first_seen": date(2025, 1, 1),
                "last_seen": date(2026, 3, 1),
            }
        ]
    ).to_parquet(qdir / "security_master.parquet", index=False)
    (qdir / "prices").mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [
            {
                "security_id": "s1",
                "date": date(2026, 1, 30),
                "open": 100.0,
                "high": 100.0,
                "low": 100.0,
                "close": 100.0,
                "adj_close": 100.0,
                "volume": 1000,
            },
            {
                "security_id": "s1",
                "date": date(2026, 2, 27),
                "open": 110.0,
                "high": 110.0,
                "low": 110.0,
                "close": 110.0,
                "adj_close": 110.0,
                "volume": 1000,
            },
        ]
    ).to_parquet(qdir / "prices" / "year=2026.parquet", index=False)

    # Confirm runner never touches llm_budget
    from src.stock_analysis import llm_budget

    used_before = llm_budget.used()
    local_runner = BacktestRunner()
    req = BacktestRequest(top_n=10, run_monte_carlo=False, tx_cost_bps=0.0)
    submitted = local_runner.submit(req, _toy_model(), data_dir=qdir)
    fut = local_runner.get_future(submitted["id"])
    assert fut is not None
    fut.result(timeout=10)

    row = db.get_backtest_run(submitted["id"])
    assert row is not None
    assert row["status"] == "completed"
    assert row["progress"] == 1.0
    assert row["summary"]["months"] == 1
    assert llm_budget.used() == used_before
