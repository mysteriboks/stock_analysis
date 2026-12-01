"""Natural-Language-to-Filter search endpoints for the Screener."""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from ...quant.formula import materialize_custom_formulas
from ...quant.llm_isolated import RateLimitExceededError
from ...quant.nl_search import NLSearchValidationError, execute_nl_search
from ...quant.snapshot import load_latest_snapshot_df
from .. import db

router = APIRouter(prefix="/api", tags=["nl-search"])


class NLSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=400)


@router.post("/screener/nl-search")
def nl_search_screener(req: NLSearchRequest) -> Dict[str, Any]:
    try:
        df, _ = load_latest_snapshot_df()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    formulas = db.list_custom_formulas()
    if formulas:
        df = materialize_custom_formulas(df, formulas)

    try:
        return execute_nl_search(
            req.query.strip(),
            df,
            log_fn=db.log_nl_search,
        )
    except RateLimitExceededError as exc:
        db.log_nl_search(
            query=req.query.strip(),
            path="llm",
            status="rate_limited",
            error=str(exc),
        )
        raise HTTPException(status_code=429, detail=str(exc))
    except NLSearchValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.get("/screener/nl-search/logs")
def get_nl_search_logs(
    limit: int = Query(50, ge=1, le=200),
    status: Optional[str] = None,
) -> Dict[str, Any]:
    items = db.list_nl_search_logs(limit=limit, status=status)
    return {"count": len(items), "items": items}
