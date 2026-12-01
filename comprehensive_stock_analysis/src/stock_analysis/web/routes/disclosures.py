"""Disclosures API: Form 4 insiders, 13F super investors, Congress, and convergence."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query

from ...quant.disclosures.congress import congress_provider_configured
from ...quant.disclosures.form13f import load_super_investors
from ...quant.sec_client import normalize_cik
from ...symbols import safe_symbol
from .. import db
from ..price_series import fetch_price_series

router = APIRouter(prefix="/api/disclosures", tags=["disclosures"])

_PERIOD_DAYS = {
    "1mo": 30,
    "3mo": 90,
    "6mo": 180,
    "1y": 365,
    "5y": 1825,
}


@router.get("/insiders")
def get_insider_trades(
    symbol: Optional[str] = None,
    role: Optional[str] = None,
    tx_code: Optional[str] = None,
    open_market_only: bool = True,
    min_usd: Optional[float] = None,
    days: int = Query(90, ge=1, le=3650),
    limit: int = Query(200, ge=1, le=2000),
) -> Dict[str, Any]:
    sym = None
    if symbol:
        sym = safe_symbol(symbol)
        if not sym:
            raise HTTPException(status_code=400, detail="invalid symbol")
    since_iso = (date.today() - timedelta(days=days)).isoformat()
    items = db.list_insider_trades(
        symbol=sym,
        role_bucket=role,
        tx_code=tx_code,
        open_market_only=open_market_only,
        min_usd=min_usd,
        since_date=since_iso,
        limit=limit,
    )
    return {"count": len(items), "items": items}


@router.get("/super-investors")
def get_super_investors() -> Dict[str, Any]:
    roster = load_super_investors()
    by_cik = {m["cik"]: m for m in roster}
    all_holdings = db.list_super_investor_holdings(limit=10000)

    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for h in all_holdings:
        grouped.setdefault(str(h["manager_cik"]), []).append(h)

    managers_out: List[Dict[str, Any]] = []
    consensus_map: Dict[str, Dict[str, Any]] = {}

    for cik, info in by_cik.items():
        rows = grouped.get(cik, [])
        latest_date = max((r["report_date"] for r in rows), default=None)
        latest_rows = (
            [r for r in rows if r["report_date"] == latest_date] if latest_date else []
        )
        open_rows = [r for r in latest_rows if r["action"] != "exit"]
        managers_out.append(
            {
                "cik": cik,
                "name": info["name"],
                "style": info["style"],
                "latest_report_date": latest_date,
                "positions_count": len(open_rows),
                "total_value_usd": round(
                    sum(float(r["value_usd"]) for r in open_rows), 2
                ),
                "new_count": sum(1 for r in latest_rows if r["action"] == "new"),
                "add_count": sum(1 for r in latest_rows if r["action"] == "add"),
                "trim_count": sum(1 for r in latest_rows if r["action"] == "trim"),
                "exit_count": sum(1 for r in latest_rows if r["action"] == "exit"),
            }
        )
        for r in latest_rows:
            sym = r.get("symbol")
            if not sym or r["action"] not in {"new", "add"}:
                continue
            bucket = consensus_map.setdefault(
                sym,
                {
                    "symbol": sym,
                    "issuer_name": r.get("issuer_name") or sym,
                    "managers": [],
                    "actions": {},
                    "total_value_usd": 0.0,
                },
            )
            if info["name"] not in bucket["managers"]:
                bucket["managers"].append(info["name"])
            bucket["actions"][info["name"]] = r["action"]
            bucket["total_value_usd"] = round(
                bucket["total_value_usd"] + float(r["value_usd"]), 2
            )

    consensus_buys = sorted(
        (
            {
                "symbol": v["symbol"],
                "issuer_name": v["issuer_name"],
                "manager_count": len(v["managers"]),
                "managers": v["managers"],
                "actions": v["actions"],
                "total_value_usd": v["total_value_usd"],
            }
            for v in consensus_map.values()
        ),
        key=lambda x: (-x["manager_count"], -x["total_value_usd"], x["symbol"]),
    )
    return {
        "managers": managers_out,
        "consensus_buys": consensus_buys[:50],
    }


@router.get("/super-investors/{cik}")
def get_super_investor_holdings(
    cik: str,
    report_date: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        cik10 = normalize_cik(cik)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    roster = {m["cik"]: m for m in load_super_investors()}
    rows = db.list_super_investor_holdings(manager_cik=cik10, limit=5000)
    if cik10 not in roster and not rows:
        raise HTTPException(status_code=404, detail="Super investor not found")

    target_date = report_date or max((r["report_date"] for r in rows), default=None)
    filtered = (
        [r for r in rows if r["report_date"] == target_date] if target_date else []
    )
    info = roster.get(cik10, {"cik": cik10, "name": cik10, "style": ""})
    return {
        "manager": info,
        "report_date": target_date,
        "count": len(filtered),
        "items": filtered,
    }


@router.get("/congress")
def get_congress_trades(
    symbol: Optional[str] = None,
    tx_type: Optional[str] = None,
    days: int = Query(180, ge=1, le=3650),
    limit: int = Query(200, ge=1, le=2000),
) -> Dict[str, Any]:
    sym = None
    if symbol:
        sym = safe_symbol(symbol)
        if not sym:
            raise HTTPException(status_code=400, detail="invalid symbol")
    since_iso = (date.today() - timedelta(days=days)).isoformat()
    items = db.list_congress_trades(
        symbol=sym, tx_type=tx_type, since_date=since_iso, limit=limit
    )
    configured = congress_provider_configured()
    return {
        "available": configured or bool(items),
        "provider_configured": configured,
        "count": len(items),
        "items": items,
    }


@router.get("/convergence")
def get_convergence(
    min_score: int = Query(2, ge=1, le=4),
    symbol: Optional[str] = None,
    limit: int = Query(100, ge=1, le=1000),
) -> Dict[str, Any]:
    sym = None
    if symbol:
        sym = safe_symbol(symbol)
        if not sym:
            raise HTTPException(status_code=400, detail="invalid symbol")
    items = db.list_convergence_signals(min_score=min_score, symbol=sym, limit=limit)
    as_of = items[0]["as_of_date"] if items else None
    return {"as_of_date": as_of, "count": len(items), "items": items}


@router.get("/{symbol}/timeline")
def get_symbol_timeline(
    symbol: str,
    period: str = "5y",
    include_prices: bool = False,
) -> Dict[str, Any]:
    sym = safe_symbol(symbol)
    if not sym:
        raise HTTPException(status_code=400, detail="invalid symbol")
    days = _PERIOD_DAYS.get(period, 1825)
    norm_period = period if period in _PERIOD_DAYS else "5y"
    since_iso = (date.today() - timedelta(days=days)).isoformat()

    insiders = db.list_insider_trades(
        symbol=sym, open_market_only=True, since_date=since_iso, limit=500
    )
    congress = db.list_congress_trades(symbol=sym, since_date=since_iso, limit=500)

    bars: List[Dict[str, Any]] = []
    if include_prices:
        px = fetch_price_series([sym], norm_period)
        series = px.get("series") or []
        if series:
            bars = series[0].get("bars") or []

    return {
        "symbol": sym,
        "period": norm_period,
        "insider_markers": [
            {
                "date": r["tx_date"],
                "tx_code": r["tx_code"],
                "insider_name": r["insider_name"],
                "role_bucket": r["role_bucket"],
                "shares": r["shares"],
                "price": r["price"],
                "usd_value": r["usd_value"],
                "edgar_url": r["edgar_url"],
            }
            for r in insiders
        ],
        "congress_markers": [
            {
                "date": r["tx_date"],
                "disclosure_date": r["disclosure_date"],
                "tx_type": r["tx_type"],
                "member": r["member"],
                "chamber": r["chamber"],
                "amount_range": r["amount_range"],
            }
            for r in congress
        ],
        "bars": bars,
    }
