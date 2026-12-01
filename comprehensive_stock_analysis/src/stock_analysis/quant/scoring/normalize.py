"""Vectorized cross-sectional and sector-neutral metric normalization."""

from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd


def _clean_numeric(values: pd.Series) -> pd.Series:
    s = pd.to_numeric(values, errors="coerce").astype("float64")
    return s.where(np.isfinite(s), np.nan)


def percentile_rank(values: pd.Series, direction: str = "higher") -> pd.Series:
    """Rank non-null values to [0.0, 100.0] using mid-rank tie handling."""
    s = _clean_numeric(values)
    valid = s.dropna()
    out = pd.Series(np.nan, index=s.index, dtype="float64")
    n = len(valid)
    if n == 0:
        return out
    if n == 1:
        out.loc[valid.index] = 50.0
        return out

    ascending = direction != "lower"
    # Average rank in [1, n]; map [1, n] -> [0.0, 100.0] so min=0, max=100, median=50.
    ranks = valid.rank(method="average", ascending=ascending)
    out.loc[valid.index] = ((ranks - 1.0) / float(n - 1)) * 100.0
    return out


def zscore_winsorized(
    values: pd.Series, direction: str = "higher", clip_sigma: float = 3.0
) -> pd.Series:
    """Compute +/-clip_sigma winsorized Z-scores mapped linearly to [0.0, 100.0]."""
    s = _clean_numeric(values)
    valid = s.dropna()
    out = pd.Series(np.nan, index=s.index, dtype="float64")
    if len(valid) == 0:
        return out

    std = float(valid.std(ddof=0))
    if std == 0.0 or not np.isfinite(std):
        out.loc[valid.index] = 50.0
        return out

    mean = float(valid.mean())
    z = ((valid - mean) / std).clip(-clip_sigma, clip_sigma)
    if direction == "lower":
        z = -z
    out.loc[valid.index] = 50.0 + (z / float(clip_sigma)) * 50.0
    return out


def _normalize_single(values: pd.Series, method: str, direction: str) -> pd.Series:
    if method == "zscore":
        return zscore_winsorized(values, direction=direction)
    return percentile_rank(values, direction=direction)


def normalize_series(
    values: pd.Series,
    method: str,
    direction: str = "higher",
    *,
    sector_series: Optional[pd.Series] = None,
    min_group_size: int = 5,
) -> pd.Series:
    """Normalize a metric column across the universe or within 2-digit SIC sectors."""
    s = _clean_numeric(values)
    if sector_series is None:
        return _normalize_single(s, method, direction)

    groups = sector_series.fillna("").astype(str).str.strip().str[:2]
    universe_norm = _normalize_single(s, method, direction)
    out = universe_norm.copy()

    for grp_key, idx in groups.groupby(groups).groups.items():
        if not grp_key:
            continue
        sub = s.loc[idx]
        if int(sub.notna().sum()) >= min_group_size:
            out.loc[idx] = _normalize_single(sub, method, direction)
    return out
