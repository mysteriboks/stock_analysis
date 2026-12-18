"""Macro & factor-regime dashboard endpoint."""

from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Query

from ...tools.macro_regime import build_macro_dashboard

router = APIRouter(prefix="/api", tags=["macro"])


@router.get("/macro/dashboard")
def get_macro_dashboard(refresh: bool = Query(False)) -> Dict[str, Any]:
    """Return rates, risk regime, 11-sector rotation, and factor leadership."""
    return build_macro_dashboard(use_cache=not refresh)
