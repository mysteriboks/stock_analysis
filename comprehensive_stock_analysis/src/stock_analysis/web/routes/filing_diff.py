"""10-K / 10-Q filing diff and red-flag classification endpoints."""

from __future__ import annotations

from typing import Any, Dict, Literal

from fastapi import APIRouter, HTTPException, Query

from ...quant.filing_diff import compute_filing_diff
from ...quant.llm_isolated import RateLimitExceededError
from ...symbols import safe_symbol

router = APIRouter(prefix="/api", tags=["filing-diff"])


@router.get("/filing-diff/{symbol}")
def get_filing_diff(
    symbol: str,
    form_type: Literal["10-K", "10-Q"] = Query("10-K"),
    summarize: bool = Query(False),
) -> Dict[str, Any]:
    sym = safe_symbol(symbol)
    if not sym:
        raise HTTPException(status_code=400, detail=f"Invalid symbol: {symbol!r}")
    try:
        return compute_filing_diff(sym, form_type=form_type, summarize=summarize)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RateLimitExceededError as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Failed to retrieve SEC filings for {sym}: {exc}",
        )
