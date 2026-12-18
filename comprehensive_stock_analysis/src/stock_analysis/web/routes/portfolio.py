"""Portfolio analysis, holdings ledger (transactions -> FIFO positions), and
live-priced position enrichment."""

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException

from ...tools.portfolio_tools import PortfolioAnalysisTool
from .. import db
from ..schemas import (
    CSVImportRequest,
    CSVImportResponse,
    PortfolioRequest,
    PositionItem,
    TransactionCreateRequest,
    TransactionItem,
)

router = APIRouter(prefix="/api", tags=["portfolio"])

_tool = PortfolioAnalysisTool()


@router.post("/portfolio/analyze")
def analyze_portfolio(req: PortfolioRequest) -> Dict[str, Any]:
    weights = req.weights if req.weights is not None else _holdings_weights(req.symbols)
    result = _tool._run(req.symbols, req.period, req.risk_free_rate, weights)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return result


def _holdings_weights(symbols: List[str]) -> Any:
    """When every requested symbol has an open position, weight the analysis
    by actual holdings (cost basis) instead of leaving it to the optimizer —
    "how is MY portfolio doing" rather than "how should it be allocated".
    Returns None (defer to the optimizer) unless every symbol is held."""
    from ...tools.portfolio_ledger import compute_positions

    positions = compute_positions(db.list_transactions())
    held = {
        s: positions[s]
        for s in symbols
        if s in positions and positions[s]["qty"] > 1e-9
    }
    if len(held) != len(symbols):
        return None
    total_cost = sum(p["cost_basis_total"] for p in held.values())
    if total_cost <= 0:
        return None
    return {s: round(p["cost_basis_total"] / total_cost, 4) for s, p in held.items()}


# ── Transactions ─────────────────────────────────────────────────────────────
@router.get("/portfolio/accounts")
def list_portfolio_accounts() -> Dict[str, Any]:
    """Return distinct portfolio accounts with transaction counts."""
    return {"accounts": db.list_portfolio_accounts()}


@router.get("/portfolio/transactions", response_model=List[TransactionItem])
def list_transactions(account: Optional[str] = None) -> List[dict]:
    return db.list_transactions(account=account)


@router.post("/portfolio/transactions", response_model=TransactionItem, status_code=201)
def create_transaction(req: TransactionCreateRequest) -> dict:
    tx_id = db.add_transaction(req.model_dump())
    return next(t for t in db.list_transactions(req.symbol) if t["id"] == tx_id)


@router.delete("/portfolio/transactions/{tx_id}", status_code=204)
def delete_transaction(tx_id: int) -> None:
    if not db.delete_transaction(tx_id):
        raise HTTPException(status_code=404, detail="unknown transaction id")


@router.post("/portfolio/transactions/import", response_model=CSVImportResponse)
def import_transactions_csv(req: CSVImportRequest) -> dict:
    from ...tools.portfolio_ledger import parse_transactions_csv

    try:
        rows = parse_transactions_csv(req.csv)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not rows:
        raise HTTPException(status_code=422, detail="no transaction rows found in CSV")
    count = db.add_transactions(rows)
    return {"imported": count}


# ── Positions (derived from transactions, enriched with a live quote) ────────
@router.get("/portfolio/positions", response_model=List[PositionItem])
def list_positions(account: Optional[str] = None) -> List[dict]:
    from ...tools.portfolio_ledger import compute_positions

    txs = db.list_transactions(account=account)
    positions = compute_positions(txs, account=account)
    return [p for p in positions.values() if p["qty"] > 1e-9]


