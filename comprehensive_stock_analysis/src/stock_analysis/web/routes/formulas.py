"""Custom mathematical formula sandbox CRUD & preview endpoints."""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any, Dict, Literal, Optional

import numpy as np
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ...quant.formula import (
    FormulaValidationError,
    evaluate_formula,
    validate_formula,
)
from ...quant.snapshot import load_latest_snapshot_df
from .. import db

router = APIRouter(prefix="/api", tags=["formulas"])


class FormulaValidateRequest(BaseModel):
    expression: str = Field(..., min_length=1, max_length=500)


class FormulaCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    expression: str = Field(..., min_length=1, max_length=500)
    description: str = Field(default="", max_length=300)
    direction: Literal["higher", "lower"] = "higher"
    unit: str = Field(default="number", max_length=24)


class FormulaUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=80)
    expression: Optional[str] = Field(default=None, min_length=1, max_length=500)
    description: Optional[str] = Field(default=None, max_length=300)
    direction: Optional[Literal["higher", "lower"]] = None
    unit: Optional[str] = Field(default=None, max_length=24)


def _preview_stats(expression: str) -> Optional[Dict[str, Any]]:
    try:
        df, _ = load_latest_snapshot_df()
    except FileNotFoundError:
        return None
    series = evaluate_formula(expression, df).dropna()
    if series.empty:
        return {
            "rows_evaluated": len(df),
            "non_null": 0,
            "min": None,
            "median": None,
            "max": None,
        }
    vals = series.to_numpy(dtype="float64")
    return {
        "rows_evaluated": len(df),
        "non_null": int(len(vals)),
        "min": round(float(np.min(vals)), 4),
        "median": round(float(np.median(vals)), 4),
        "max": round(float(np.max(vals)), 4),
    }


def _enrich_row(row: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(row)
    out["metric_id"] = f"custom:{row['id']}"
    return out


@router.get("/formulas")
def list_formulas() -> Dict[str, Any]:
    rows = [_enrich_row(r) for r in db.list_custom_formulas()]
    return {"count": len(rows), "items": rows}


@router.post("/formulas/validate")
def validate_formula_endpoint(req: FormulaValidateRequest) -> Dict[str, Any]:
    try:
        res = validate_formula(req.expression)
    except FormulaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    preview = _preview_stats(res.expression)
    return {
        "valid": True,
        "expression": res.expression,
        "referenced_metrics": res.referenced_metrics,
        "node_count": res.node_count,
        "preview": preview,
    }


@router.post("/formulas", status_code=201)
def create_formula(req: FormulaCreateRequest) -> Dict[str, Any]:
    try:
        res = validate_formula(req.expression)
    except FormulaValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    fid = uuid.uuid4().hex[:10]
    try:
        row = db.create_custom_formula(
            {
                "id": fid,
                "name": req.name.strip(),
                "expression": res.expression,
                "description": req.description.strip(),
                "direction": req.direction,
                "unit": req.unit.strip() or "number",
            }
        )
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"A formula named '{req.name.strip()}' already exists.",
        )
    return _enrich_row(row)


@router.put("/formulas/{formula_id}")
def update_formula(formula_id: str, req: FormulaUpdateRequest) -> Dict[str, Any]:
    existing = db.get_custom_formula(formula_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Custom formula not found")
    updates: Dict[str, Any] = {}
    if req.expression is not None:
        try:
            res = validate_formula(req.expression)
        except FormulaValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        updates["expression"] = res.expression
    if req.name is not None:
        updates["name"] = req.name.strip()
    if req.description is not None:
        updates["description"] = req.description.strip()
    if req.direction is not None:
        updates["direction"] = req.direction
    if req.unit is not None:
        updates["unit"] = req.unit.strip() or "number"
    try:
        updated = db.update_custom_formula(formula_id, updates)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="Formula name already exists.")
    return _enrich_row(updated or existing)


@router.delete("/formulas/{formula_id}", status_code=204)
def delete_formula(formula_id: str) -> None:
    if not db.delete_custom_formula(formula_id):
        raise HTTPException(status_code=404, detail="Custom formula not found")
