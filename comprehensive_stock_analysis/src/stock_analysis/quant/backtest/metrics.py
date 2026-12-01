"""Institutional return, risk, drawdown, and calendar analytics for backtests."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

_MONTH_NAMES = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def compute_backtest_metrics(
    monthly_returns: Sequence[Tuple[str, float]],
    spy_monthly: Sequence[Tuple[str, float]],
    rf_monthly: Sequence[Tuple[str, float]],
    turnovers: Sequence[float],
    total_tx_cost: float,
    *,
    start_label: str = "Start",
) -> Dict[str, Any]:
    """Compute portfolio metrics, equity/drawdown series, and calendar grids."""
    n = len(monthly_returns)
    if n == 0:
        return {
            "total_return_pct": 0.0,
            "cagr_pct": 0.0,
            "spy_total_return_pct": 0.0,
            "spy_cagr_pct": 0.0,
            "excess_cagr_pct": 0.0,
            "volatility_ann_pct": 0.0,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "max_drawdown_pct": 0.0,
            "calmar_ratio": 0.0,
            "monthly_win_rate_pct": 0.0,
            "annual_turnover_pct": 0.0,
            "total_tx_cost_pct": round(float(total_tx_cost) * 100.0, 2),
            "months": 0,
            "equity_curve": [],
            "benchmark_curve": [],
            "drawdown_curve": [],
            "monthly_returns": {},
            "annual_returns": [],
        }

    p_arr = np.array([float(r) for _, r in monthly_returns], dtype="float64")
    rf_arr = np.array([float(r) for _, r in rf_monthly], dtype="float64")

    equity_curve: List[Dict[str, Any]] = [{"date": start_label, "value": 100.0}]
    benchmark_curve: List[Dict[str, Any]] = [{"date": start_label, "value": 100.0}]
    drawdown_curve: List[Dict[str, Any]] = [{"date": start_label, "value": 0.0}]

    w = 100.0
    peak = 100.0
    bm = 100.0
    min_dd = 0.0

    by_year_p: Dict[int, Dict[int, float]] = {}
    by_year_s: Dict[int, List[float]] = {}

    for (m_key, r), (_, sr) in zip(monthly_returns, spy_monthly):
        w = max(0.0, w * (1.0 + float(r)))
        bm = max(0.0, bm * (1.0 + float(sr)))
        peak = max(peak, w)
        dd = ((w / peak) - 1.0) * 100.0 if peak > 0 else 0.0
        min_dd = min(min_dd, dd)

        equity_curve.append({"date": m_key, "value": round(w, 4)})
        benchmark_curve.append({"date": m_key, "value": round(bm, 4)})
        drawdown_curve.append({"date": m_key, "value": round(dd, 2)})

        parts = m_key.split("-")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            yr, mo = int(parts[0]), int(parts[1])
            by_year_p.setdefault(yr, {})[mo] = float(r)
            by_year_s.setdefault(yr, []).append(float(sr))

    total_ret_pct = (w / 100.0 - 1.0) * 100.0
    spy_total_pct = (bm / 100.0 - 1.0) * 100.0
    cagr_pct = ((w / 100.0) ** (12.0 / n) - 1.0) * 100.0 if w > 0 else -100.0
    spy_cagr_pct = ((bm / 100.0) ** (12.0 / n) - 1.0) * 100.0 if bm > 0 else -100.0

    ex = p_arr - rf_arr
    vol_ann_pct = (
        float(np.std(p_arr, ddof=1) * math.sqrt(12.0) * 100.0) if n >= 2 else 0.0
    )
    ex_std = float(np.std(ex, ddof=1)) if n >= 2 else 0.0
    sharpe = float((np.mean(ex) / ex_std) * math.sqrt(12.0)) if ex_std > 1e-12 else 0.0

    downside = np.minimum(ex, 0.0)
    downside_dev = float(math.sqrt(float(np.mean(downside**2))) * math.sqrt(12.0))
    sortino = (
        float((np.mean(ex) * 12.0) / downside_dev) if downside_dev > 1e-12 else 0.0
    )

    calmar = (cagr_pct / abs(min_dd)) if min_dd < -1e-9 else 0.0
    win_rate = float(np.mean(p_arr > 0.0) * 100.0)
    ann_turn = (float(np.mean(turnovers)) * 12.0 * 100.0) if turnovers else 0.0

    monthly_grid: Dict[str, Dict[str, float]] = {}
    annual_returns: List[Dict[str, Any]] = []
    for yr in sorted(by_year_p.keys()):
        row_map: Dict[str, float] = {}
        ytd = 1.0
        for mo in range(1, 13):
            if mo in by_year_p[yr]:
                r_m = by_year_p[yr][mo]
                row_map[_MONTH_NAMES[mo - 1]] = round(r_m * 100.0, 2)
                ytd *= 1.0 + r_m
        ytd_pct = (ytd - 1.0) * 100.0
        row_map["YTD"] = round(ytd_pct, 2)
        monthly_grid[str(yr)] = row_map

        spy_ytd = 1.0
        for sr in by_year_s.get(yr, []):
            spy_ytd *= 1.0 + sr
        spy_yr_pct = (spy_ytd - 1.0) * 100.0
        annual_returns.append(
            {
                "year": yr,
                "portfolio_pct": round(ytd_pct, 2),
                "spy_pct": round(spy_yr_pct, 2),
                "excess_pct": round(ytd_pct - spy_yr_pct, 2),
            }
        )

    return {
        "total_return_pct": round(total_ret_pct, 2),
        "cagr_pct": round(cagr_pct, 2),
        "spy_total_return_pct": round(spy_total_pct, 2),
        "spy_cagr_pct": round(spy_cagr_pct, 2),
        "excess_cagr_pct": round(cagr_pct - spy_cagr_pct, 2),
        "volatility_ann_pct": round(vol_ann_pct, 2),
        "sharpe_ratio": round(sharpe, 3),
        "sortino_ratio": round(sortino, 3),
        "max_drawdown_pct": round(min_dd, 2),
        "calmar_ratio": round(calmar, 3),
        "monthly_win_rate_pct": round(win_rate, 1),
        "annual_turnover_pct": round(ann_turn, 1),
        "total_tx_cost_pct": round(float(total_tx_cost) * 100.0, 2),
        "months": n,
        "equity_curve": equity_curve,
        "benchmark_curve": benchmark_curve,
        "drawdown_curve": drawdown_curve,
        "monthly_returns": monthly_grid,
        "annual_returns": annual_returns,
    }