# ── Dashboard (live-priced positions + historical value + benchmark) ─────────
@router.get("/portfolio/dashboard")
def portfolio_dashboard(
    benchmark: str = "SPY",
    account: Optional[str] = None,
) -> Dict[str, Any]:
    """Everything the portfolio view needs in one call: live-priced positions
    (market value, unrealized P&L, weight), realized P&L, a reconstructed
    historical value series, and a benchmark comparison (alpha/beta/Sharpe).
    History/benchmark are best-effort — positions still return if the price
    history fetch fails."""
    from ...tools.portfolio_ledger import (
        build_value_series,
        compute_benchmark_comparison,
        compute_positions,
    )
    from ...tools.providers import ROUTER

    txs = db.list_transactions(account=account)
    positions = compute_positions(txs, account=account)
    open_positions = {s: p for s, p in positions.items() if p["qty"] > 1e-9}
    empty: Dict[str, Any] = {
        "positions": [],
        "total_market_value": 0.0,
        "total_cost_basis": 0.0,
        "total_unrealized_pnl": 0.0,
        "total_realized_pnl": 0.0,
        "value_series": [],
        "benchmark_symbol": benchmark,
        "benchmark_comparison": None,
    }
    if not open_positions:
        return empty

    symbols = list(open_positions.keys())
    quotes: Dict[str, Any] = ROUTER.get_batch_quotes(symbols)
    for s in symbols:
        if s not in quotes:
            q = ROUTER.get_quote(s)
            if q:
                quotes[s] = q

    enriched = []
    total_value = 0.0
    total_cost = 0.0
    total_realized = 0.0
    for s, p in open_positions.items():
        q = quotes.get(s) or {}
        price = q.get("price")
        market_value = (price * p["qty"]) if price is not None else None
        unrealized = (
            (market_value - p["cost_basis_total"]) if market_value is not None else None
        )
        total_value += market_value or 0.0
        total_cost += p["cost_basis_total"]
        total_realized += p["realized_pnl"]
        enriched.append(
            {
                "symbol": s,
                "qty": p["qty"],
                "avg_cost": p["avg_cost"],
                "cost_basis_total": p["cost_basis_total"],
                "realized_pnl": p["realized_pnl"],
                "current_price": price,
                "market_value": (
                    round(market_value, 2) if market_value is not None else None
                ),
                "unrealized_pnl": (
                    round(unrealized, 2) if unrealized is not None else None
                ),
                "day_change_pct": q.get("change_pct"),
            }
        )
    for e in enriched:
        e["weight"] = (
            round(e["market_value"] / total_value, 4)
            if total_value and e["market_value"] is not None
            else None
        )
    enriched.sort(key=lambda e: -(e["market_value"] or 0))

    value_series_data: List[Dict[str, Any]] = []
    benchmark_comparison = None
    try:
        import pandas as pd
        import yfinance as yf

        earliest = min(t["date"] for t in txs if t["symbol"] in open_positions)
        hist_symbols = symbols + [benchmark]
        raw = yf.download(
            hist_symbols, start=earliest, progress=False, auto_adjust=True
        )["Close"]
        if isinstance(raw, pd.Series):
            raw = raw.to_frame(hist_symbols[0])
        value_series = build_value_series(
            txs, raw[[c for c in symbols if c in raw.columns]]
        )
        value_series_data = [
            {"date": d.strftime("%Y-%m-%d"), "value": round(float(v), 2)}
            for d, v in value_series.items()
        ]
        if benchmark in raw.columns and not value_series.empty:
            benchmark_comparison = (
                compute_benchmark_comparison(value_series, raw[benchmark].dropna())
                or None
            )
    except Exception:
        pass  # history/benchmark are best-effort; positions above still return

    return {
        "positions": enriched,
        "total_market_value": round(total_value, 2),
        "total_cost_basis": round(total_cost, 2),
        "total_unrealized_pnl": (
            round(total_value - total_cost, 2) if total_value else None
        ),
        "total_realized_pnl": round(total_realized, 2),
        "value_series": value_series_data,
        "benchmark_symbol": benchmark,
        "benchmark_comparison": benchmark_comparison,
    }


