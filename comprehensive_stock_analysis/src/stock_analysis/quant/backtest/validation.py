"""Walk-forward optimization and seeded block-bootstrap Monte Carlo validation."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from ..prices import load_corp_actions, load_prices
from ..scoring.schemas import ScoringModelSpec, UniverseFilter
from ..universe import load_security_master
from .engine import run_backtest
from .metrics import compute_backtest_metrics
from .pit_store import load_benchmarks, load_pit_months
from .schemas import BacktestRequest


def run_walk_forward(
    pit_months: Optional[Dict[str, pd.DataFrame]],
    model: ScoringModelSpec,
    *,
    prices_df: Optional[pd.DataFrame] = None,
    corp_actions_df: Optional[pd.DataFrame] = None,
    benchmarks_df: Optional[pd.DataFrame] = None,
    security_master_df: Optional[pd.DataFrame] = None,
    filters: Sequence[UniverseFilter] = (),
    in_sample_months: int = 36,
    oos_months: int = 12,
    candidates: Sequence[int] = (10, 20, 30, 50),
    tx_cost_bps: float = 10.0,
    reinvest_dividends: bool = True,
    rebalance_timing: str = "month_end_close",
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Rolling in-sample selection of ``top_n`` evaluated out-of-sample."""
    loaded_pit = (
        pit_months if pit_months is not None else load_pit_months(data_dir=data_dir)
    )
    keys = sorted(loaded_pit.keys())
    min_required = int(in_sample_months) + int(oos_months) + 1
    if len(keys) < min_required:
        return {
            "available": False,
            "reason": (
                f"Need at least {min_required} monthly partitions for "
                f"{in_sample_months}m IS / {oos_months}m OOS walk-forward "
                f"(have {len(keys)})."
            ),
            "windows": [],
        }

    px_df = prices_df if prices_df is not None else load_prices(data_dir)
    ca_df = (
        corp_actions_df if corp_actions_df is not None else load_corp_actions(data_dir)
    )
    bm_df = benchmarks_df if benchmarks_df is not None else load_benchmarks(data_dir)
    sm_df = (
        security_master_df
        if security_master_df is not None
        else load_security_master(data_dir)
    )

    valid_cands = [c for c in candidates if c in (10, 20, 30, 50)] or [20]
    windows: List[Dict[str, Any]] = []
    oos_port_rets: List[Tuple[str, float]] = []
    oos_spy_rets: List[Tuple[str, float]] = []
    is_sharpes: List[float] = []

    idx = 0
    while idx + int(in_sample_months) + 1 < len(keys):
        split_idx = idx + int(in_sample_months)
        end_idx = min(split_idx + int(oos_months), len(keys) - 1)
        is_slice = {k: loaded_pit[k] for k in keys[idx : split_idx + 1]}
        oos_slice = {k: loaded_pit[k] for k in keys[split_idx : end_idx + 1]}
        if len(oos_slice) < 2:
            break

        best_cand = valid_cands[0]
        best_is_res: Optional[Dict[str, Any]] = None
        best_sharpe = -1e9
        for cand_n in valid_cands:
            req_is = BacktestRequest(
                top_n=cand_n,  # type: ignore[arg-type]
                filters=list(filters),
                tx_cost_bps=tx_cost_bps,
                reinvest_dividends=reinvest_dividends,
                rebalance_timing=rebalance_timing,  # type: ignore[arg-type]
                lookback_years=30,
            )
            res = run_backtest(
                model,
                req=req_is,
                pit_months=is_slice,
                prices_df=px_df,
                corp_actions_df=ca_df,
                benchmarks_df=bm_df,
                security_master_df=sm_df,
            )
            sh = float(res["metrics"]["sharpe_ratio"])
            if sh > best_sharpe:
                best_sharpe = sh
                best_cand = cand_n
                best_is_res = res

        req_oos = BacktestRequest(
            top_n=best_cand,  # type: ignore[arg-type]
            filters=list(filters),
            tx_cost_bps=tx_cost_bps,
            reinvest_dividends=reinvest_dividends,
            rebalance_timing=rebalance_timing,  # type: ignore[arg-type]
            lookback_years=30,
        )
        oos_res = run_backtest(
            model,
            req=req_oos,
            pit_months=oos_slice,
            prices_df=px_df,
            corp_actions_df=ca_df,
            benchmarks_df=bm_df,
            security_master_df=sm_df,
        )
        is_sh = float(best_is_res["metrics"]["sharpe_ratio"]) if best_is_res else 0.0
        oos_sh = float(oos_res["metrics"]["sharpe_ratio"])
        is_sharpes.append(is_sh)
        for pr in oos_res["period_returns"]:
            oos_port_rets.append((pr["month"], float(pr["portfolio_ret"])))
            oos_spy_rets.append((pr["month"], float(pr["spy_ret"])))

        windows.append(
            {
                "is_range": f"{keys[idx]} → {keys[split_idx]}",
                "oos_range": f"{keys[split_idx]} → {keys[end_idx]}",
                "chosen_top_n": best_cand,
                "is_sharpe": round(is_sh, 3),
                "oos_sharpe": round(oos_sh, 3),
                "oos_cagr_pct": oos_res["metrics"]["cagr_pct"],
                "oos_max_dd_pct": oos_res["metrics"]["max_drawdown_pct"],
            }
        )
        idx += int(oos_months)

    rf_zeros = [(m, 0.0) for m, _ in oos_port_rets]
    stitched = compute_backtest_metrics(
        oos_port_rets,
        oos_spy_rets,
        rf_zeros,
        [],
        0.0,
        start_label=keys[int(in_sample_months)] if windows else "Start",
    )
    avg_is = sum(is_sharpes) / len(is_sharpes) if is_sharpes else 0.0
    oos_sh_all = float(stitched["sharpe_ratio"])
    deg_ratio = round(oos_sh_all / avg_is, 3) if abs(avg_is) > 1e-9 else None

    return {
        "available": True,
        "in_sample_months": int(in_sample_months),
        "oos_months": int(oos_months),
        "avg_is_sharpe": round(avg_is, 3),
        "oos_sharpe": round(oos_sh_all, 3),
        "oos_cagr_pct": stitched["cagr_pct"],
        "degradation_ratio": deg_ratio,
        "windows": windows,
        "oos_equity_curve": stitched["equity_curve"],
        "oos_benchmark_curve": stitched["benchmark_curve"],
    }


