"""Multi-factor screener, custom model CRUD, audit, comparison, and quant status."""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from typing import Any, Dict, List, Literal, Optional

import pandas as pd
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ...config.settings import settings
from ...quant.metrics import load_metric_registry
from ...quant.scoring.engine import audit_symbol, compare_models, score_universe
from ...quant.scoring.presets import get_preset, load_presets
from ...quant.scoring.schemas import (
    AuditResponse,
    CompareModelsResponse,
    FactorWeight,
    SavedModelCreate,
    SavedModelOut,
    SavedModelUpdate,
    ScoredRow,
    ScoreResponse,
    ScoringModelSpec,
    UniverseFilter,
)
from ...quant.snapshot import get_latest_snapshot_meta, load_latest_snapshot_df
from ...quant.universe import load_security_master
from .. import db

router = APIRouter(prefix="/api", tags=["screener"])

_DEFAULT_DISPLAY_METRICS = [
    "market_cap",
    "close_price",
    "pe_ratio",
    "ev_to_ebitda",
    "fcf_yield",
    "roic",
    "operating_margin",
    "revenue_growth_1y",
    "debt_to_equity",
    "return_6m",
    "dividend_yield",
]


class ScoreRequest(BaseModel):
    preset_id: Optional[str] = "weighted_ranking"
    model_id: Optional[str] = None
    model: Optional[ScoringModelSpec] = None
    filters: List[UniverseFilter] = Field(default_factory=list)
    missing_policy: Optional[Literal["renormalize", "exclude"]] = None
    sector_neutral: Optional[bool] = None
    columns: List[str] = Field(default_factory=list)
    sort_by: str = "rank"
    sort_dir: Literal["asc", "desc"] = "asc"
    limit: int = Field(default=100, ge=1, le=5000)
    offset: int = Field(default=0, ge=0)


class AuditRequest(BaseModel):
    preset_id: Optional[str] = "weighted_ranking"
    model_id: Optional[str] = None
    model: Optional[ScoringModelSpec] = None
    filters: List[UniverseFilter] = Field(default_factory=list)
    missing_policy: Optional[Literal["renormalize", "exclude"]] = None
    sector_neutral: Optional[bool] = None


class ModelRef(BaseModel):
    preset_id: Optional[str] = None
    model_id: Optional[str] = None
    model: Optional[ScoringModelSpec] = None


class CompareRequest(BaseModel):
    model_a: ModelRef
    model_b: ModelRef
    filters: List[UniverseFilter] = Field(default_factory=list)
    limit: int = Field(default=200, ge=1, le=5000)


def _row_to_saved_model(row: Dict[str, Any]) -> SavedModelOut:
    factors = [FactorWeight(**f) for f in json.loads(row.get("factors_json") or "[]")]
    filters = [UniverseFilter(**f) for f in json.loads(row.get("filters_json") or "[]")]
    return SavedModelOut(
        id=str(row["id"]),
        name=str(row["name"]),
        description=str(row.get("description") or ""),
        method=str(row["method"]),
        sector_neutral=bool(row.get("sector_neutral")),
        missing_policy=str(row.get("missing_policy") or "renormalize"),
        factors=factors,
        filters=filters,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def resolve_model_spec(
    *,
    preset_id: Optional[str] = None,
    model_id: Optional[str] = None,
    model: Optional[ScoringModelSpec] = None,
) -> ScoringModelSpec:
    """Resolve an explicit spec, saved SQLite model, or named preset."""
    if model is not None:
        return model
    if model_id:
        row = db.get_scoring_model(model_id)
        if row is None:
            raise HTTPException(status_code=404, detail="Saved scoring model not found")
        saved = _row_to_saved_model(row)
        return ScoringModelSpec(
            id=saved.id,
            name=saved.name,
            description=saved.description,
            method=saved.method,  # type: ignore[arg-type]
            factors=saved.factors,
            filters=saved.filters,
            missing_policy=saved.missing_policy,  # type: ignore[arg-type]
            sector_neutral=saved.sector_neutral,
        )
    pid = preset_id or "weighted_ranking"
    try:
        return get_preset(pid)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Unknown preset: {pid}")


def _load_snapshot_or_404() -> tuple[pd.DataFrame, Dict[str, Any]]:
    from ...quant.formula import materialize_custom_formulas

    try:
        df, meta = load_latest_snapshot_df()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    formulas = db.list_custom_formulas()
    if formulas:
        df = materialize_custom_formulas(df, formulas)
    return df, meta


def _opt_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 4) if math.isfinite(f) else None


