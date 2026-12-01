"""Unit tests for quant.scoring.normalize."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.stock_analysis.quant.scoring.normalize import (
    normalize_series,
    percentile_rank,
    zscore_winsorized,
)


def test_percentile_rank_handles_mid_rank_ties_direction_and_nans() -> None:
    s = pd.Series([10.0, 20.0, 20.0, 40.0, np.nan])
    hi = percentile_rank(s, direction="higher")
    # Ranks ascending among 4 valid items: 1, 2.5, 2.5, 4 -> [0, 50, 50, 100]
    assert hi.iloc[0] == pytest.approx(0.0)
    assert hi.iloc[1] == pytest.approx(50.0)
    assert hi.iloc[2] == pytest.approx(50.0)
    assert hi.iloc[3] == pytest.approx(100.0)
    assert np.isnan(hi.iloc[4])

    lo = percentile_rank(s, direction="lower")
    assert lo.iloc[0] == pytest.approx(100.0)
    assert lo.iloc[1] == pytest.approx(50.0)
    assert lo.iloc[3] == pytest.approx(0.0)


def test_zscore_winsorized_clips_extremes_and_handles_zero_std() -> None:
    # 20 points: 1000 has z = sqrt(19) ~ 4.36 > 3.0 -> clips at +3 sigma (100.0)
    vals = pd.Series([10.0] * 19 + [1000.0])
    z = zscore_winsorized(vals, direction="higher", clip_sigma=3.0)
    assert z.iloc[19] == pytest.approx(100.0)
    assert z.iloc[0] < 50.0

    # Lower-is-better flips sign
    z_low = zscore_winsorized(vals, direction="lower", clip_sigma=3.0)
    assert z_low.iloc[19] == pytest.approx(0.0)

    # Zero standard deviation -> 50.0 neutral
    flat = pd.Series([5.0, 5.0, 5.0, np.nan])
    z_flat = zscore_winsorized(flat, direction="higher")
    assert list(z_flat.iloc[:3]) == [50.0, 50.0, 50.0]
    assert np.isnan(z_flat.iloc[3])


def test_normalize_series_sector_neutral_and_small_group_fallback() -> None:
    vals = pd.Series([10.0, 20.0, 30.0, 40.0, 50.0, 100.0])
    # First 5 in SIC 35xx, last 1 in SIC 73xx (falls back to universe-wide)
    sics = pd.Series(["3571", "3572", "3573", "3574", "3575", "7372"])
    out = normalize_series(
        vals,
        "weighted_percentile",
        direction="higher",
        sector_series=sics,
        min_group_size=5,
    )
    # Within SIC 35 group [10..50], 50 is 100.0; in universe, 100 is highest (100.0)
    assert out.iloc[4] == pytest.approx(100.0)
    assert out.iloc[5] == pytest.approx(100.0)