def _max_drawdown_pct_1d(returns: np.ndarray) -> float:
    wealth = np.cumprod(1.0 + returns)
    peaks = np.maximum.accumulate(wealth)
    dds = (wealth / np.maximum(peaks, 1e-12) - 1.0) * 100.0
    return float(np.min(dds))


def run_monte_carlo(
    monthly_returns: Sequence[float],
    spy_monthly_returns: Sequence[float],
    *,
    n_simulations: int = 1000,
    block_size: int = 6,
    seed: int = 42,
) -> Dict[str, Any]:
    """Seeded circular block-bootstrap Monte Carlo simulation over monthly returns."""
    p = np.asarray(monthly_returns, dtype="float64")
    s = np.asarray(spy_monthly_returns, dtype="float64")
    n = len(p)
    if n < 2 or len(s) != n:
        return {
            "available": False,
            "reason": "Need at least 2 monthly return observations for Monte Carlo.",
        }

    blk = max(1, min(int(block_size), n))
    rng = np.random.default_rng(int(seed))
    n_blocks = int(np.ceil(n / blk))

    cagrs = np.empty(int(n_simulations), dtype="float64")
    spy_cagrs = np.empty(int(n_simulations), dtype="float64")
    mdds = np.empty(int(n_simulations), dtype="float64")

    offsets = np.arange(blk)
    for k in range(int(n_simulations)):
        starts = rng.integers(0, n, size=n_blocks)
        idx = (starts[:, None] + offsets[None, :]).ravel()[:n] % n
        p_sim = p[idx]
        s_sim = s[idx]

        end_w = float(np.prod(1.0 + p_sim))
        end_s = float(np.prod(1.0 + s_sim))
        cagrs[k] = ((end_w ** (12.0 / n)) - 1.0) * 100.0 if end_w > 0 else -100.0
        spy_cagrs[k] = ((end_s ** (12.0 / n)) - 1.0) * 100.0 if end_s > 0 else -100.0
        mdds[k] = _max_drawdown_pct_1d(p_sim)

    pct_keys = [5, 25, 50, 75, 95]
    cagr_pcts = {f"p{pk}": round(float(np.percentile(cagrs, pk)), 2) for pk in pct_keys}
    mdd_pcts = {f"p{pk}": round(float(np.percentile(mdds, pk)), 2) for pk in pct_keys}
    prob_beat = round(float(np.mean(cagrs > spy_cagrs) * 100.0), 1)

    return {
        "available": True,
        "simulations": int(n_simulations),
        "block_size": blk,
        "seed": int(seed),
        "months": n,
        "cagr_percentiles": cagr_pcts,
        "max_drawdown_percentiles": mdd_pcts,
        "prob_beat_spy_pct": prob_beat,
    }
