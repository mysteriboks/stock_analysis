"""Multi-factor scoring engine, presets, normalization, and auditability."""

from .engine import (
    ScoreResult,
    apply_filters,
    audit_symbol,
    compare_models,
    score_universe,
)
from .normalize import normalize_series, percentile_rank, zscore_winsorized
from .presets import get_preset, load_presets
from .prompt_context import build_quant_prompt_block
from .schemas import (
    AuditResponse,
    CompareItem,
    CompareModelsResponse,
    FactorWeight,
    MetricBreakdown,
    SavedModelCreate,
    SavedModelOut,
    SavedModelUpdate,
    ScoredRow,
    ScoreResponse,
    ScoringModelSpec,
    UniverseFilter,
    valid_filter_fields,
    valid_metric_ids,
)

__all__ = [
    "AuditResponse",
    "CompareItem",
    "CompareModelsResponse",
    "FactorWeight",
    "MetricBreakdown",
    "SavedModelCreate",
    "SavedModelOut",
    "SavedModelUpdate",
    "ScoreResponse",
    "ScoreResult",
    "ScoredRow",
    "ScoringModelSpec",
    "UniverseFilter",
    "apply_filters",
    "audit_symbol",
    "build_quant_prompt_block",
    "compare_models",
    "get_preset",
    "load_presets",
    "normalize_series",
    "percentile_rank",
    "score_universe",
    "valid_filter_fields",
    "valid_metric_ids",
    "zscore_winsorized",
]
