"""Unit tests for the safe AST mathematical formula sandbox."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from src.stock_analysis.quant.formula import (
    FormulaValidationError,
    evaluate_formula,
    materialize_custom_formulas,
    validate_formula,
)


def test_formula_valid_arithmetic_and_functions() -> None:
    df = pd.DataFrame(
        {
            "roic": [0.25, 0.0, -0.10],
            "fcf_yield": [0.05, 0.04, 0.02],
            "pe_ratio": [20.0, 0.0, -5.0],
        }
    )
    res = evaluate_formula(
        "clip(roic, 0, 1) * fcf_yield + abs(-0.01) + sqrt(max(pe_ratio, 0))",
        df,
    )
    assert pytest.approx(res.iloc[0], rel=1e-6) == 0.25 * 0.05 + 0.01 + np.sqrt(20.0)
    assert pytest.approx(res.iloc[1], rel=1e-6) == 0.01
    assert pytest.approx(res.iloc[2], rel=1e-6) == 0.01


def test_formula_divide_by_zero_and_domain_errors_to_nan() -> None:
    df = pd.DataFrame({"roic": [0.2, 0.1], "pe_ratio": [0.0, -4.0]})
    div = evaluate_formula("roic / pe_ratio", df)
    assert np.isnan(div.iloc[0])
    assert pytest.approx(div.iloc[1], rel=1e-6) == -0.025

    lg = evaluate_formula("log(pe_ratio)", df)
    assert np.isnan(lg.iloc[0])
    assert np.isnan(lg.iloc[1])

    sq = evaluate_formula("sqrt(pe_ratio)", df)
    assert sq.iloc[0] == 0.0
    assert np.isnan(sq.iloc[1])


@pytest.mark.parametrize(
    "bad_expr",
    [
        "",
        "roic.__class__",
        "__import__('os').system('id')",
        "(lambda x: x)(roic)",
        "[x for x in roic]",
        "roic[0]",
        "unknown_metric_xyz + 1",
        "eval('1+1')",
        "clip(roic, 0)",  # wrong arity
        "roic + 'abc'",
        "1 + " * 120 + "1",  # exceeds AST node cap
        "1" * 505,  # exceeds char cap
    ],
)
def test_formula_rejects_unsafe_or_invalid_expressions(bad_expr: str) -> None:
    with pytest.raises(FormulaValidationError):
        validate_formula(bad_expr)


def test_materialize_custom_formulas() -> None:
    df = pd.DataFrame({"roic": [0.3, 0.1], "fcf_yield": [0.04, 0.02]})
    out = materialize_custom_formulas(
        df,
        [{"id": "abc123", "expression": "roic + fcf_yield"}],
    )
    assert "custom:abc123" in out.columns
    assert pytest.approx(out["custom:abc123"].iloc[0], rel=1e-6) == 0.34
