"""Serve a symbol's self-contained HTML report and chart-data JSON."""

import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response

from ...config.settings import settings
from ...quant.snapshot import get_symbol_snapshot
from .. import _paths
from ..price_series import DEFAULT_PERIOD, fetch_price_series
from ..schemas import RecHistoryResponse, RecommendationDiff

router = APIRouter(prefix="/api/reports", tags=["results"])


@router.get("/{symbol}/html")
def report_html(symbol: str) -> FileResponse:
    path = _paths.html_path(symbol)
    if path is None:
        raise HTTPException(status_code=404, detail="invalid symbol")
    if not path.exists():
        raise HTTPException(status_code=404, detail="report not found")
    return FileResponse(path, media_type="text/html")


@router.get("/{symbol}/pdf")
def report_pdf(symbol: str) -> FileResponse:
    """The typeset research note.

    Rendered on demand rather than served from disk alone: the PDF is built
    from the same artifacts the HTML view reads, so it should reflect whatever
    the last run produced even if that run predates PDF output. Falls back to
    an already-rendered file if typesetting fails.
    """
    path = _paths.pdf_path(symbol)
    if path is None:
        raise HTTPException(status_code=404, detail="invalid symbol")
    try:
        from ...tools.pdf_report import render_pdf_report

        rendered = render_pdf_report(symbol)
    except Exception:  # pragma: no cover - falls through to any existing file
        rendered = None
    if not rendered and not path.exists():
        raise HTTPException(status_code=404, detail="report not found")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=f"{_paths.safe_symbol(symbol)}_research_note.pdf",
    )


@router.get("/{symbol}/excel")
def report_excel(symbol: str) -> Response:
    """Export live-formula DCF, 3Y scenarios, peers, and ETF holdings (.xlsx)."""
    sym = _paths.safe_symbol(symbol)
    if not sym:
        raise HTTPException(status_code=404, detail="invalid symbol")
    cpath = _paths.chart_path(sym)
    hpath = _paths.html_path(sym)
    if (cpath is None or not cpath.exists()) and (hpath is None or not hpath.exists()):
        raise HTTPException(status_code=404, detail="report or chart data not found")
    from ...tools.excel_model import build_excel_workbook_bytes

    raw = build_excel_workbook_bytes(sym)
    return Response(
        content=raw,
        media_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
        headers={"Content-Disposition": f'attachment; filename="{sym}_model.xlsx"'},
    )


@router.get("/{symbol}/chart")
def report_chart(symbol: str):
    path = _paths.chart_path(symbol)
    if path is None:
        raise HTTPException(status_code=404, detail="invalid symbol")
    if not path.exists():
        raise HTTPException(status_code=404, detail="chart data not found")
    if settings.quant_enabled:
        quant_snap = get_symbol_snapshot(symbol)
        if quant_snap is not None:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    payload["quant_forensics"] = quant_snap.get("forensics")
                    payload["quant_freshness"] = quant_snap.get("freshness")
                    return JSONResponse(payload)
            except Exception:
                pass
    return FileResponse(path, media_type="application/json")


@router.get("/{symbol}/prices")
def report_prices(
    symbol: str, period: str = DEFAULT_PERIOD, compare: Optional[str] = None
) -> Dict[str, Any]:
    """Live price series for the report Overview chart: the report's own
    symbol plus any user-added comparison symbols, for a selectable period."""
    sym = _paths.safe_symbol(symbol)
    if sym is None:
        raise HTTPException(status_code=400, detail="invalid symbol")
    compare_symbols = [s for s in (compare or "").split(",") if s.strip()]
    return fetch_price_series([sym, *compare_symbols], period)


@router.post("/{symbol}/summary")
def backfill_summary(symbol: str, force: bool = False) -> Dict[str, Any]:
    """Derive the Overview summary from this symbol's existing recommendation.

    One LLM call over artifacts already on disk — the point is that a report
    predating the `summary` field should not need a full re-analysis (~11
    calls) to gain two sentences.
    """
    sym = _paths.safe_symbol(symbol)
    if sym is None:
        raise HTTPException(status_code=400, detail="invalid symbol")
    from ..rec_summary import ensure_summary

    summary = ensure_summary(sym, force=force)
    if summary is None:
        raise HTTPException(
            status_code=404,
            detail="no recommendation to summarise for this symbol",
        )
    return {"symbol": sym, "summary": summary}


@router.get("/{symbol}/diff", response_model=RecommendationDiff)
def recommendation_diff(symbol: str) -> Dict[str, Any]:
    sym = _paths.safe_symbol(symbol)
    if sym is None:
        raise HTTPException(status_code=400, detail="invalid symbol")

    cur_path = _paths.recommendation_path(symbol)
    if cur_path is None or not cur_path.exists():
        raise HTTPException(status_code=404, detail="recommendation not found")

    prev_path = _paths.prev_recommendation_path(symbol)
    if prev_path is None or not prev_path.exists():
        return {"has_diff": False, "symbol": sym, "message": "Only one run available"}

    try:
        cur = json.loads(cur_path.read_text(encoding="utf-8"))
        prev = json.loads(prev_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"failed to parse recommendation files: {exc}"
        )

    def _to_float(v: Any):
        try:
            f = float(v)
            return None if f != f else f
        except (TypeError, ValueError):
            return None

    cur_price = _to_float(cur.get("target_price"))
    prev_price = _to_float(prev.get("target_price"))
    cur_conf = _to_float(cur.get("confidence"))
    prev_conf = _to_float(prev.get("confidence"))

    cur_risks = list(cur.get("risks") or [])
    prev_risks = list(prev.get("risks") or [])
    cur_opps = list(cur.get("opportunities") or [])
    prev_opps = list(prev.get("opportunities") or [])

    return {
        "has_diff": True,
        "symbol": sym,
        "current": {
            "recommendation": cur.get("recommendation"),
            "target_price": cur_price,
            "confidence": cur_conf,
            "risk_level": cur.get("risk_level"),
        },
        "previous": {
            "recommendation": prev.get("recommendation"),
            "target_price": prev_price,
            "confidence": prev_conf,
            "risk_level": prev.get("risk_level"),
        },
        "recommendation_changed": cur.get("recommendation")
        != prev.get("recommendation"),
        "target_price_delta": (
            (cur_price - prev_price)
            if cur_price is not None and prev_price is not None
            else None
        ),
        "confidence_delta": (
            (cur_conf - prev_conf)
            if cur_conf is not None and prev_conf is not None
            else None
        ),
        "new_risks": [r for r in cur_risks if r not in prev_risks],
        "removed_risks": [r for r in prev_risks if r not in cur_risks],
        "new_opportunities": [o for o in cur_opps if o not in prev_opps],
        "removed_opportunities": [o for o in prev_opps if o not in cur_opps],
    }


@router.get("/{symbol}/rec-history", response_model=RecHistoryResponse)
def rec_history(symbol: str) -> Dict[str, Any]:
    """Every past recommendation snapshot for *symbol*, oldest first — the raw
    series a scorecard ("was the advisor right?") is built from."""
    sym = _paths.safe_symbol(symbol)
    if sym is None:
        raise HTTPException(status_code=400, detail="invalid symbol")

    from .. import db

    return {"symbol": sym, "items": db.list_rec_history(sym)}
