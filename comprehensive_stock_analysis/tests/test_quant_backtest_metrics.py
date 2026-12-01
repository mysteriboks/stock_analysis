"""Unit tests for backtest return, drawdown, Sharpe/Sortino, and calendar metrics."""

from __future__ import annotations

import math

from src.stock_analysis.quant.backtest.metrics import compute_backtest_metrics


def test_compute_backtest_metrics_exact_math() -> None:
    monthly = [
        ("2025-02", 0.10),
        ("2025-03", -0.05),
        ("2025-04", 0.20),
    ]
    spy = [
        ("2025-02", 0.02),
        ("2025-03", 0.01),
        ("2025-04", 0.03),
    ]
    rf = [("2025-02", 0.0), ("2025-03", 0.0), ("2025-04", 0.0)]
    turnovers = [0.5, 0.25, 0.25]

    res = compute_backtest_metrics(
        monthly, spy, rf, turnovers, total_tx_cost=0.002, start_label="2025-01"
    )
    # 1.10 * 0.95 * 1.20 = 1.254 -> +25.4%
    assert abs(res["total_return_pct"] - 25.4) < 0.02
    # Annualized CAGR over 3 months: 1.254^4 - 1 = 147.28%
    expected_cagr = ((1.254 ** (12.0 / 3.0)) - 1.0) * 100.0
    assert abs(res["cagr_pct"] - expected_cagr) < 0.05
    # Peak at 2025-02 (110.0) -> trough at 2025-03 (104.5) => -5.0% MDD
    assert abs(res["max_drawdown_pct"] - (-5.0)) < 0.01
    assert res["monthly_win_rate_pct"] == round((2 / 3) * 100.0, 1)
    assert res["monthly_returns"]["2025"]["Feb"] == 10.0
    assert res["monthly_returns"]["2025"]["Mar"] == -5.0
    assert res["monthly_returns"]["2025"]["Apr"] == 20.0
    assert abs(res["monthly_returns"]["2025"]["YTD"] - 25.4) < 0.05
    assert math.isfinite(res["sharpe_ratio"])
    assert math.isfinite(res["sortino_ratio"])
    assert res["calmar_ratio"] > 0