@router.post("/portfolio/xray")
def portfolio_factor_xray(req: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Score current open positions against a factor model (Portfolio X-Ray v1)."""
    from ...quant.metrics import load_metric_registry
    from ...quant.scoring.engine import score_universe
    from ...quant.scoring.schemas import ScoringModelSpec
    from ...quant.snapshot import load_latest_snapshot_df
    from ...tools.portfolio_ledger import compute_positions
    from .screener import resolve_model_spec

    body = req or {}
    inline_model = ScoringModelSpec(**body["model"]) if body.get("model") else None
    spec = resolve_model_spec(
        preset_id=body.get("preset_id") or "weighted_ranking",
        model_id=body.get("model_id"),
        model=inline_model,
    )

    account = body.get("account") or None
    txs = db.list_transactions(account=account)
    positions = compute_positions(txs, account=account)
    open_pos = {s: p for s, p in positions.items() if p["qty"] > 1e-9}
    if not open_pos:
        return {
            "model_name": spec.name,
            "snapshot_date": None,
            "portfolio_score": None,
            "positions": [],
            "category_exposure": {},
        }

    try:
        snap_df, meta = load_latest_snapshot_df()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    res = score_universe(snap_df, spec)
    df = res.scored_df
    by_ticker = {
        str(r["ticker"]).upper(): (idx, r)
        for idx, r in enumerate(df.to_dict(orient="records"))
    }

    raw_weights: Dict[str, float] = {}
    for sym, pos in open_pos.items():
        if sym in by_ticker:
            _idx, srow = by_ticker[sym]
            px = srow.get("close_price")
            val = float(px) * pos["qty"] if px and px > 0 else pos["cost_basis_total"]
        else:
            val = pos["cost_basis_total"]
        raw_weights[sym] = max(float(val), 0.0)

    total_w = sum(w for s, w in raw_weights.items() if s in by_ticker)
    meta_map = {m.id: m for m in load_metric_registry()}

    xray_positions: List[Dict[str, Any]] = []
    portfolio_score = 0.0
    cat_scores: Dict[str, List[tuple[float, float]]] = {}

    for sym, pos in sorted(open_pos.items()):
        entry = by_ticker.get(sym)
        if entry is None:
            xray_positions.append(
                {
                    "symbol": sym,
                    "qty": pos["qty"],
                    "weight": 0.0,
                    "composite_score": None,
                    "rank": None,
                    "piotroski_f": None,
                    "altman_z": None,
                    "beneish_m": None,
                    "in_universe": False,
                }
            )
            continue

        idx, srow = entry
        w = (raw_weights[sym] / total_w) if total_w > 0 else 0.0
        comp = float(srow["composite_score"])
        portfolio_score += w * comp

        for mid in res.factor_ids:
            cat = meta_map[mid].category if mid in meta_map else "financial_health"
            sub_val = res.subscores[mid].iloc[idx]
            if sub_val == sub_val:
                cat_scores.setdefault(cat, []).append((w, float(sub_val)))

        pf = srow.get("piotroski_f")
        az = srow.get("altman_z")
        bm = srow.get("beneish_m")
        xray_positions.append(
            {
                "symbol": sym,
                "qty": pos["qty"],
                "weight": round(w, 4),
                "composite_score": round(comp, 2),
                "rank": int(srow["rank"]),
                "piotroski_f": int(pf) if pf == pf and pf is not None else None,
                "altman_z": (
                    round(float(az), 2) if az == az and az is not None else None
                ),
                "beneish_m": (
                    round(float(bm), 2) if bm == bm and bm is not None else None
                ),
                "in_universe": True,
            }
        )

    category_exposure: Dict[str, Dict[str, float]] = {}
    for cat, pairs in cat_scores.items():
        w_sum = sum(w for w, _ in pairs)
        avg = sum(w * v for w, v in pairs) / w_sum if w_sum > 0 else 50.0
        category_exposure[cat] = {
            "portfolio_score": round(avg, 2),
            "universe_median": 50.0,
            "tilt": round(avg - 50.0, 2),
        }

    port_score_rounded = round(portfolio_score, 2) if total_w > 0 else None
    model_key = str(
        body.get("model_id") or body.get("preset_id") or spec.id or spec.name
    )
    cat_score_map = {k: v["portfolio_score"] for k, v in category_exposure.items()}

    prior_snaps = db.list_xray_snapshots(model_id=model_key, limit=1)
    drift: Optional[Dict[str, Any]] = None
    if prior_snaps:
        prev = prior_snaps[0]
        prev_score = prev.get("portfolio_score")
        prev_cats = prev.get("category_scores") or {}
        cat_deltas = {
            cat: round(val - float(prev_cats[cat]), 2)
            for cat, val in cat_score_map.items()
            if cat in prev_cats
        }
        drift = {
            "prior_snapshot_at": prev.get("created_at"),
            "prior_portfolio_score": prev_score,
            "portfolio_score_delta": (
                round(port_score_rounded - float(prev_score), 2)
                if port_score_rounded is not None and prev_score is not None
                else None
            ),
            "category_deltas": cat_deltas,
        }

    if body.get("save_snapshot", True) and total_w > 0:
        db.save_xray_snapshot(
            model_id=model_key,
            model_name=spec.name,
            portfolio_score=port_score_rounded,
            category_scores=cat_score_map,
            holdings_count=len(open_pos),
        )

    return {
        "model_id": model_key,
        "model_name": spec.name,
        "snapshot_date": meta.get("date"),
        "scored_count": len(df),
        "portfolio_score": port_score_rounded,
        "positions": xray_positions,
        "category_exposure": category_exposure,
        "drift": drift,
    }


@router.get("/portfolio/xray/history")
def portfolio_xray_history(
    model_id: Optional[str] = None,
    limit: int = 20,
) -> Dict[str, Any]:
    items = db.list_xray_snapshots(model_id=model_id, limit=min(max(limit, 1), 100))
    return {"count": len(items), "items": items}


@router.get("/portfolio/tlh")
def portfolio_tlh_candidates(
    min_loss_usd: Optional[float] = None,
    min_loss_pct: Optional[float] = None,
    account: Optional[str] = None,
) -> Dict[str, Any]:
    """Scan open taxable FIFO lots for TLH candidates & cross-account wash-sales."""
    from ...config.settings import settings
    from ...tools.portfolio_ledger import compute_positions, find_tlh_candidates
    from ...tools.providers import ROUTER

    usd_floor = (
        float(min_loss_usd)
        if min_loss_usd is not None
        else float(settings.tlh_min_loss_usd)
    )
    pct_floor = (
        float(min_loss_pct)
        if min_loss_pct is not None
        else float(settings.tlh_min_loss_pct)
    )
    # Fetch all transactions so cross-account IRA/Roth ±30d buys are caught
    all_txs = db.list_transactions()
    positions = compute_positions(all_txs, account=account)
    open_syms = [s for s, p in positions.items() if p["qty"] > 1e-9]
    prices: Dict[str, float] = {}
    if open_syms:
        quotes = ROUTER.get_batch_quotes(open_syms)
        for s in open_syms:
            q = quotes.get(s) or ROUTER.get_quote(s) or {}
            px = q.get("price")
            if px is not None:
                prices[s] = float(px)
    return find_tlh_candidates(
        all_txs,
        prices,
        min_loss_usd=usd_floor,
        min_loss_pct=pct_floor,
        account=account,
    )


def _cached_chart_etf_holdings(
    symbol: str,
) -> tuple[Optional[List[Dict[str, Any]]], str]:
    """Return cached ETF holdings from ``<SYM>_chart_data.json`` if available."""
    import json

    from .._paths import chart_path

    path = chart_path(symbol)
    if path is None or not path.exists():
        return None, ""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None, ""
    prof = payload.get("etf_profile") or {}
    holdings = prof.get("holdings") or prof.get("top_holdings")
    if isinstance(holdings, list) and holdings:
        return holdings, str(prof.get("holdings_source") or "chart_cache")
    return None, ""


@router.post("/portfolio/lookthrough")
def portfolio_lookthrough(req: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Compute true single-stock look-through weights across stocks and ETFs."""
    from ...config.settings import settings
    from ...tools.etf_holdings import fetch_sec_etf_holdings
    from ...tools.etf_lookthrough import compute_lookthrough_exposure
    from ...tools.portfolio_ledger import compute_positions
    from ...tools.providers import ROUTER

    body = req or {}
    account = body.get("account") or None
    refresh_etfs = bool(body.get("refresh_etfs", False))

    txs = db.list_transactions(account=account)
    positions = compute_positions(txs, account=account)
    open_pos = {s: p for s, p in positions.items() if p["qty"] > 1e-9}
    if not open_pos:
        out = compute_lookthrough_exposure(
            [],
            {},
            concentration_threshold_pct=settings.lookthrough_concentration_warn_pct,
        )
        out["account"] = account or "All Accounts"
        return out

    symbols = list(open_pos.keys())
    quotes = ROUTER.get_batch_quotes(symbols)
    priced_positions: List[Dict[str, Any]] = []
    etf_holdings_map: Dict[str, List[Dict[str, Any]]] = {}
    etf_sources: Dict[str, str] = {}

    for sym, pos in open_pos.items():
        q = quotes.get(sym) or ROUTER.get_quote(sym) or {}
        px = q.get("price")
        mv = (
            float(px) * float(pos["qty"])
            if px is not None and float(px) > 0
            else float(pos["cost_basis_total"])
        )
        priced_positions.append({"symbol": sym, "market_value": mv})

        cached_rows, cached_src = _cached_chart_etf_holdings(sym)
        if cached_rows and not refresh_etfs:
            etf_holdings_map[sym] = cached_rows
            etf_sources[sym] = cached_src
            continue

        prov_etf = ROUTER.get_etf_holdings(sym) or {}
        prov_rows = prov_etf.get("holdings") or prov_etf.get("top_holdings") or []
        is_etf = bool(prov_rows or prov_etf.get("sector_weightings_pct"))
        if is_etf or refresh_etfs:
            sec_res = fetch_sec_etf_holdings(sym) or {}
            sec_rows = sec_res.get("holdings") or []
            if sec_rows:
                etf_holdings_map[sym] = sec_rows
                etf_sources[sym] = str(sec_res.get("source") or "sec_nport")
                continue
        if isinstance(prov_rows, list) and prov_rows:
            etf_holdings_map[sym] = prov_rows
            etf_sources[sym] = str(prov_etf.get("source") or "provider")
        elif cached_rows:
            etf_holdings_map[sym] = cached_rows
            etf_sources[sym] = cached_src

    out = compute_lookthrough_exposure(
        priced_positions,
        etf_holdings_map,
        concentration_threshold_pct=settings.lookthrough_concentration_warn_pct,
        etf_sources=etf_sources,
    )
    out["account"] = account or "All Accounts"
    return out
