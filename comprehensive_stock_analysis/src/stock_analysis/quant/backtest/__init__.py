"""Point-in-time survivorship-aware backtesting engine and validation suite."""

from .engine import run_backtest
from .metrics import compute_backtest_metrics
from .pit_store import (
    build_benchmarks,
    build_pit_monthly_partitions,
    load_benchmarks,
    load_pit_months,
)
from .runner import BacktestRunner, backtest_runner
from .schemas import BacktestRequest, BacktestStatusResponse, CoverageReport
from .validation import run_monte_carlo, run_walk_forward

__all__ = [
    "BacktestRequest",
    "BacktestRunner",
    "BacktestStatusResponse",
    "CoverageReport",
    "backtest_runner",
    "build_benchmarks",
    "build_pit_monthly_partitions",
    "compute_backtest_metrics",
    "load_benchmarks",
    "load_pit_months",
    "run_backtest",
    "run_monte_carlo",
    "run_walk_forward",
]
