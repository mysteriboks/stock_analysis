"""Unit tests for quant.forensics (Piotroski F, Altman Z, Beneish M)."""

from __future__ import annotations

import pytest

from src.stock_analysis.quant.forensics import (
    altman_z_score,
    beneish_m_score,
    piotroski_f_score,
)


def test_piotroski_f_score_perfect_9_and_weak_0() -> None:
    # Textbook 9/9 improving company
    prev = {
        "net_income": 50.0,
        "total_assets": 1000.0,
        "long_term_debt": 200.0,
        "current_assets": 300.0,
        "current_liabilities": 200.0,
        "shares_outstanding": 100.0,
        "gross_profit": 300.0,
        "revenue": 1000.0,
    }
    curr = {
        "net_income": 100.0,
        "operating_cash_flow": 140.0,
        "total_assets": 1000.0,
        "long_term_debt": 150.0,
        "current_assets": 360.0,
        "current_liabilities": 200.0,
        "shares_outstanding": 95.0,
        "gross_profit": 400.0,
        "revenue": 1200.0,
    }
    res9 = piotroski_f_score(curr, prev)
    assert res9.value == 9.0
    assert all(v == 1 for v in res9.components.values())

    # Weak 0/9 deteriorating company
    weak_curr = {
        "net_income": -20.0,
        "operating_cash_flow": -30.0,
        "total_assets": 1000.0,
        "long_term_debt": 350.0,
        "current_assets": 220.0,
        "current_liabilities": 200.0,
        "shares_outstanding": 120.0,
        "gross_profit": 200.0,
        "revenue": 900.0,
    }
    res0 = piotroski_f_score(weak_curr, prev)
    assert res0.value == 0.0
    assert all(v == 0 for v in res0.components.values())


def test_altman_z_score_worked_example_and_sector_exclusions() -> None:
    curr = {
        "current_assets": 500.0,
        "current_liabilities": 200.0,
        "retained_earnings": 400.0,
        "ebit": 150.0,
        "total_liabilities": 500.0,
        "revenue": 1200.0,
        "total_assets": 1000.0,
    }
    # X1=0.3, X2=0.4, X3=0.15, X4=1000/500=2.0, X5=1.2
    # Z = 1.2*0.3 + 1.4*0.4 + 3.3*0.15 + 0.6*2.0 + 1.0*1.2 = 3.815
    res = altman_z_score(curr, market_cap=1000.0, sic="3571")
    assert res.value == pytest.approx(3.815, abs=1e-4)
    assert res.flag is False

    # Excluded financials and utilities
    fin = altman_z_score(curr, market_cap=1000.0, sic="6021")
    assert fin.value is None
    assert "6021" in (fin.reason_if_none or "")

    util = altman_z_score(curr, market_cap=1000.0, sic="4911")
    assert util.value is None
    assert "4911" in (util.reason_if_none or "")


def test_beneish_m_score_clean_vs_manipulator_and_financial_exclusion() -> None:
    prev = {
        "revenue": 1000.0,
        "cost_of_revenue": 600.0,
        "accounts_receivable": 100.0,
        "current_assets": 400.0,
        "ppe_net": 300.0,
        "total_assets": 1000.0,
        "depreciation_amortization": 30.0,
        "sga_expense": 150.0,
        "current_liabilities": 200.0,
        "long_term_debt": 200.0,
    }
    # Steady clean company -> all ratios ~1.0, TATA <= 0 -> M < -1.78
    clean_curr = {
        **prev,
        "net_income": 100.0,
        "operating_cash_flow": 130.0,
    }
    clean = beneish_m_score(clean_curr, prev, sic="3571")
    assert clean.value is not None
    assert clean.value < -1.78
    assert clean.flag is False

    # Aggressive receivables, margin compression, positive accruals -> M > -1.78
    agg_curr = {
        "revenue": 1400.0,
        "cost_of_revenue": 950.0,
        "accounts_receivable": 350.0,
        "current_assets": 550.0,
        "ppe_net": 250.0,
        "total_assets": 1100.0,
        "depreciation_amortization": 15.0,
        "sga_expense": 250.0,
        "current_liabilities": 220.0,
        "long_term_debt": 300.0,
        "net_income": 250.0,
        "operating_cash_flow": 20.0,
    }
    flagged = beneish_m_score(agg_curr, prev, sic="3571")
    assert flagged.value is not None
    assert flagged.value > -1.78
    assert flagged.flag is True

    # Excluded financials
    fin = beneish_m_score(clean_curr, prev, sic="6021")
    assert fin.value is None
