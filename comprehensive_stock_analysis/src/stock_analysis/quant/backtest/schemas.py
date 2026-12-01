"""Pydantic v2 contracts for the PIT survivorship-aware backtester."""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from ..scoring.schemas import ScoringModelSpec, UniverseFilter


class BacktestRequest(BaseModel):
    preset_id: Optional[str] = "weighted_ranking"
    model_id: Optional[str] = None
    model: Optional[ScoringModelSpec] = None
    filters: List[UniverseFilter] = Field(default_factory=list)
    lookback_years: int = Field(default=10, ge=1, le=30)
    top_n: Literal[10, 20, 30, 50] = 20
    rebalance_timing: Literal["month_end_close", "next_open"] = "month_end_close"
    tx_cost_bps: float = Field(default=10.0, ge=0.0, le=500.0)
    reinvest_dividends: bool = True
    run_walk_forward: bool = False
    run_monte_carlo: bool = False
    monte_carlo_seed: int = 42


class CoverageReport(BaseModel):
    pit_start_date: Optional[str] = None
    pit_end_date: Optional[str] = None
    months_evaluated: int = 0
    universe_securities: int = 0
    delisted_securities_total: int = 0
    delisted_with_prices: int = 0
    survivorship_biased: bool = True
    note: str = ""


class BacktestStatusResponse(BaseModel):
    id: str
    model_name: str
    status: str
    progress: float
    error: Optional[str] = None
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    summary: Optional[Dict[str, Any]] = None
    result: Optional[Dict[str, Any]] = None