@router.get("/quant/status")
def quant_status() -> Dict[str, Any]:
    meta = get_latest_snapshot_meta()
    uni = load_security_master()
    active_cnt = int(uni["active"].astype(bool).sum()) if not uni.empty else 0
    return {
        "quant_enabled": settings.quant_enabled,
        "universe_total": len(uni),
        "universe_active": active_cnt,
        "latest_snapshot": meta,
    }


@router.get("/screener/metrics")
def list_screener_metrics() -> Dict[str, Any]:
    registry = load_metric_registry()
    by_cat: Dict[str, List[Dict[str, Any]]] = {}
    items: List[Dict[str, Any]] = []
    for m in registry:
        entry = {
            "id": m.id,
            "label": m.label,
            "category": m.category,
            "unit": m.unit,
            "direction": m.direction,
            "scorable": m.scorable,
            "formula": m.formula,
            "inapplicable_sics": m.inapplicable_sics,
        }
        items.append(entry)
        by_cat.setdefault(m.category, []).append(entry)
    # Include forensic indicators so custom models can weight them too.
    forensic_items = [
        {
            "id": "piotroski_f",
            "label": "Piotroski F-Score",
            "category": "financial_health",
            "unit": "pts",
            "direction": "higher",
            "scorable": True,
            "formula": "9-point accounting strength score (0-9)",
            "inapplicable_sics": [],
        },
        {
            "id": "altman_z",
            "label": "Altman Z-Score",
            "category": "financial_health",
            "unit": "pts",
            "direction": "higher",
            "scorable": True,
            "formula": "1.2*X1 + 1.4*X2 + 3.3*X3 + 0.6*X4 + 1.0*X5",
            "inapplicable_sics": ["6000-6999", "4900-4999"],
        },
        {
            "id": "beneish_m",
            "label": "Beneish M-Score",
            "category": "financial_health",
            "unit": "pts",
            "direction": "lower",
            "scorable": True,
            "formula": "8-variable earnings manipulation score (flag > -1.78)",
            "inapplicable_sics": ["6000-6999"],
        },
    ]
    items.extend(forensic_items)
    by_cat.setdefault("financial_health", []).extend(forensic_items)
    for cf in db.list_custom_formulas():
        entry = {
            "id": f"custom:{cf['id']}",
            "label": cf["name"],
            "category": "custom",
            "unit": cf.get("unit") or "number",
            "direction": cf.get("direction") or "higher",
            "scorable": True,
            "formula": cf["expression"],
            "inapplicable_sics": [],
        }
        items.append(entry)
        by_cat.setdefault("custom", []).append(entry)
    return {"total": len(items), "items": items, "by_category": by_cat}


@router.get("/screener/presets")
def list_screener_presets() -> Dict[str, Any]:
    presets = load_presets()
    return {
        "items": [spec.model_dump() for spec in presets.values()],
    }


@router.post("/screener/score", response_model=ScoreResponse)
def score_screener(req: ScoreRequest) -> ScoreResponse:
    snap_df, meta = _load_snapshot_or_404()
    spec = resolve_model_spec(
        preset_id=req.preset_id, model_id=req.model_id, model=req.model
    )
    res = score_universe(
        snap_df,
        spec,
        filters=req.filters,
        missing_policy=req.missing_policy,
        sector_neutral=req.sector_neutral,
    )
    df = res.scored_df

    if not df.empty and req.sort_by in df.columns:
        asc = req.sort_dir == "asc"
        sort_cols = (
            [req.sort_by] if req.sort_by == "ticker" else [req.sort_by, "ticker"]
        )
        asc_flags = [asc] if req.sort_by == "ticker" else [asc, True]
        df = df.sort_values(
            by=sort_cols,
            ascending=asc_flags,
            na_position="last",
            kind="mergesort",
        )

    total_scored = len(df)
    window = df.iloc[req.offset : req.offset + req.limit]

    # Include active factor metrics + requested columns + defaults
    display_cols = list(
        dict.fromkeys(
            [f.metric_id for f in spec.factors]
            + list(req.columns)
            + _DEFAULT_DISPLAY_METRICS
        )
    )

    items: List[ScoredRow] = []
    for row in window.to_dict(orient="records"):
        metrics_map = {
            c: _opt_float(row.get(c))
            for c in display_cols
            if c in row and c not in {"piotroski_f", "altman_z", "beneish_m"}
        }
        pf_raw = row.get("piotroski_f")
        items.append(
            ScoredRow(
                rank=int(row["rank"]),
                security_id=str(row["security_id"]),
                ticker=str(row["ticker"]),
                name=str(row["name"]),
                exchange=str(row["exchange"]),
                indices=row.get("indices"),
                sic=row.get("sic"),
                composite_score=float(row["composite_score"]),
                piotroski_f=int(pf_raw) if pd.notna(pf_raw) else None,
                altman_z=_opt_float(row.get("altman_z")),
                beneish_m=_opt_float(row.get("beneish_m")),
                metrics=metrics_map,
                missing_count=int(row.get("missing_count", 0)),
            )
        )

    return ScoreResponse(
        snapshot_date=meta.get("date"),
        model_name=spec.name,
        method=spec.method,
        missing_policy=req.missing_policy or spec.missing_policy,
        sector_neutral=(
            spec.sector_neutral if req.sector_neutral is None else req.sector_neutral
        ),
        total_universe=res.total_universe,
        filtered_count=res.filtered_count,
        scored_count=total_scored,
        elapsed_ms=res.elapsed_ms,
        items=items,
    )


