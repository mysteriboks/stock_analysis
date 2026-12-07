"""Single-stock Stock Meadow-style comprehensive dossier endpoint."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query

from ...quant.dossier import build_stock_dossier

router = APIRouter(prefix="/api", tags=["dossier"])


@router.get("/stock/{symbol}/dossier")
def get_stock_dossier(
    symbol: str,
    include_live: bool = Query(True),
) -> Dict[str, Any]:
    """Return quant, financial statement, disclosure, earnings, and news dossier."""
    try:
        return build_stock_dossier(symbol, include_live=include_live)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
