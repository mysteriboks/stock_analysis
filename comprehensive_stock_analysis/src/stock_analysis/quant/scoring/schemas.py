"""Pydantic v2 schemas and metric-ID validation for the multi-factor scoring engine."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, List, Literal, Optional, Set

from pydantic import BaseModel, Field, field_validator, model_validator

from ..metrics import load_metric_registry

_FORENSIC_SCORABLE_IDS = frozenset({"piotroski_f", "altman_z", "beneish_m"})
_FILTER_METADATA_FIELDS = frozenset(
    {"ticker", "exchange", "indices", "sic", "asset_type", "sector", "industry"}
)
_CUSTOM_FORMULA_RE = re.compile(r"^custom:[A-Za-z0-9_-]{1,64}$")


def is_custom_formula_id(metric_id: str) -> bool:
    return bool(_CUSTOM_FORMULA_RE.match(metric_id))


@lru_cache(maxsize=1)
def valid_metric_ids() -> Set[str]:
    """Return every valid metric ID from ``config/metrics.yaml`` plus forensics."""
    return {m.id for m in load_metric_registry()} | set(_FORENSIC_SCORABLE_IDS)


def valid_filter_fields() -> Set[str]:
    """Return all metric and metadata columns allowed in universe filters."""
    return valid_metric_ids() | set(_FILTER_METADATA_FIELDS)


class FactorWeight(BaseModel):
    metric_id: str
    weight: float = Field(..., gt=0)
    direction: Literal["higher", "lower"] = "higher"

    @field_validator("metric_id")
    @classmethod
    def check_metric_id(cls, v: str) -> str:
        clean = v.strip()
        if clean not in valid_metric_ids() and not is_custom_formula_id(clean):
            raise ValueError(f"Unknown metric_id: {v!r}")
        return clean


class UniverseFilter(BaseModel):
    field: str
    op: Literal["gt", "gte", "lt", "lte", "eq", "in", "between"]
    value: Any

    @field_validator("field")
    @classmethod
    def check_field(cls, v: str) -> str:
        clean = v.strip()
        if clean not in valid_filter_fields() and not is_custom_formula_id(clean):
            raise ValueError(f"Unknown filter field: {v!r}")
        return clean

    @model_validator(mode="after")
    def check_value_shape(self) -> "UniverseFilter":
        if self.op == "between":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 2:
                raise ValueError("'between' filter requires a [low, high] pair")
        elif self.op == "in":
            if not isinstance(self.value, (list, tuple, set)) or len(self.value) == 0:
                raise ValueError("'in' filter requires a non-empty list")
        return self


class ScoringModelSpec(BaseModel):
    id: Optional[str] = None
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    method: Literal["weighted_percentile", "zscore", "geometric_mean"] = (
        "weighted_percentile"
    )
    factors: List[FactorWeight] = Field(..., min_length=1)
    filters: List[UniverseFilter] = Field(default_factory=list)
    missing_policy: Literal["renormalize", "exclude"] = "renormalize"
    sector_neutral: bool = False
    exclude_sics: List[str] = Field(default_factory=list)
    two_stage_top_pct: Optional[float] = Field(default=None, gt=0.0, le=1.0)
    second_stage_metric: Optional[str] = None

    @field_validator("second_stage_metric")
    @classmethod
    def check_second_stage(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        clean = v.strip()
        if clean not in valid_metric_ids():
            raise ValueError(f"Unknown second_stage_metric: {v!r}")
        return clean


class MetricBreakdown(BaseModel):
    metric_id: str
    label: str
    category: str
    direction: Literal["higher", "lower"]
    raw_value: Optional[float]
    normalized_score: Optional[float]
    weight: float
    effective_weight: float
    weighted_points: float
    universe_median: Optional[float]
    sector_median: Optional[float]
    formula: str


class ScoredRow(BaseModel):
    rank: int
    security_id: str
    ticker: str
    name: str
    exchange: str
    indices: Optional[str] = None
    sic: Optional[str] = None
    composite_score: float
    piotroski_f: Optional[int] = None
    altman_z: Optional[float] = None
    beneish_m: Optional[float] = None
    metrics: Dict[str, Optional[float]] = Field(default_factory=dict)
    missing_count: int = 0


class ScoreResponse(BaseModel):
    snapshot_date: Optional[str] = None
    model_name: str
    method: str
    missing_policy: str
    sector_neutral: bool
    total_universe: int
    filtered_count: int
    scored_count: int
    elapsed_ms: float
    items: List[ScoredRow]


class AuditResponse(BaseModel):
    symbol: str
    snapshot_date: Optional[str] = None
    model_name: str
    method: str
    composite_score: float
    rank: int
    scored_count: int
    breakdown: List[MetricBreakdown]
    forensics: Dict[str, Any] = Field(default_factory=dict)


class CompareItem(BaseModel):
    ticker: str
    name: str
    score_a: float
    rank_a: int
    score_b: float
    rank_b: int
    score_delta: float
    rank_delta: int


class CompareModelsResponse(BaseModel):
    snapshot_date: Optional[str] = None
    model_a: str
    model_b: str
    total_compared: int
    items: List[CompareItem]


class SavedModelCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    method: Literal["weighted_percentile", "zscore", "geometric_mean"] = (
        "weighted_percentile"
    )
    sector_neutral: bool = False
    missing_policy: Literal["renormalize", "exclude"] = "renormalize"
    factors: List[FactorWeight] = Field(..., min_length=1)
    filters: List[UniverseFilter] = Field(default_factory=list)


class SavedModelUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = None
    method: Optional[Literal["weighted_percentile", "zscore", "geometric_mean"]] = None
    sector_neutral: Optional[bool] = None
    missing_policy: Optional[Literal["renormalize", "exclude"]] = None
    factors: Optional[List[FactorWeight]] = Field(default=None, min_length=1)
    filters: Optional[List[UniverseFilter]] = None


class SavedModelOut(BaseModel):
    id: str
    name: str
    description: str
    method: str
    sector_neutral: bool
    missing_policy: str
    factors: List[FactorWeight]
    filters: List[UniverseFilter]
    created_at: str
    updated_at: str
