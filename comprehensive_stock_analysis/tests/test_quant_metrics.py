"""Unit tests for config/metrics.yaml and quant.metrics."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from src.stock_analysis.quant.metrics import compute_metrics, load_metric_registry


def test_metric_registry_meets_prd_counts_and_categories() -> None:
    reg = load_metric_registry()
    assert len(reg) >= 100
    scorable = [m for m in reg if m.scorable]
    assert len(scorable) >= 45
    categories = {m.category for m in reg}
    assert categories == {
        "valuation",
        "profitability",
        "growth",
        "financial_health",
        "dividends",
        "technicals",
        "metadata",
        "line_items",
    }
    assert len({m.id for m in reg}) == len(reg)


def test_compute_metrics_values_and_sic_exclusions() -> None:
    reg = load_metric_registry()
    universe = pd.DataFrame(
        [
            {
                "security_id": "id-tech",
                "ticker": "TECH",
                "cik": "0000000001",
                "name": "Tech Corp",
                "exchange": "Nasdaq",
                "indices": "SP500,NDX",
                "sic": "3571",
                "asset_type": "equity",
            },
            {
                "security_id": "id-bank",
                "ticker": "BANK",
                "cik": "0000000002",
                "name": "Bank Corp",
                "exchange": "NYSE",
                "indices": "SP500",
                "sic": "6021",
                "asset_type": "equity",
            },
        ]
    )

    # 260 trading days of steady rising prices
    start = date(2025, 1, 2)
    dates = [start + timedelta(days=i) for i in range(260)]
    price_rows = []
    for sec_id in ("id-tech", "id-bank"):
        for i, dt in enumerate(dates):
            px = 100.0 + i * 0.1
            price_rows.append(
                {
                    "security_id": sec_id,
                    "date": dt,
                    "open": px - 0.5,
                    "high": px + 0.5,
                    "low": px - 1.0,
                    "close": px,
                    "adj_close": px,
                    "volume": 1_000_000,
                }
            )
    prices_df = pd.DataFrame(price_rows)

    fund = {
        "0000000001": {
            "current": {
                "revenue": 1000.0,
                "cost_of_revenue": 400.0,
                "gross_profit": 600.0,
                "operating_income": 250.0,
                "ebit": 250.0,
                "depreciation_amortization": 50.0,
                "net_income": 200.0,
                "operating_cash_flow": 260.0,
                "capex": 60.0,
                "total_assets": 2000.0,
                "total_liabilities": 800.0,
                "current_assets": 700.0,
                "current_liabilities": 350.0,
                "long_term_debt": 300.0,
                "short_term_debt": 50.0,
                "cash_and_equivalents": 200.0,
                "retained_earnings": 600.0,
                "stockholders_equity": 1200.0,
                "shares_outstanding": 100.0,
                "accounts_receivable": 100.0,
                "inventory": 80.0,
                "sga_expense": 200.0,
                "eps_diluted": 2.0,
            },
            "prior": {
                "revenue": 800.0,
                "cost_of_revenue": 360.0,
                "gross_profit": 440.0,
                "operating_income": 180.0,
                "net_income": 150.0,
                "operating_cash_flow": 190.0,
                "capex": 50.0,
                "total_assets": 1800.0,
                "current_assets": 600.0,
                "current_liabilities": 350.0,
                "long_term_debt": 350.0,
                "stockholders_equity": 1000.0,
                "shares_outstanding": 100.0,
                "accounts_receivable": 90.0,
                "ppe_net": 500.0,
                "depreciation_amortization": 45.0,
                "sga_expense": 170.0,
                "eps_diluted": 1.5,
            },
            "latest_filing_date": date(2025, 9, 15),
        },
        "0000000002": {
            "current": {
                "revenue": 500.0,
                "net_income": 100.0,
                "total_assets": 5000.0,
                "stockholders_equity": 800.0,
                "shares_outstanding": 50.0,
            },
            "prior": {},
            "latest_filing_date": date(2025, 9, 10),
        },
    }

    snap = compute_metrics(universe, prices_df, fund, as_of_date=dates[-1])
    assert len(snap) == 2
    for m in reg:
        assert m.id in snap.columns

    tech = snap[snap["ticker"] == "TECH"].iloc[0]
    # Last close = 100 + 259*0.1 = 125.9; shares = 100 -> mkt_cap = 12590
    assert tech["market_cap"] == pytest.approx(12590.0)
    assert tech["pe_ratio"] == pytest.approx(12590.0 / 200.0)
    assert tech["gross_margin"] == pytest.approx(0.6)
    assert tech["current_ratio"] == pytest.approx(2.0)
    assert tech["free_cash_flow_ttm"] == pytest.approx(200.0)
    assert tech["altman_z"] is not None and not np.isnan(tech["altman_z"])
    assert tech["piotroski_f"] is not None

    # Bank (SIC 6021) excludes Altman Z, Beneish M, EV/EBITDA, Current Ratio
    bank = snap[snap["ticker"] == "BANK"].iloc[0]
    assert pd.isna(bank["altman_z"])
    assert pd.isna(bank["beneish_m"])
    assert np.isnan(bank["ev_to_ebitda"])
    assert np.isnan(bank["current_ratio"])
