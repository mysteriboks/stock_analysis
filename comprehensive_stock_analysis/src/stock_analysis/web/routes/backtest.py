"""Backtest submission, polling, trade log, and run history endpoints."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query

from ...quant.backtest.pit_store import load_pit_months
from ...quant.backtest.runner import backtest_runner
from ...quant.backtest.schemas import BacktestRequest, BacktestStatusResponse
from .. import db
from .screener import resolve_model_spec

router = APIRouter(prefix="/api", tags=["backtest"])


def _read_artifact(path_str: Optional[str]) -> Optional[Dict[str, Any]]:
    if not path_str:
        return None
    p = Path(path_str)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


@router.get("/backtest/status")
def pit_backtest_status() -> Dict[str, Any]:
    """Return available PIT month range so the UI can show readiness."""
    pit = load_pit_months()
    keys = sorted(pit.keys())
    return {
        "pit_months": len(keys),
        "start_month": keys[0] if keys else None,
        "end_month": keys[-1] if keys else None,
        "ready": len(keys) >= 2,
    }


@router.post("/backtest", response_model=BacktestStatusResponse, status_code=202)
def submit_backtest(req: BacktestRequest) -> BacktestStatusResponse:
    spec = resolve_model_spec(
        preset_id=req.preset_id,
        model_id=req.model_id,
        model=req.model,
    )
    row = backtest_runner.submit(req, spec)
    return BacktestStatusResponse(
        id=row["id"],
        model_name=row["model_name"],
        status=row["status"],
        progress=float(row.get("progress") or 0.0),
        error=row.get("error"),
        created_at=row["created_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        config=row.get("config"),
        summary=row.get("summary"),
        result=None,
    )


@router.get("/backtests")
def list_backtests(limit: int = Query(50, ge=1, le=200)) -> Dict[str, Any]:
    items = db.list_backtest_runs(limit=limit)
    return {"count": len(items), "items": items}


@router.get("/backtest/{run_id}", response_model=BacktestStatusResponse)
def get_backtest_status(run_id: str) -> BacktestStatusResponse:
    row = db.get_backtest_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Backtest run not found")
    result = (
        _read_artifact(row.get("artifact_path"))
        if row["status"] == "completed"
        else None
    )
    return BacktestStatusResponse(
        id=row["id"],
        model_name=row["model_name"],
        status=row["status"],
        progress=float(row.get("progress") or 0.0),
        error=row.get("error"),
        created_at=row["created_at"],
        started_at=row.get("started_at"),
        finished_at=row.get("finished_at"),
        config=row.get("config"),
        summary=row.get("summary"),
        result=result,
    )


@router.get("/backtest/{run_id}/trades")
def get_backtest_trades(
    run_id: str,
    symbol: Optional[str] = None,
    limit: int = Query(500, ge=1, le=5000),
    offset: int = Query(0, ge=0),
) -> Dict[str, Any]:
    row = db.get_backtest_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Backtest run not found")
    art = _read_artifact(row.get("artifact_path"))
    if art is None:
        return {"total": 0, "items": []}
    trades: List[Dict[str, Any]] = art.get("trades") or []
    if symbol:
        sym = symbol.strip().upper()
        trades = [t for t in trades if str(t.get("ticker", "")).upper() == sym]
    total = len(trades)
    return {"total": total, "items": trades[offset : offset + limit]}


@router.delete("/backtest/{run_id}", status_code=204)
def delete_backtest(run_id: str) -> None:
    row = db.get_backtest_run(run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Backtest run not found")
    if row["status"] in {"queued", "running"}:
        raise HTTPException(
            status_code=409, detail="Cannot delete an active backtest run"
        )
    art_path = row.get("artifact_path")
    db.delete_backtest_run(run_id)
    if art_path:
        try:
            Path(art_path).unlink(missing_ok=True)
        except Exception:
            pass
