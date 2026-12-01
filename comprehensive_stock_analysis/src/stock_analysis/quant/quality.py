"""Data-quality gates for daily quant snapshots."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import pandas as pd

_DEFAULT_CORE_NULL_CEILINGS: Dict[str, float] = {
    "close_price": 0.05,
    "market_cap": 0.15,
    "revenue_ttm": 0.15,
    "net_income_ttm": 0.15,
    "total_assets": 0.15,
}


@dataclass(frozen=True)
class QualityReport:
    """Structured result of snapshot data-quality checks."""

    passed: bool
    row_count: int
    failures: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    null_rates: Dict[str, float] = field(default_factory=dict)
    outlier_counts: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "passed": self.passed,
            "row_count": self.row_count,
            "failures": self.failures,
            "warnings": self.warnings,
            "null_rates": self.null_rates,
            "outlier_counts": self.outlier_counts,
        }


def evaluate_quality(
    snapshot_df: pd.DataFrame,
    prev_latest: Optional[Mapping[str, Any]] = None,
    *,
    min_rows: int = 480,
    max_row_delta_pct: float = 0.10,
    core_null_ceilings: Optional[Mapping[str, float]] = None,
) -> QualityReport:
    """Validate row counts, duplicate keys, null rates, and record outliers."""
    failures: List[str] = []
    warnings: List[str] = []
    row_count = len(snapshot_df)

    if row_count < min_rows:
        failures.append(f"Row count {row_count} below minimum floor {min_rows}")

    if prev_latest and prev_latest.get("row_count"):
        prev_count = int(prev_latest["row_count"])
        if prev_count > 0:
            delta_pct = abs(row_count - prev_count) / float(prev_count)
            if delta_pct > max_row_delta_pct:
                failures.append(
                    f"Row count {row_count} deviates {delta_pct:.1%} from "
                    f"previous {prev_count} (limit {max_row_delta_pct:.0%})"
                )

    if not snapshot_df.empty and "security_id" in snapshot_df.columns:
        dup_count = int(snapshot_df["security_id"].duplicated().sum())
        if dup_count > 0:
            failures.append(f"Found {dup_count} duplicate security_id rows")

    ceilings = (
        dict(_DEFAULT_CORE_NULL_CEILINGS)
        if core_null_ceilings is None
        else dict(core_null_ceilings)
    )
    null_rates: Dict[str, float] = {}
    if row_count > 0:
        for col, max_null in ceilings.items():
            if col not in snapshot_df.columns:
                failures.append(f"Missing core column {col!r}")
                continue
            rate = float(snapshot_df[col].isna().mean())
            null_rates[col] = round(rate, 4)
            if rate > max_null:
                failures.append(
                    f"Column {col!r} null rate {rate:.1%} exceeds {max_null:.1%}"
                )

    # Non-destructive outlier diagnostics (stored in report, rows kept intact).
    outlier_counts: Dict[str, int] = {}
    outlier_bounds = {
        "pe_ratio": (-500.0, 500.0),
        "pb_ratio": (-100.0, 200.0),
        "return_12m": (-0.99, 10.0),
    }
    if row_count > 0:
        for col, (lo, hi) in outlier_bounds.items():
            if col in snapshot_df.columns:
                vals = pd.to_numeric(snapshot_df[col], errors="coerce")
                valid = vals[vals.notna() & np.isfinite(vals)]
                cnt = int(((valid < lo) | (valid > hi)).sum())
                if cnt > 0:
                    outlier_counts[col] = cnt
                    warnings.append(
                        f"{cnt} outlier value(s) in {col!r} outside [{lo}, {hi}]"
                    )

    return QualityReport(
        passed=len(failures) == 0,
        row_count=row_count,
        failures=failures,
        warnings=warnings,
        null_rates=null_rates,
        outlier_counts=outlier_counts,
    )
