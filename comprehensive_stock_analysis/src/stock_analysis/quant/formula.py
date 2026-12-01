"""Safe AST-based mathematical formula sandbox over quantitative metric columns.

Never uses ``eval`` or ``exec``. Only numeric constants, registered metric
identifiers, basic arithmetic operators (``+ - * / **``), unary ``+/-``, and
a strict allowlist of pure vectorized functions (``abs``, ``min``, ``max``,
``log``, ``sqrt``, ``clip``) are permitted.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
import pandas as pd

from .metrics import load_metric_registry

MAX_FORMULA_CHARS = 500
MAX_AST_NODES = 200

_ALLOWED_FUNCTIONS: Dict[str, Tuple[int, int]] = {
    # func_name -> (min_args, max_args)
    "abs": (1, 1),
    "log": (1, 1),
    "sqrt": (1, 1),
    "min": (2, 10),
    "max": (2, 10),
    "clip": (3, 3),
}

_EXTRA_METRIC_IDS = frozenset(
    {"piotroski_f", "altman_z", "beneish_m", "net_insider_buy_90d"}
)


class FormulaValidationError(ValueError):
    """Raised when a user formula violates syntax, safety, or budget rules."""


@dataclass(frozen=True)
class FormulaValidationResult:
    expression: str
    referenced_metrics: List[str]
    node_count: int


def known_metric_ids() -> Set[str]:
    """Return all built-in metric IDs that formulas may reference."""
    ids = {m.id for m in load_metric_registry()}
    ids.update(_EXTRA_METRIC_IDS)
    return ids


def _parse_and_validate(
    expression: str, allowed_metrics: Optional[Set[str]] = None
) -> Tuple[ast.Expression, List[str], int]:
    if not isinstance(expression, str) or not expression.strip():
        raise FormulaValidationError("Formula expression cannot be empty.")
    expr = expression.strip()
    if len(expr) > MAX_FORMULA_CHARS:
        raise FormulaValidationError(
            f"Formula exceeds {MAX_FORMULA_CHARS} characters (got {len(expr)})."
        )

    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise FormulaValidationError(f"Syntax error: {exc.msg}") from exc

    allowed = allowed_metrics if allowed_metrics is not None else known_metric_ids()
    referenced: List[str] = []
    seen_ref: Set[str] = set()
    node_count = 0

    def _visit(node: ast.AST) -> None:
        nonlocal node_count
        node_count += 1
        if node_count > MAX_AST_NODES:
            raise FormulaValidationError(
                f"Formula exceeds maximum complexity ({MAX_AST_NODES} AST nodes)."
            )

        if isinstance(node, ast.Expression):
            _visit(node.body)
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise FormulaValidationError(
                    "Only numeric constants (int/float) are allowed."
                )
        elif isinstance(node, ast.Name):
            if not isinstance(node.ctx, ast.Load):
                raise FormulaValidationError("Assignments are not allowed.")
            if node.id not in allowed:
                raise FormulaValidationError(f"Unknown metric identifier: '{node.id}'.")
            if node.id not in seen_ref:
                seen_ref.add(node.id)
                referenced.append(node.id)
        elif isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.UAdd, ast.USub)):
                raise FormulaValidationError(
                    f"Unsupported unary operator: {type(node.op).__name__}."
                )
            _visit(node.operand)
        elif isinstance(node, ast.BinOp):
            if not isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow)):
                raise FormulaValidationError(
                    f"Unsupported binary operator: {type(node.op).__name__}."
                )
            _visit(node.left)
            _visit(node.right)
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise FormulaValidationError(
                    "Only direct calls to allowed math functions are permitted."
                )
            fname = node.func.id
            if fname not in _ALLOWED_FUNCTIONS:
                raise FormulaValidationError(
                    f"Function '{fname}' is not allowed. "
                    f"Allowed: {', '.join(sorted(_ALLOWED_FUNCTIONS))}."
                )
            if node.keywords:
                raise FormulaValidationError(
                    "Keyword arguments are not supported in formulas."
                )
            min_a, max_a = _ALLOWED_FUNCTIONS[fname]
            if not (min_a <= len(node.args) <= max_a):
                raise FormulaValidationError(
                    f"Function '{fname}' expects {min_a}"
                    + (f"-{max_a}" if min_a != max_a else "")
                    + f" argument(s), got {len(node.args)}."
                )
            for arg in node.args:
                _visit(arg)
        else:
            raise FormulaValidationError(
                f"Disallowed syntax element: {type(node).__name__}."
            )

    _visit(tree)
    return tree, referenced, node_count


def validate_formula(
    expression: str, *, allowed_metrics: Optional[Set[str]] = None
) -> FormulaValidationResult:
    """Validate syntax, safety, complexity, and metric identifiers."""
    _, refs, count = _parse_and_validate(expression, allowed_metrics=allowed_metrics)
    return FormulaValidationResult(
        expression=expression.strip(),
        referenced_metrics=refs,
        node_count=count,
    )


def evaluate_formula(
    expression: str,
    df: pd.DataFrame,
    *,
    allowed_metrics: Optional[Set[str]] = None,
) -> pd.Series:
    """Vectorized safe evaluation of ``expression`` across rows of ``df``."""
    allowed = allowed_metrics
    if allowed is None:
        allowed = known_metric_ids() | {str(c) for c in df.columns}
    tree, _, _ = _parse_and_validate(expression, allowed_metrics=allowed)
    n = len(df)
    if n == 0:
        return pd.Series([], dtype="float64", index=df.index)

    def _eval(node: ast.AST) -> np.ndarray:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            return np.full(n, float(node.value), dtype="float64")
        if isinstance(node, ast.Name):
            if node.id not in df.columns:
                return np.full(n, np.nan, dtype="float64")
            return pd.to_numeric(df[node.id], errors="coerce").to_numpy(dtype="float64")
        if isinstance(node, ast.UnaryOp):
            val = _eval(node.operand)
            return -val if isinstance(node.op, ast.USub) else val
        if isinstance(node, ast.BinOp):
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return np.where(right == 0.0, np.nan, left / right)
            if isinstance(node.op, ast.Pow):
                # Guard extreme exponents to avoid runaway overflow
                safe_exp = np.clip(right, -100.0, 100.0)
                return np.power(left, safe_exp)
        if isinstance(node, ast.Call):
            fname = node.func.id  # type: ignore[attr-defined]
            args = [_eval(a) for a in node.args]
            if fname == "abs":
                return np.abs(args[0])
            if fname == "log":
                return np.where(args[0] > 0.0, np.log(args[0]), np.nan)
            if fname == "sqrt":
                return np.where(args[0] >= 0.0, np.sqrt(args[0]), np.nan)
            if fname == "min":
                out = args[0]
                for a in args[1:]:
                    out = np.minimum(out, a)
                return out
            if fname == "max":
                out = args[0]
                for a in args[1:]:
                    out = np.maximum(out, a)
                return out
            if fname == "clip":
                return np.clip(args[0], args[1], args[2])
        raise FormulaValidationError("Unexpected AST node during evaluation.")

    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        arr = _eval(tree)
    arr = np.where(np.isfinite(arr), arr, np.nan)
    return pd.Series(arr, index=df.index, dtype="float64")


def materialize_custom_formulas(
    df: pd.DataFrame,
    formulas: Sequence[Dict[str, Any]],
    *,
    only_ids: Optional[Iterable[str]] = None,
) -> pd.DataFrame:
    """Return a copy of ``df`` with ``custom:<id>`` columns evaluated."""
    if not formulas:
        return df
    wanted = set(only_ids) if only_ids is not None else None
    out = df.copy()
    for f in formulas:
        fid = str(f["id"])
        col_name = fid if fid.startswith("custom:") else f"custom:{fid}"
        if wanted is not None and col_name not in wanted and fid not in wanted:
            continue
        try:
            out[col_name] = evaluate_formula(str(f["expression"]), out)
        except FormulaValidationError:
            out[col_name] = np.nan
    return out
