"""Single-stock comprehensive multi-tab dossier endpoint."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Query

from ...quant.dossier import _live_cached, build_stock_dossier
from ...symbols import safe_symbol
from ...tools.options_analytics import build_options_analytics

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


@router.get("/stock/{symbol}/options")
def get_stock_options(
    symbol: str,
    refresh: bool = Query(False),
) -> Dict[str, Any]:
    """Return realized vs. implied volatility, strike OI skew, and payoff models."""
    sym = safe_symbol(symbol)
    if not sym:
        raise HTTPException(status_code=400, detail=f"invalid symbol: {symbol!r}")
    if refresh:
        return build_options_analytics(sym)
    res = _live_cached("options_v1", sym, lambda: build_options_analytics(sym))
    if res is None:
        return build_options_analytics(sym)
    return res
