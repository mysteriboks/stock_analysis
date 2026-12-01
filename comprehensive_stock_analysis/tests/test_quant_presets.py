"""Unit tests for the 9 preset scoring methodologies."""

from __future__ import annotations

import pandas as pd

from src.stock_analysis.quant.scoring.engine import score_universe
from src.stock_analysis.quant.scoring.presets import get_preset, load_presets

EXPECTED_PRESETS = {
    "weighted_ranking",
    "zscore_composite",
    "balanced_geometric",
    "magic_formula",
    "piotroski",
    "income_dividends",
    "low_volatility",
    "garp",
    "trending_value",
}


def _toy_snapshot() -> pd.DataFrame:
    rows = []
    for i in range(10):
        # S0 is best value+quality+momentum; S9 is weakest; S8 is a bank (SIC 6021)
        rows.append(
            {
                "security_id": f"id-{i}",
                "ticker": f"S{i}",
                "name": f"Stock {i}",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX" if i < 5 else "SP500",
                "sic": "6021" if i == 8 else "3571",
                "pe_ratio": 8.0 + i * 3.0,
                "pb_ratio": 1.0 + i * 0.5,
                "ps_ratio": 1.0 + i * 0.4,
                "ev_to_ebitda": 5.0 + i * 2.0,
                "earnings_yield": 0.12 - i * 0.01,
                "fcf_yield": 0.10 - i * 0.008,
                "ebit_ev_yield": 0.15 - i * 0.012,
                "shareholder_yield": 0.06 - i * 0.005,
                "roic": 0.30 - i * 0.025,
                "roe": 0.35 - i * 0.03,
                "roa": 0.18 - i * 0.015,
                "operating_margin": 0.30 - i * 0.02,
                "net_margin": 0.22 - i * 0.015,
                "revenue_growth_1y": 0.25 - i * 0.02,
                "eps_growth_1y": 0.30 - i * 0.025,
                "peg_ratio": 0.5 + i * 0.3,
                "debt_to_equity": 0.1 + i * 0.2,
                "current_ratio": 3.0 - i * 0.2,
                "dividend_yield": 0.05 - i * 0.004,
                "fcf_payout_ratio": 0.20 + i * 0.05,
                "dividend_payout_ratio": 0.25 + i * 0.05,
                "volatility_1y": 0.12 + i * 0.03,
                "volatility_60d": 0.11 + i * 0.03,
                "max_drawdown_1y": -0.05 - i * 0.03,
                "atr_pct_14": 0.01 + i * 0.004,
                "return_6m": 0.35 - i * 0.04,
                "momentum_12m_1m": 0.40 - i * 0.04,
                "piotroski_f": 9 - (i % 8),
                "altman_z": None if i == 8 else 5.0 - i * 0.3,
                "beneish_m": None if i == 8 else -2.5 + i * 0.1,
            }
        )
    return pd.DataFrame(rows)


def test_all_nine_presets_load_and_score_toy_universe() -> None:
    presets = load_presets()
    assert set(presets.keys()) == EXPECTED_PRESETS

    df = _toy_snapshot()
    for pid, spec in presets.items():
        res = score_universe(df, spec)
        assert not res.scored_df.empty, f"{pid} returned empty"
        top = res.scored_df.iloc[0]
        assert top["ticker"] == "S0", f"{pid} top ticker was {top['ticker']}"

    # Magic Formula must exclude S8 (SIC 6021 bank)
    mf = score_universe(df, get_preset("magic_formula")).scored_df
    assert "S8" not in set(mf["ticker"])

    # Trending Value keeps top decile (ceil(10 * 0.10) = 1 stock)
    tv = score_universe(df, get_preset("trending_value")).scored_df
    assert len(tv) == 1
    assert tv.iloc[0]["ticker"] == "S0"