@router.post("/screener/score/{symbol}/audit", response_model=AuditResponse)
def score_symbol_audit(symbol: str, req: AuditRequest) -> AuditResponse:
    snap_df, meta = _load_snapshot_or_404()
    spec = resolve_model_spec(
        preset_id=req.preset_id, model_id=req.model_id, model=req.model
    )
    try:
        return audit_symbol(
            snap_df,
            symbol,
            spec,
            filters=req.filters,
            missing_policy=req.missing_policy,
            sector_neutral=req.sector_neutral,
            snapshot_date=meta.get("date"),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/screener/compare", response_model=CompareModelsResponse)
def compare_screener_models(req: CompareRequest) -> CompareModelsResponse:
    snap_df, meta = _load_snapshot_or_404()
    spec_a = resolve_model_spec(
        preset_id=req.model_a.preset_id or "weighted_ranking",
        model_id=req.model_a.model_id,
        model=req.model_a.model,
    )
    spec_b = resolve_model_spec(
        preset_id=req.model_b.preset_id or "magic_formula",
        model_id=req.model_b.model_id,
        model=req.model_b.model,
    )
    cmp_res = compare_models(
        snap_df,
        spec_a,
        spec_b,
        filters=req.filters,
        snapshot_date=meta.get("date"),
    )
    cmp_res.items = cmp_res.items[: req.limit]
    return cmp_res


@router.get("/screener/models", response_model=List[SavedModelOut])
def get_saved_models() -> List[SavedModelOut]:
    return [_row_to_saved_model(r) for r in db.list_scoring_models()]


@router.post("/screener/models", response_model=SavedModelOut, status_code=201)
def create_saved_model(req: SavedModelCreate) -> SavedModelOut:
    row = {
        "id": uuid.uuid4().hex,
        "name": req.name.strip(),
        "description": req.description,
        "method": req.method,
        "sector_neutral": req.sector_neutral,
        "missing_policy": req.missing_policy,
        "factors_json": json.dumps([f.model_dump() for f in req.factors]),
        "filters_json": json.dumps([f.model_dump() for f in req.filters]),
    }
    try:
        created = db.create_scoring_model(row)
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"Scoring model {req.name!r} already exists",
        )
    return _row_to_saved_model(created)


@router.put("/screener/models/{model_id}", response_model=SavedModelOut)
def update_saved_model(model_id: str, req: SavedModelUpdate) -> SavedModelOut:
    updates: Dict[str, Any] = {}
    if req.name is not None:
        updates["name"] = req.name.strip()
    if req.description is not None:
        updates["description"] = req.description
    if req.method is not None:
        updates["method"] = req.method
    if req.sector_neutral is not None:
        updates["sector_neutral"] = req.sector_neutral
    if req.missing_policy is not None:
        updates["missing_policy"] = req.missing_policy
    if req.factors is not None:
        updates["factors_json"] = json.dumps([f.model_dump() for f in req.factors])
    if req.filters is not None:
        updates["filters_json"] = json.dumps([f.model_dump() for f in req.filters])

    try:
        updated = db.update_scoring_model(model_id, updates)
    except sqlite3.IntegrityError:
        raise HTTPException(
            status_code=409, detail="A scoring model with that name already exists"
        )
    if updated is None:
        raise HTTPException(status_code=404, detail="Scoring model not found")
    return _row_to_saved_model(updated)


@router.delete("/screener/models/{model_id}", status_code=204)
def delete_saved_model(model_id: str) -> None:
    if not db.delete_scoring_model(model_id):
        raise HTTPException(status_code=404, detail="Scoring model not found")
