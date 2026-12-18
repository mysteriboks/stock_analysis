"""Single-stock comprehensive multi-tab dossier endpoint."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ...quant.dossier import _live_cached, build_stock_dossier
from ...quant.dossier_qa import ask_dossier
from ...quant.llm_isolated import RateLimitExceededError
from ...symbols import safe_symbol
from ...tools.options_analytics import build_options_analytics
from .. import db

router = APIRouter(prefix="/api", tags=["dossier"])


class DossierAskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=800)
    history: Optional[List[Dict[str, str]]] = None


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


@router.post("/stock/{symbol}/ask")
def ask_stock_dossier(symbol: str, body: DossierAskRequest) -> Dict[str, Any]:
    """Answer a user question grounded strictly in the local dossier."""
    try:
        return ask_dossier(symbol, body.question, history=body.history)
    except RateLimitExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/stock/{symbol}/qa-history")
def get_stock_qa_history(
    symbol: str,
    limit: int = Query(20, ge=1, le=100),
) -> Dict[str, Any]:
    sym = safe_symbol(symbol)
    if not sym:
        raise HTTPException(status_code=400, detail=f"invalid symbol: {symbol!r}")
    return {"symbol": sym, "items": db.list_dossier_qa(sym, limit=limit)}
