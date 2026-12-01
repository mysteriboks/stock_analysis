"""Unit tests for quant.quality."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.stock_analysis.quant.quality import evaluate_quality


def _valid_df(n: int = 500) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "security_id": [f"id-{i}" for i in range(n)],
            "close_price": [100.0] * n,
            "market_cap": [1_000_000_000.0] * n,
            "revenue_ttm": [500_000_000.0] * n,
            "net_income_ttm": [50_000_000.0] * n,
            "total_assets": [800_000_000.0] * n,
            "pe_ratio": [20.0] * n,
        }
    )


def test_quality_passes_and_records_outliers_without_dropping() -> None:
    df = _valid_df(500)
    df.loc[0, "pe_ratio"] = 2500.0  # outlier, should warn, not fail
    report = evaluate_quality(df, prev_latest={"row_count": 500}, min_rows=480)
    assert report.passed is True
    assert report.row_count == 500
    assert report.outlier_counts["pe_ratio"] == 1
    assert report.warnings


def test_quality_fails_on_floor_delta_duplicates_and_null_ceiling() -> None:
    small = _valid_df(10)
    r_small = evaluate_quality(small, min_rows=480)
    assert r_small.passed is False
    assert any("below minimum floor" in f for f in r_small.failures)

    delta = _valid_df(500)
    r_delta = evaluate_quality(delta, prev_latest={"row_count": 700}, min_rows=480)
    assert r_delta.passed is False
    assert any("deviates" in f for f in r_delta.failures)

    dup = _valid_df(500)
    dup.loc[1, "security_id"] = dup.loc[0, "security_id"]
    r_dup = evaluate_quality(dup, min_rows=480)
    assert r_dup.passed is False
    assert any("duplicate" in f for f in r_dup.failures)

    nulls = _valid_df(500)
    nulls.loc[:100, "close_price"] = np.nan  # >20% null (>5% ceiling)
    r_nulls = evaluate_quality(nulls, min_rows=480)
    assert r_nulls.passed is False
    assert any("close_price" in f for f in r_nulls.failures)
