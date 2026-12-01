"""Unit tests for quant.scoring.engine (filters, missing rules, audit, speed)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.stock_analysis.quant.scoring.engine import (
    audit_symbol,
    compare_models,
    score_universe,
)
from src.stock_analysis.quant.scoring.presets import get_preset
from src.stock_analysis.quant.scoring.schemas import (
    FactorWeight,
    ScoringModelSpec,
    UniverseFilter,
)


def _sample_df() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "security_id": "id-a",
                "ticker": "AAA",
                "name": "Alpha",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "market_cap": 10_000_000_000.0,
                "pe_ratio": 10.0,
                "roic": 0.30,
                "fcf_yield": 0.08,
                "piotroski_f": 8,
                "altman_z": 4.2,
                "beneish_m": -2.4,
            },
            {
                "security_id": "id-b",
                "ticker": "BBB",
                "name": "Beta",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "3572",
                "market_cap": 5_000_000_000.0,
                "pe_ratio": 20.0,
                "roic": np.nan,  # missing ROIC
                "fcf_yield": 0.06,
                "piotroski_f": 7,
                "altman_z": 3.5,
                "beneish_m": -2.2,
            },
            {
                "security_id": "id-c",
                "ticker": "CCC",
                "name": "Gamma",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "3573",
                "market_cap": 500_000_000.0,
                "pe_ratio": 5.0,  # cheap micro/small-cap
                "roic": 0.40,
                "fcf_yield": 0.12,
                "piotroski_f": 9,
                "altman_z": 5.0,
                "beneish_m": -2.8,
            },
        ]
    )


def test_filter_before_scoring_changes_percentiles_and_missing_policies() -> None:
    df = _sample_df()
    model = ScoringModelSpec(
        name="Test Model",
        method="weighted_percentile",
        missing_policy="renormalize",
        factors=[
            FactorWeight(metric_id="pe_ratio", weight=0.5, direction="lower"),
            FactorWeight(metric_id="roic", weight=0.5, direction="higher"),
        ],
    )

    # Without filter: CCC (pe=5) is #1, AAA (pe=10) gets pe_ratio percentile 50.0
    res_all = score_universe(df, model)
    aaa_all = res_all.scored_df[res_all.scored_df["ticker"] == "AAA"].iloc[0]
    bbb_all = res_all.scored_df[res_all.scored_df["ticker"] == "BBB"].iloc[0]
    assert bbb_all["missing_count"] == 1
    assert len(res_all.scored_df) == 3

    # With market_cap >= 1B filter applied BEFORE scoring, CCC drops out so AAA is #1!
    flt = [UniverseFilter(field="market_cap", op="gte", value=1_000_000_000.0)]
    res_filt = score_universe(df, model, filters=flt)
    assert res_filt.filtered_count == 2
    aaa_filt = res_filt.scored_df[res_filt.scored_df["ticker"] == "AAA"].iloc[0]
    assert aaa_filt["composite_score"] > aaa_all["composite_score"]
    assert aaa_filt["rank"] == 1

    # Missing policy = exclude drops BBB
    res_excl = score_universe(df, model, missing_policy="exclude")
    assert set(res_excl.scored_df["ticker"]) == {"AAA", "CCC"}


def test_audit_reconciles_within_0_01_for_additive_and_geometric_models() -> None:
    df = _sample_df()
    for method in ("weighted_percentile", "zscore", "geometric_mean"):
        model = ScoringModelSpec(
            name=f"M-{method}",
            method=method,  # type: ignore[arg-type]
            missing_policy="renormalize",
            factors=[
                FactorWeight(metric_id="pe_ratio", weight=0.4, direction="lower"),
                FactorWeight(metric_id="roic", weight=0.3, direction="higher"),
                FactorWeight(metric_id="fcf_yield", weight=0.3, direction="higher"),
            ],
        )
        audit = audit_symbol(df, "BBB", model, snapshot_date="2026-12-01")
        total_pts = sum(b.weighted_points for b in audit.breakdown)
        assert abs(total_pts - audit.composite_score) <= 0.01
        # BBB is missing roic, so its effective weight on roic is 0 and others scale up
        roic_row = next(b for b in audit.breakdown if b.metric_id == "roic")
        assert roic_row.effective_weight == 0.0
        assert sum(b.effective_weight for b in audit.breakdown) == pytest.approx(
            1.0, abs=1e-3
        )
        assert audit.breakdown[0].sector_median is not None


def test_compare_models_reports_rank_and_score_deltas() -> None:
    df = _sample_df()
    m1 = ScoringModelSpec(
        name="Value",
        factors=[FactorWeight(metric_id="pe_ratio", weight=1.0, direction="lower")],
    )
    m2 = ScoringModelSpec(
        name="Quality",
        factors=[FactorWeight(metric_id="fcf_yield", weight=1.0, direction="higher")],
    )
    cmp_res = compare_models(df, m1, m2, snapshot_date="2026-12-01")
    assert cmp_res.total_compared == 3
    by_sym = {it.ticker: it for it in cmp_res.items}
    assert by_sym["CCC"].rank_a == 1
    assert by_sym["CCC"].rank_b == 1
    assert by_sym["CCC"].rank_delta == 0


@pytest.mark.slow
def test_scoring_5000_rows_under_100ms() -> None:
    rng = np.random.default_rng(42)
    n = 5000
    big_df = pd.DataFrame(
        {
            "security_id": [f"id-{i}" for i in range(n)],
            "ticker": [f"T{i:04d}" for i in range(n)],
            "name": [f"Company {i}" for i in range(n)],
            "exchange": ["Nasdaq"] * n,
            "indices": ["SP500"] * n,
            "sic": ["3571"] * n,
            "pe_ratio": rng.uniform(5, 80, n),
            "ev_to_ebitda": rng.uniform(4, 40, n),
            "fcf_yield": rng.uniform(-0.05, 0.15, n),
            "roic": rng.uniform(-0.1, 0.4, n),
            "operating_margin": rng.uniform(-0.1, 0.5, n),
            "revenue_growth_1y": rng.uniform(-0.2, 0.6, n),
            "debt_to_equity": rng.uniform(0.0, 3.0, n),
            "momentum_12m_1m": rng.uniform(-0.4, 1.2, n),
        }
    )
    model = get_preset("weighted_ranking")
    # Warm-up metric registry/numpy caches, then assert < 100ms
    score_universe(big_df, model)
    res = score_universe(big_df, model)
    assert len(res.scored_df) == n
    assert res.elapsed_ms < 100.0
