"""Comprehensive single-stock dossier aggregator (Quant + Disclosures + Financials).

Reads local Parquet/SQLite stores first so any equity in the universe renders an
instant institutional-style multi-tab dossier with zero LLM calls, enriched best-
effort with live earnings/news and any existing CrewAI analysis artifact.
"""

from __future__ import annotations

import bisect
import html
import json
import math
import re
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from ..config.settings import settings
from ..symbols import safe_symbol
from ..tools.report_model import normalize_etf_holdings
from ..web import _paths, db
from .backtest.pit_store import load_benchmarks
from .prices import load_prices
from .scoring.engine import audit_symbol, score_universe
from .scoring.presets import get_preset, load_presets
from .sec_facts import facts_as_of
from .snapshot import load_latest_snapshot_df
from .ttm import load_xbrl_tag_aliases
from .universe import load_security_master

# Cache 9-preset universe scores keyed by snapshot_date so opening multiple
# stock dossiers stays < 5 ms.
_NINE_MODEL_CACHE: Dict[str, Any] = {"key": None, "by_sym": {}}
_LIVE_CACHE: Dict[Tuple[str, str], Tuple[float, Any]] = {}
_LIVE_TTL_SEC = 900.0


def _clean_num(val: Any, digits: int = 4) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, digits)


def _live_cached(kind: str, sym: str, fn: Any) -> Any:
    now = time.monotonic()
    key = (kind, sym)
    hit = _LIVE_CACHE.get(key)
    if hit and now - hit[0] < _LIVE_TTL_SEC:
        return hit[1]
    try:
        val = fn()
    except Exception:
        val = None
    if val is not None:
        _LIVE_CACHE[key] = (now, val)
    return val


def _score_synthetic_row(
    snap_df: pd.DataFrame,
    symbol: str,
    company_name: str,
    exchange: str,
    clean_metrics: Dict[str, Any],
    snapshot_date: Optional[str],
) -> Tuple[List[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """Score a non-snapshot symbol cross-sectionally using its report metrics."""
    if snap_df.empty:
        return [], None
    overlap = [
        k
        for k, v in clean_metrics.items()
        if k in snap_df.columns and isinstance(v, (int, float))
    ]
    if len(overlap) < 2:
        return [], None

    row: Dict[str, Any] = {col: None for col in snap_df.columns}
    row.update(
        {
            "security_id": f"synthetic-{symbol}",
            "ticker": symbol,
            "name": company_name,
            "exchange": exchange,
            "sic": "",
            "indices": "",
            "forensics_json": "{}",
        }
    )
    for k in overlap:
        row[k] = clean_metrics[k]

    combined = pd.concat([snap_df, pd.DataFrame([row])], ignore_index=True)
    for k in overlap:
        if k in combined.columns:
            combined[k] = pd.to_numeric(combined[k], errors="coerce")

    models: List[Dict[str, Any]] = []
    for pid, spec in load_presets().items():
        try:
            res = score_universe(combined, spec)
        except Exception:
            continue
        df = res.scored_df
        if df.empty or "ticker" not in df.columns:
            continue
        hit = df[df["ticker"].astype(str).str.upper() == symbol]
        if hit.empty:
            continue
        r = hit.iloc[0]
        models.append(
            {
                "id": pid,
                "name": spec.name,
                "score": _clean_num(r["composite_score"], 1),
                "rank": int(r["rank"]),
                "scored_count": len(df),
            }
        )

    audit: Optional[Dict[str, Any]] = None
    try:
        audit = audit_symbol(
            combined,
            symbol,
            get_preset("weighted_ranking"),
            snapshot_date=snapshot_date,
        ).model_dump()
    except Exception:
        audit = None
    return models, audit


def _score_all_nine_models(
    snap_df: pd.DataFrame,
    snapshot_date: Optional[str],
    symbol: str,
    *,
    data_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    cache_key = f"{data_dir}:{snapshot_date}:{len(snap_df)}"
    if _NINE_MODEL_CACHE["key"] != cache_key:
        by_sym: Dict[str, List[Dict[str, Any]]] = {}
        for pid, spec in load_presets().items():
            res = score_universe(snap_df, spec)
            df = res.scored_df
            total = len(df)
            for row in df.to_dict(orient="records"):
                tkr = str(row["ticker"]).upper()
                by_sym.setdefault(tkr, []).append(
                    {
                        "id": pid,
                        "name": spec.name,
                        "score": _clean_num(row["composite_score"], 1),
                        "rank": int(row["rank"]),
                        "scored_count": total,
                    }
                )
        _NINE_MODEL_CACHE["key"] = cache_key
        _NINE_MODEL_CACHE["by_sym"] = by_sym
    return list(_NINE_MODEL_CACHE["by_sym"].get(symbol, []))


def _build_price_and_returns(
    sec_id: Optional[str],
    benchmarks_df: pd.DataFrame,
    data_dir: Optional[Path],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    if not sec_id:
        return {"bars": [], "range_52w": {}}, []

    cur_y = date.today().year
    years = [cur_y - i for i in range(6)]
    px_df = load_prices(data_dir=data_dir, years=years, security_ids=[sec_id])
    if px_df.empty:
        return {"bars": [], "range_52w": {}}, []

    work = px_df.sort_values("date").copy()
    work["date"] = pd.to_datetime(work["date"]).dt.date
    work["adj"] = work["adj_close"].where(work["adj_close"].notna(), work["close"])
    work["sma50"] = work["close"].rolling(50, min_periods=10).mean()
    work["sma200"] = work["close"].rolling(200, min_periods=40).mean()

    dates = work["date"].tolist()
    closes = work["close"].to_numpy(dtype="float64").tolist()
    adjs = work["adj"].to_numpy(dtype="float64").tolist()
    opens = work["open"].to_numpy(dtype="float64").tolist()
    highs = work["high"].to_numpy(dtype="float64").tolist()
    lows = work["low"].to_numpy(dtype="float64").tolist()
    vols = work["volume"].fillna(0).to_numpy(dtype="float64").tolist()
    s50 = work["sma50"].tolist()
    s200 = work["sma200"].tolist()

    bars = [
        {
            "date": d.isoformat(),
            "open": _clean_num(o, 2),
            "high": _clean_num(h, 2),
            "low": _clean_num(lo, 2),
            "close": _clean_num(c, 2),
            "adj_close": _clean_num(a, 4),
            "volume": int(v) if math.isfinite(v) else 0,
            "sma50": _clean_num(m50, 2),
            "sma200": _clean_num(m200, 2),
        }
        for d, o, h, lo, c, a, v, m50, m200 in zip(
            dates, opens, highs, lows, closes, adjs, vols, s50, s200
        )
    ]

    latest_date = dates[-1]
    latest_close = closes[-1]
    cutoff_52w = latest_date - timedelta(days=365)
    w_pairs = [(h, lo) for d, h, lo in zip(dates, highs, lows) if d >= cutoff_52w]
    hi_52 = max((p[0] for p in w_pairs if math.isfinite(p[0])), default=latest_close)
    lo_52 = min((p[1] for p in w_pairs if math.isfinite(p[1])), default=latest_close)
    range_52w = {
        "low": _clean_num(lo_52, 2),
        "high": _clean_num(hi_52, 2),
        "current": _clean_num(latest_close, 2),
        "pct_below_high": (
            _clean_num(((latest_close / hi_52) - 1.0) * 100.0, 1) if hi_52 > 0 else None
        ),
        "pct_above_low": (
            _clean_num(((latest_close / lo_52) - 1.0) * 100.0, 1) if lo_52 > 0 else None
        ),
    }

    # Index SPY benchmarks by date for Returns Compared
    bm_dates: List[date] = []
    bm_vals: List[float] = []
    if not benchmarks_df.empty:
        bm = benchmarks_df.sort_values("date").copy()
        bm["date"] = pd.to_datetime(bm["date"]).dt.date
        bm_dates = bm["date"].tolist()
        bm_vals = bm["spy_adj_close"].to_numpy(dtype="float64").tolist()

    returns_cmp = _compute_returns_compared(dates, adjs, bm_dates, bm_vals, latest_date)

    return {
        "bars": bars,
        "range_52w": range_52w,
        "as_of": latest_date.isoformat(),
    }, returns_cmp


def _compute_returns_compared(
    dates: List[date],
    adjs: List[float],
    bm_dates: List[date],
    bm_vals: List[float],
    latest_date: date,
) -> List[Dict[str, Any]]:
    def _ret_on(
        d_list: List[date], v_list: List[float], target: date, ann_years: float = 0.0
    ) -> Optional[float]:
        if len(d_list) < 2 or target < d_list[0]:
            return None
        i0 = bisect.bisect_left(d_list, target)
        if i0 >= len(d_list):
            return None
        p0 = v_list[i0]
        p1 = v_list[-1]
        if not (p0 > 0 and p1 > 0):
            return None
        tot = p1 / p0
        if ann_years > 1.0:
            return _clean_num(((tot ** (1.0 / ann_years)) - 1.0) * 100.0, 2)
        return _clean_num((tot - 1.0) * 100.0, 2)

    horizons = [
        ("1M", latest_date - timedelta(days=30), 0.0),
        ("3M", latest_date - timedelta(days=91), 0.0),
        ("6M", latest_date - timedelta(days=182), 0.0),
        ("YTD", date(latest_date.year - 1, 12, 31), 0.0),
        ("1Y", latest_date - timedelta(days=365), 1.0),
        ("3Y (ann.)", latest_date - timedelta(days=365 * 3), 3.0),
        ("5Y (ann.)", latest_date - timedelta(days=365 * 5), 5.0),
    ]
    returns_cmp: List[Dict[str, Any]] = []
    for label, start_dt, ann in horizons:
        s_ret = _ret_on(dates, adjs, start_dt, ann)
        b_ret = _ret_on(bm_dates, bm_vals, start_dt, ann)
        if s_ret is None and b_ret is None:
            continue
        spread = (
            _clean_num(s_ret - b_ret, 2)
            if s_ret is not None and b_ret is not None
            else None
        )
        returns_cmp.append(
            {
                "horizon": label,
                "stock_pct": s_ret,
                "spy_pct": b_ret,
                "spread_pts": spread,
            }
        )
    return returns_cmp


def _prices_and_returns_from_chart_data(
    chart_data: Dict[str, Any],
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    raw_hist = chart_data.get("price_history") or []
    pts: List[Tuple[date, Dict[str, Any]]] = []
    for row in raw_hist:
        if not isinstance(row, dict):
            continue
        dt_raw = str(row.get("date") or "")[:10]
        close_v = _clean_num(row.get("close"), 4)
        if not dt_raw or close_v is None or close_v <= 0:
            continue
        try:
            d_obj = date.fromisoformat(dt_raw)
        except ValueError:
            continue
        pts.append((d_obj, row))
    if not pts:
        return {"bars": [], "range_52w": {}}, []

    pts.sort(key=lambda x: x[0])
    dates = [p[0] for p in pts]
    closes = [float(p[1]["close"]) for p in pts]
    s_close = pd.Series(closes, dtype="float64")
    sma50 = s_close.rolling(10, min_periods=4).mean().tolist()
    sma200 = s_close.rolling(40, min_periods=12).mean().tolist()

    bars: List[Dict[str, Any]] = []
    for (d_obj, row), c, m50, m200 in zip(pts, closes, sma50, sma200):
        o = _clean_num(row.get("open"), 2) or _clean_num(c, 2)
        hi = _clean_num(row.get("high"), 2) or _clean_num(c, 2)
        lo = _clean_num(row.get("low"), 2) or _clean_num(c, 2)
        vol = _clean_num(row.get("volume"), 0)
        bars.append(
            {
                "date": d_obj.isoformat(),
                "open": o,
                "high": hi,
                "low": lo,
                "close": _clean_num(c, 2),
                "adj_close": _clean_num(c, 4),
                "volume": int(vol) if vol is not None else 0,
                "sma50": _clean_num(m50, 2),
                "sma200": _clean_num(m200, 2),
            }
        )

    latest_date = dates[-1]
    ks = chart_data.get("key_stats") or {}
    cur = _clean_num(ks.get("current_price"), 2) or _clean_num(closes[-1], 2)
    cutoff_52w = latest_date - timedelta(days=365)
    w_vals = [
        b["high"] for b in bars if b["date"] >= cutoff_52w.isoformat() and b["high"]
    ]
    w_lows = [
        b["low"] for b in bars if b["date"] >= cutoff_52w.isoformat() and b["low"]
    ]
    hi_52 = _clean_num(ks.get("high_52w"), 2) or (max(w_vals) if w_vals else cur)
    lo_52 = _clean_num(ks.get("low_52w"), 2) or (min(w_lows) if w_lows else cur)
    range_52w = {
        "low": lo_52,
        "high": hi_52,
        "current": cur,
        "pct_below_high": (
            _clean_num(((cur / hi_52) - 1.0) * 100.0, 1)
            if cur is not None and hi_52 and hi_52 > 0
            else None
        ),
        "pct_above_low": (
            _clean_num(((cur / lo_52) - 1.0) * 100.0, 1)
            if cur is not None and lo_52 and lo_52 > 0
            else None
        ),
    }

    bm_pts: List[Tuple[date, float]] = []
    for row in (chart_data.get("benchmark") or {}).get("history") or []:
        if not isinstance(row, dict):
            continue
        dt_raw = str(row.get("date") or "")[:10]
        val = _clean_num(row.get("close"), 4)
        if not dt_raw or val is None or val <= 0:
            continue
        try:
            bm_pts.append((date.fromisoformat(dt_raw), val))
        except ValueError:
            continue
    bm_pts.sort(key=lambda x: x[0])
    bm_dates = [p[0] for p in bm_pts]
    bm_vals = [p[1] for p in bm_pts]

    as_of = str(
        (chart_data.get("snapshot") or {}).get("price_date") or latest_date.isoformat()
    )
    return (
        {"bars": bars, "range_52w": range_52w, "as_of": as_of},
        _compute_returns_compared(dates, closes, bm_dates, bm_vals, latest_date),
    )


def _overlay_fresh_chart_prices(
    prices: Dict[str, Any], chart_data: Dict[str, Any], chart_as_of: str
) -> None:
    """Append newer chart_data bars onto parquet history and refresh range_52w."""
    bars = prices.setdefault("bars", [])
    last_bar_date = str(bars[-1]["date"])[:10] if bars else ""
    hist_pts: List[Tuple[str, float, Dict[str, Any]]] = []
    for row in chart_data.get("price_history") or []:
        if not isinstance(row, dict):
            continue
        dt_str = str(row.get("date") or "")[:10]
        c_val = _clean_num(row.get("close"), 4)
        if not dt_str or c_val is None or c_val <= 0 or dt_str <= last_bar_date:
            continue
        hist_pts.append((dt_str, float(c_val), row))
    hist_pts.sort(key=lambda item: item[0])
    for dt_str, c_val, row in hist_pts:
        bars.append(
            {
                "date": dt_str,
                "open": _clean_num(row.get("open"), 2) or _clean_num(c_val, 2),
                "high": _clean_num(row.get("high"), 2) or _clean_num(c_val, 2),
                "low": _clean_num(row.get("low"), 2) or _clean_num(c_val, 2),
                "close": _clean_num(c_val, 2),
                "adj_close": _clean_num(c_val, 4),
                "volume": int(_clean_num(row.get("volume"), 0) or 0),
                "sma50": None,
                "sma200": None,
            }
        )
        last_bar_date = dt_str

    ks = chart_data.get("key_stats") or {}
    snap = chart_data.get("snapshot") or {}
    cur = _clean_num(ks.get("current_price") or snap.get("price"), 2)
    if cur is not None and cur > 0 and chart_as_of and chart_as_of > last_bar_date:
        bars.append(
            {
                "date": chart_as_of,
                "open": cur,
                "high": cur,
                "low": cur,
                "close": cur,
                "adj_close": cur,
                "volume": 0,
                "sma50": None,
                "sma200": None,
            }
        )

    if cur is None and bars:
        cur = _clean_num(bars[-1].get("close"), 2)
    if chart_as_of:
        prices["as_of"] = chart_as_of

    r52 = dict(prices.get("range_52w") or {})
    hi = _clean_num(ks.get("high_52w"), 2) or _clean_num(r52.get("high"), 2)
    lo = _clean_num(ks.get("low_52w"), 2) or _clean_num(r52.get("low"), 2)
    if cur is not None:
        if hi is not None:
            hi = max(hi, cur)
        if lo is not None:
            lo = min(lo, cur)
        r52["current"] = cur
    if hi is not None:
        r52["high"] = hi
    if lo is not None:
        r52["low"] = lo
    if cur is not None and hi and hi > 0:
        r52["pct_below_high"] = _clean_num(((cur / hi) - 1.0) * 100.0, 1)
    if cur is not None and lo and lo > 0:
        r52["pct_above_low"] = _clean_num(((cur / lo) - 1.0) * 100.0, 1)
    prices["range_52w"] = r52


def _statements_from_chart_data(
    chart_data: Dict[str, Any],
) -> Dict[str, List[Dict[str, Any]]]:
    fin = chart_data.get("financials") or {}
    inc_src = fin.get("annual_income") or {}
    cf_src = fin.get("cash_flow") or {}

    def _m(v: Any) -> Optional[float]:
        n = _clean_num(v, 4)
        return round(n * 1_000_000.0, 2) if n is not None else None

    inc_rows: List[Dict[str, Any]] = []
    if isinstance(inc_src, dict):
        for dt_key, vals in sorted(inc_src.items()):
            if not isinstance(vals, dict):
                continue
            try:
                yr = int(str(dt_key)[:4])
            except ValueError:
                continue
            rev = _m(vals.get("revenue_m"))
            gp = _m(vals.get("gross_profit_m"))
            cogs = round(rev - gp, 2) if rev is not None and gp is not None else None
            inc_rows.append(
                {
                    "year": yr,
                    "revenue": rev,
                    "cost_of_revenue": cogs,
                    "gross_profit": gp,
                    "rd_expense": None,
                    "sga_expense": None,
                    "operating_income": _m(vals.get("operating_income_m")),
                    "interest_expense": None,
                    "pretax_income": None,
                    "income_tax": None,
                    "net_income": _m(vals.get("net_income_m")),
                    "eps_diluted": _clean_num(vals.get("eps_diluted"), 2),
                    "shares_outstanding": None,
                }
            )

    cf_rows: List[Dict[str, Any]] = []
    if isinstance(cf_src, dict):
        for dt_key, vals in sorted(cf_src.items()):
            if not isinstance(vals, dict):
                continue
            try:
                yr = int(str(dt_key)[:4])
            except ValueError:
                continue
            capex = _m(vals.get("capex_m"))
            cf_rows.append(
                {
                    "year": yr,
                    "operating_cash_flow": _m(vals.get("operating_cf_m")),
                    "capex": -abs(capex) if capex is not None else None,
                    "free_cash_flow": _m(vals.get("free_cash_flow_m")),
                    "share_repurchases": _m(vals.get("buybacks_m")),
                    "dividends_paid": _m(vals.get("dividends_paid_m")),
                    "depreciation_amortization": None,
                    "shares_outstanding": None,
                }
            )

    return {"income_statement": inc_rows, "cash_flow": cf_rows, "balance_sheet": []}


def _peers_from_chart_data(
    chart_data: Dict[str, Any], symbol: str
) -> List[Dict[str, Any]]:
    raw_peers = chart_data.get("peers") or []
    out: List[Dict[str, Any]] = []
    for p in raw_peers:
        if not isinstance(p, dict):
            continue
        tkr = str(p.get("symbol") or "").upper()
        if not tkr:
            continue
        mcap_b = _clean_num(p.get("market_cap_b"), 4)
        rev_g = _clean_num(p.get("revenue_growth_pct"), 4)
        ret_12 = _clean_num(p.get("return_12m_pct"), 4)
        div_y = _clean_num(p.get("dividend_yield_pct"), 4)
        out.append(
            {
                "ticker": tkr,
                "name": str(p.get("name") or ""),
                "is_target": bool(p.get("is_subject")) or tkr == symbol,
                "market_cap": (
                    round(mcap_b * 1_000_000_000.0, 0)
                    if mcap_b is not None
                    else _clean_num(p.get("market_cap"), 0)
                ),
                "pe_ratio": _clean_num(p.get("pe_ttm") or p.get("pe_ratio"), 2),
                "revenue_growth_1y": (
                    _clean_num(rev_g / 100.0, 4) if rev_g is not None else None
                ),
                "return_12m": (
                    _clean_num(ret_12 / 100.0, 4) if ret_12 is not None else None
                ),
                "dividend_yield": (
                    _clean_num(div_y / 100.0, 4) if div_y is not None else None
                ),
            }
        )
    out.sort(key=lambda r: (not r["is_target"], -(r["market_cap"] or 0)))
    return out


def _hydrate_metrics_from_chart_data(
    metrics: Dict[str, Any],
    chart_data: Dict[str, Any],
    prices: Dict[str, Any],
    returns_compared: List[Dict[str, Any]],
    *,
    overwrite: bool = False,
) -> None:
    ks = chart_data.get("key_stats") or {}
    snap = chart_data.get("snapshot") or {}

    def _put(k: str, v: Any, *, prefer_fresh: bool = False) -> None:
        if v is not None and (metrics.get(k) is None or (prefer_fresh and overwrite)):
            metrics[k] = v

    _put(
        "close_price",
        _clean_num(ks.get("current_price") or snap.get("price"), 2),
        prefer_fresh=True,
    )
    _put(
        "market_cap",
        _clean_num(ks.get("market_cap") or snap.get("market_cap"), 0),
        prefer_fresh=True,
    )
    _put("pe_ratio", _clean_num(ks.get("pe_ratio"), 2), prefer_fresh=True)
    if clean_pe := metrics.get("pe_ratio"):
        try:
            if float(clean_pe) > 0:
                _put(
                    "earnings_yield",
                    _clean_num(1.0 / float(clean_pe), 4),
                    prefer_fresh=True,
                )
        except (TypeError, ValueError):
            pass
    _put("ev_to_ebitda", _clean_num(ks.get("ev_to_ebitda"), 2), prefer_fresh=True)
    _put("peg_ratio", _clean_num(ks.get("peg"), 2), prefer_fresh=True)
    _put("beta", _clean_num(ks.get("beta"), 2), prefer_fresh=True)
    if ks.get("fcf_yield_pct") is not None:
        _put(
            "fcf_yield",
            _clean_num(float(ks["fcf_yield_pct"]) / 100.0, 4),
            prefer_fresh=True,
        )

    r52 = prices.get("range_52w") or {}
    if r52.get("pct_below_high") is not None:
        _put(
            "pct_from_52w_high",
            _clean_num(float(r52["pct_below_high"]) / 100.0, 4),
            prefer_fresh=True,
        )
    if r52.get("pct_above_low") is not None:
        _put(
            "pct_from_52w_low",
            _clean_num(float(r52["pct_above_low"]) / 100.0, 4),
            prefer_fresh=True,
        )

    inc_src = (chart_data.get("financials") or {}).get("annual_income") or {}
    if isinstance(inc_src, dict) and inc_src:
        _, latest_inc = max(inc_src.items(), key=lambda kv: str(kv[0]))
        if isinstance(latest_inc, dict):
            rev = _clean_num(latest_inc.get("revenue_m"), 4)
            gp = _clean_num(latest_inc.get("gross_profit_m"), 4)
            op = _clean_num(latest_inc.get("operating_income_m"), 4)
            ni = _clean_num(latest_inc.get("net_income_m"), 4)
            yoy = _clean_num(latest_inc.get("revenue_yoy_pct"), 4)
            if rev and rev > 0:
                if gp is not None:
                    _put("gross_margin", _clean_num(gp / rev, 4))
                if op is not None:
                    _put("operating_margin", _clean_num(op / rev, 4))
                if ni is not None:
                    _put("net_margin", _clean_num(ni / rev, 4))
            if yoy is not None:
                _put("revenue_growth_1y", _clean_num(yoy / 100.0, 4))

    ret_map = {r["horizon"]: r.get("stock_pct") for r in returns_compared}
    for h_label, m_key in [
        ("1M", "return_1m"),
        ("3M", "return_3m"),
        ("6M", "return_6m"),
        ("1Y", "return_12m"),
    ]:
        if ret_map.get(h_label) is not None:
            _put(m_key, _clean_num(float(ret_map[h_label]) / 100.0, 4))

    if snap.get("price_date") or chart_data.get("data_fetched_at"):
        _put(
            "latest_filing_date",
            str(snap.get("price_date") or chart_data.get("data_fetched_at") or "")[:10],
        )


def _build_annual_statements(
    cik: Optional[str], data_dir: Optional[Path]
) -> Dict[str, List[Dict[str, Any]]]:
    empty = {"income_statement": [], "cash_flow": [], "balance_sheet": []}
    if not cik:
        return empty
    facts = facts_as_of(cik, date.today(), data_dir=data_dir)
    if facts.empty:
        return empty

    aliases = load_xbrl_tag_aliases()
    dur_map = aliases.get("duration_items", {})
    ins_map = aliases.get("instant_items", {})

    # Extract annual FY durations (330..390 days) and instant values grouped by year
    has_ps = "period_start" in facts.columns
    by_tag: Dict[str, List[Tuple[Optional[date], date, date, float]]] = {}
    for row in facts.itertuples(index=False):
        ps = row.period_start if has_ps and pd.notna(row.period_start) else None
        pe = row.period_end
        fl = row.filed
        val = float(row.value)
        if pe is None or not math.isfinite(val):
            continue
        by_tag.setdefault(str(row.tag), []).append((ps, pe, fl, val))

    def _annual_dur_series(candidate_tags: List[str]) -> Dict[int, float]:
        for tag in candidate_tags:
            rows = by_tag.get(tag, [])
            best: Dict[int, Tuple[date, float]] = {}
            for ps, pe, fl, val in rows:
                if ps is None:
                    continue
                days = (pe - ps).days
                if 330 <= days <= 390:
                    yr = pe.year
                    prev = best.get(yr)
                    if prev is None or fl > prev[0]:
                        best[yr] = (fl, val)
            if best:
                return {yr: v for yr, (_, v) in best.items()}
        return {}

    def _annual_ins_series(candidate_tags: List[str]) -> Dict[int, float]:
        for tag in candidate_tags:
            rows = by_tag.get(tag, [])
            best: Dict[int, Tuple[date, date, float]] = {}
            for ps, pe, fl, val in rows:
                if ps is not None:
                    continue
                yr = pe.year
                prev = best.get(yr)
                cand = (pe, fl, val)
                if prev is None or cand[:2] > prev[:2]:
                    best[yr] = cand
            if best:
                return {yr: v for yr, (_, _, v) in best.items()}
        return {}

    series: Dict[str, Dict[int, float]] = {}
    for name, ctags in dur_map.items():
        series[name] = _annual_dur_series(ctags)
    for name, ctags in ins_map.items():
        series[name] = _annual_ins_series(ctags)

    all_years = sorted(
        {
            yr
            for key in ("revenue", "operating_cash_flow", "total_assets")
            for yr in series.get(key, {})
        }
    )[-6:]

    inc_rows: List[Dict[str, Any]] = []
    cf_rows: List[Dict[str, Any]] = []
    bs_rows: List[Dict[str, Any]] = []

    def _val(key: str, yr: int) -> Optional[float]:
        return _clean_num(series.get(key, {}).get(yr), 2)

    for yr in all_years:
        rev = _val("revenue", yr)
        cogs = _val("cost_of_revenue", yr)
        gp = _val("gross_profit", yr)
        if gp is None and rev is not None and cogs is not None:
            gp = round(rev - cogs, 2)
        inc_rows.append(
            {
                "year": yr,
                "revenue": rev,
                "cost_of_revenue": cogs,
                "gross_profit": gp,
                "rd_expense": _val("rd_expense", yr),
                "sga_expense": _val("sga_expense", yr),
                "operating_income": _val("operating_income", yr),
                "interest_expense": _val("interest_expense", yr),
                "pretax_income": _val("pretax_income", yr),
                "income_tax": _val("income_tax", yr),
                "net_income": _val("net_income", yr),
                "eps_diluted": _val("eps_diluted", yr),
                "shares_outstanding": _val("shares_outstanding", yr),
            }
        )

        ocf = _val("operating_cash_flow", yr)
        capex = _val("capex", yr)
        fcf = (
            round(ocf - abs(capex), 2) if ocf is not None and capex is not None else ocf
        )
        cf_rows.append(
            {
                "year": yr,
                "operating_cash_flow": ocf,
                "capex": -abs(capex) if capex is not None else None,
                "free_cash_flow": fcf,
                "share_repurchases": _val("share_repurchases", yr),
                "dividends_paid": _val("dividends_paid", yr),
                "depreciation_amortization": _val("depreciation_amortization", yr),
                "shares_outstanding": _val("shares_outstanding", yr),
            }
        )

        cash_eq = _val("cash_and_equivalents", yr)
        st_inv = _val("short_term_investments", yr)
        cash_st = (
            round((cash_eq or 0.0) + (st_inv or 0.0), 2)
            if (cash_eq is not None or st_inv is not None)
            else None
        )
        st_d = _val("short_term_debt", yr)
        lt_d = _val("long_term_debt", yr)
        tot_debt = (
            round((st_d or 0.0) + (lt_d or 0.0), 2)
            if (st_d is not None or lt_d is not None)
            else None
        )
        ca = _val("current_assets", yr)
        cl = _val("current_liabilities", yr)
        eq = _val("stockholders_equity", yr)
        gw = (_val("goodwill", yr) or 0.0) + (_val("intangibles", yr) or 0.0)
        tot_a = _val("total_assets", yr)
        tot_l = _val("total_liabilities", yr)
        if tot_l is None and tot_a is not None and eq is not None:
            tot_l = round(tot_a - eq, 2)
        bs_rows.append(
            {
                "year": yr,
                "cash_and_st": cash_st,
                "accounts_receivable": _val("accounts_receivable", yr),
                "inventory": _val("inventory", yr),
                "current_assets": ca,
                "ppe_net": _val("ppe_net", yr),
                "goodwill_intangibles": round(gw, 2) if gw > 0 else None,
                "total_assets": tot_a,
                "accounts_payable": _val("accounts_payable", yr),
                "current_liabilities": cl,
                "total_debt": tot_debt,
                "total_liabilities": tot_l,
                "stockholders_equity": eq,
                "net_cash": (
                    round(cash_st - tot_debt, 2)
                    if cash_st is not None and tot_debt is not None
                    else None
                ),
                "working_capital": (
                    round(ca - cl, 2) if ca is not None and cl is not None else None
                ),
                "current_ratio": (
                    _clean_num(ca / cl, 2) if ca is not None and cl and cl > 0 else None
                ),
                "debt_to_equity": (
                    _clean_num(tot_debt / eq, 2)
                    if tot_debt is not None and eq and eq > 0
                    else None
                ),
            }
        )

    return {
        "income_statement": inc_rows,
        "cash_flow": cf_rows,
        "balance_sheet": bs_rows,
    }


def _find_peers(
    snap_df: pd.DataFrame, target_row: Optional[Dict[str, Any]], symbol: str
) -> List[Dict[str, Any]]:
    if snap_df.empty or not target_row:
        return []
    sic = str(target_row.get("sic") or "")
    target_mcap = float(target_row.get("market_cap") or 0.0)
    work = snap_df.copy()
    if sic and len(sic) >= 2 and "sic" in work.columns:
        sic_str = work["sic"].fillna("").astype(str)
        same_2 = work[sic_str.str.startswith(sic[:2])]
        if len(same_2) >= 3:
            work = same_2.copy()

    work["_diff"] = (
        pd.to_numeric(work.get("market_cap"), errors="coerce").fillna(0.0) - target_mcap
    ).abs()
    work = work.sort_values("_diff", ascending=True)
    picks = work[work["ticker"].astype(str).str.upper() != symbol].head(9)
    rows = [target_row] + picks.to_dict(orient="records")

    out: List[Dict[str, Any]] = []
    for r in rows:
        tkr = str(r.get("ticker", "")).upper()
        out.append(
            {
                "ticker": tkr,
                "name": str(r.get("name") or ""),
                "is_target": tkr == symbol,
                "market_cap": _clean_num(r.get("market_cap"), 0),
                "pe_ratio": _clean_num(r.get("pe_ratio"), 2),
                "revenue_growth_1y": _clean_num(r.get("revenue_growth_1y"), 4),
                "return_12m": _clean_num(r.get("return_12m"), 4),
                "dividend_yield": _clean_num(r.get("dividend_yield"), 4),
            }
        )
    return out


def _build_earnings_analytics(
    symbol: str, price_bars: List[Dict[str, Any]], include_live: bool
) -> Dict[str, Any]:
    empty = {"available": False, "reports": [], "summary": {}}
    if not include_live:
        return empty

    def _pull() -> Optional[List[Dict[str, Any]]]:
        import yfinance as yf

        ed = yf.Ticker(symbol).earnings_dates
        if ed is None or ed.empty:
            return None
        rows: List[Dict[str, Any]] = []
        for idx, r in ed.iterrows():
            dt_str = (
                idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            )
            est = _clean_num(r.get("EPS Estimate"), 4)
            act = _clean_num(r.get("Reported EPS"), 4)
            surp = _clean_num(r.get("Surprise(%)"), 2)
            rows.append(
                {
                    "date": dt_str,
                    "eps_estimate": est,
                    "eps_actual": act,
                    "surprise_pct": surp,
                }
            )
        return rows

    raw_rows = _live_cached("earnings", symbol, _pull)
    if not raw_rows:
        return empty

    # Index local daily bars for report-day reaction math
    bar_dates = [b["date"] for b in price_bars]
    avg_vol = (
        sum(b["volume"] for b in price_bars[-60:]) / max(1, len(price_bars[-60:]))
        if price_bars
        else 0.0
    )

    enriched: List[Dict[str, Any]] = []
    past_moves: List[float] = []
    up_cnt = 0
    beat_cnt = 0
    for row in raw_rows[:24]:
        d = row["date"]
        item = dict(row)
        item.update(
            {
                "gap_open_pct": None,
                "report_day_move_pct": None,
                "next_5d_pct": None,
                "next_20d_pct": None,
                "volume_vs_normal": None,
            }
        )
        if bar_dates and d <= bar_dates[-1] and row["eps_actual"] is not None:
            pos = bisect.bisect_left(bar_dates, d)
            if 1 <= pos < len(price_bars):
                prev_c = price_bars[pos - 1]["close"]
                day_b = price_bars[pos]
                if prev_c and prev_c > 0:
                    if day_b["open"]:
                        item["gap_open_pct"] = _clean_num(
                            (day_b["open"] / prev_c - 1.0) * 100.0, 2
                        )
                    if day_b["close"]:
                        mv = (day_b["close"] / prev_c - 1.0) * 100.0
                        item["report_day_move_pct"] = _clean_num(mv, 2)
                        past_moves.append(mv)
                        if mv > 0:
                            up_cnt += 1
                    if avg_vol > 0 and day_b["volume"]:
                        item["volume_vs_normal"] = _clean_num(
                            day_b["volume"] / avg_vol, 1
                        )
                    if pos + 5 < len(price_bars) and price_bars[pos + 5]["close"]:
                        item["next_5d_pct"] = _clean_num(
                            (price_bars[pos + 5]["close"] / prev_c - 1.0) * 100.0, 2
                        )
                    if pos + 20 < len(price_bars) and price_bars[pos + 20]["close"]:
                        item["next_20d_pct"] = _clean_num(
                            (price_bars[pos + 20]["close"] / prev_c - 1.0) * 100.0, 2
                        )
            if (row["surprise_pct"] or 0.0) > 0:
                beat_cnt += 1
        enriched.append(item)

    actuals = [r for r in enriched if r["eps_actual"] is not None]
    upcoming = [r for r in enriched if r["eps_actual"] is None]
    typical = (
        _clean_num(sum(abs(m) for m in past_moves) / len(past_moves), 1)
        if past_moves
        else None
    )

    return {
        "available": True,
        "upcoming": upcoming[0] if upcoming else None,
        "latest": actuals[0] if actuals else None,
        "reports": enriched,
        "summary": {
            "count": len(actuals),
            "beat_count": beat_cnt,
            "up_count": up_cnt,
            "typical_move_pct": typical,
        },
    }


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_TAIL_RE = re.compile(r"<[^>]*$")
_SEC_STATE_SUFFIX_RE = re.compile(r"/[A-Z]{2,3}/?")
_CORP_SUFFIX_RE = re.compile(
    r"\b(?:inc|incorporated|corp|corporation|co|company|ltd|limited|plc|"
    r"holdings|holding|group|lp|llc|nv|sa|ag|se|class\s+[ab]|cl\s+[ab])\b",
    re.IGNORECASE,
)
_GENERIC_CORP_WORDS = frozenset(
    {
        "american",
        "united",
        "general",
        "first",
        "national",
        "global",
        "international",
        "pacific",
        "capital",
        "financial",
        "energy",
        "health",
        "digital",
        "advanced",
        "standard",
        "bank",
        "systems",
        "technologies",
        "solutions",
        "services",
        "industries",
        "partners",
        "trust",
    }
)


def _short_company_name(name: str) -> str:
    """Return concise company name with SEC state/legal suffixes removed."""
    s = _SEC_STATE_SUFFIX_RE.sub(" ", str(name or ""))
    s = re.sub(r"[.,&()]+", " ", s)
    s = _CORP_SUFFIX_RE.sub(" ", s)
    tokens = [t for t in s.split() if t]
    if tokens and tokens[0].lower() == "the" and len(tokens) > 1:
        tokens = tokens[1:]
    return " ".join(tokens).strip()


def _is_news_relevant(item: Dict[str, Any], symbol: str, company_name: str) -> bool:
    """Return True only when item genuinely references ``symbol`` or its company."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return False
    haystack = f"{item.get('title') or ''} {item.get('summary') or ''}"

    if len(sym) <= 2:
        tkr_pat = (
            rf"(?:\$|NYSE:\s*|NASDAQ:\s*|\(){re.escape(sym)}(?=\)|[^A-Za-z0-9._/-]|$)"
        )
    else:
        tkr_pat = rf"(?<![A-Za-z0-9._/-]){re.escape(sym)}(?![A-Za-z0-9._/-])"
    if re.search(tkr_pat, haystack):
        return True

    short = _short_company_name(company_name)
    if short:
        if re.search(rf"\b{re.escape(short)}\b", haystack, re.IGNORECASE):
            return True
        words = short.split()
        if len(words) > 1:
            first = words[0]
            if len(first) >= 4 and first.lower() not in _GENERIC_CORP_WORDS:
                if re.search(rf"\b{re.escape(first)}\b", haystack, re.IGNORECASE):
                    return True
    return False


def _clean_news_item(it: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Normalize FreeNewsTool/NewsData dict and strip HTML/duplicate RSS text."""
    title = html.unescape(str(it.get("title") or "")).strip()
    if not title:
        return None

    source = html.unescape(str(it.get("source") or "")).strip()
    if source:
        for sep in (" - ", " | ", " — "):
            suffix = f"{sep}{source}"
            if title.endswith(suffix) and len(title) > len(suffix) + 8:
                title = title[: -len(suffix)].strip()
                break

    link = str(it.get("link") or it.get("url") or "").strip()
    published = str(it.get("published") or it.get("published_at") or "").strip()

    raw_sum = str(it.get("summary") or "")
    cleaned_sum = _HTML_TAG_RE.sub(" ", raw_sum)
    cleaned_sum = _HTML_TAIL_RE.sub("", cleaned_sum)
    cleaned_sum = " ".join(html.unescape(cleaned_sum).split())

    lower_sum = cleaned_sum.lower()
    lower_title = title.lower()
    if (
        not cleaned_sum
        or lower_sum.startswith(("http://", "https://"))
        or (len(lower_title) >= 20 and lower_sum.startswith(lower_title[:24]))
        or (len(lower_sum) >= 3 and lower_title.startswith(lower_sum))
    ):
        cleaned_sum = ""

    return {
        "title": title,
        "source": source,
        "published": published,
        "link": link,
        "summary": cleaned_sum,
    }


def _fetch_live_news(
    symbol: str, include_live: bool, company_name: str = ""
) -> List[Dict[str, Any]]:
    if not include_live:
        return []

    short_name = _short_company_name(company_name)
    if short_name:
        if len(symbol) <= 2:
            search_query = f'"{short_name}" stock'
        else:
            search_query = f'"{short_name}" OR "{symbol} stock"'
    else:
        search_query = f'"{symbol}" stock'

    def _pull() -> List[Dict[str, Any]]:
        from ..tools.free_data_collection import FreeNewsTool

        res = FreeNewsTool()._run(symbol, query=search_query, limit=25)
        items = res.get("news_data") or []
        out: List[Dict[str, Any]] = []
        seen_titles: set[str] = set()
        for it in items:
            cleaned = _clean_news_item(it)
            if cleaned is None:
                continue
            if not _is_news_relevant(cleaned, symbol, company_name):
                continue
            key = cleaned["title"].lower()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            out.append(cleaned)
            if len(out) >= 15:
                break
        return out

    return _live_cached("news", symbol, _pull) or []


def build_stock_dossier(
    symbol: str,
    *,
    data_dir: Optional[Path] = None,
    include_live: bool = True,
) -> Dict[str, Any]:
    """Assemble the complete multi-tab equity dossier for ``symbol``."""
    sym = safe_symbol(symbol)
    if not sym:
        raise ValueError(f"Invalid symbol: {symbol!r}")

    resolved_dir = (
        Path(data_dir) if data_dir is not None else Path(settings.quant_data_dir)
    )
    uni_df = load_security_master(resolved_dir)
    uni_row: Optional[Dict[str, Any]] = None
    if not uni_df.empty and "ticker" in uni_df.columns:
        hit = uni_df[uni_df["ticker"].astype(str).str.upper() == sym]
        if not hit.empty:
            uni_row = hit.iloc[0].to_dict()

    try:
        snap_df, snap_meta = load_latest_snapshot_df(resolved_dir)
    except FileNotFoundError:
        snap_df, snap_meta = pd.DataFrame(), {}

    snap_row: Optional[Dict[str, Any]] = None
    if not snap_df.empty and "ticker" in snap_df.columns:
        hit = snap_df[snap_df["ticker"].astype(str).str.upper() == sym]
        if not hit.empty:
            snap_row = hit.iloc[0].to_dict()

    chart_path = _paths.chart_path(sym)
    chart_data: Dict[str, Any] = {}
    if chart_path and chart_path.exists():
        try:
            chart_data = json.loads(chart_path.read_text(encoding="utf-8"))
        except Exception:
            chart_data = {}

    if uni_row is None and snap_row is None and not chart_data:
        raise LookupError(f"Symbol {sym} not found in universe or local reports")

    chart_snap = chart_data.get("snapshot") or {}
    chart_as_of = str(
        chart_snap.get("price_date") or chart_data.get("data_fetched_at") or ""
    )[:10]
    snap_as_of = str(snap_meta.get("date") or "")[:10]
    chart_is_newer = bool(
        chart_data and chart_as_of and (not snap_as_of or chart_as_of > snap_as_of)
    )

    sec_id = str((snap_row or uni_row or {}).get("security_id") or "") or None
    cik_raw = (snap_row or uni_row or {}).get("cik")
    cik = str(cik_raw).zfill(10) if cik_raw and str(cik_raw) != "nan" else None

    scoring_models = (
        _score_all_nine_models(
            snap_df, snap_meta.get("date"), sym, data_dir=resolved_dir
        )
        if not snap_df.empty and snap_row is not None
        else []
    )
    primary_audit = None
    if not snap_df.empty and snap_row is not None:
        try:
            primary_audit = audit_symbol(
                snap_df,
                sym,
                get_preset("weighted_ranking"),
                snapshot_date=snap_meta.get("date"),
            ).model_dump()
        except Exception:
            primary_audit = None

    bm_df = load_benchmarks(resolved_dir)
    prices, returns_compared = _build_price_and_returns(sec_id, bm_df, resolved_dir)
    price_as_of = str(prices.get("as_of") or "")[:10]
    chart_price_is_newer = bool(
        chart_data and chart_as_of and (not price_as_of or chart_as_of > price_as_of)
    )
    if not prices.get("bars") and chart_data.get("price_history"):
        prices, fallback_ret = _prices_and_returns_from_chart_data(chart_data)
        if not returns_compared:
            returns_compared = fallback_ret
        if chart_as_of:
            _overlay_fresh_chart_prices(prices, chart_data, chart_as_of)
    elif chart_price_is_newer and chart_data:
        _overlay_fresh_chart_prices(prices, chart_data, chart_as_of)

    statements = _build_annual_statements(cik, resolved_dir)
    if (
        not statements.get("income_statement")
        and not statements.get("cash_flow")
        and chart_data.get("financials")
    ):
        statements = _statements_from_chart_data(chart_data)

    peers = _find_peers(snap_df, snap_row, sym)
    if not peers and chart_data.get("peers"):
        peers = _peers_from_chart_data(chart_data, sym)

    # Disclosures from SQLite
    insiders = db.list_insider_trades(symbol=sym, limit=200)
    monthly_buckets: Dict[str, Dict[str, float]] = {}
    cutoff_90 = (date.today() - timedelta(days=90)).isoformat()
    net_buy_90 = 0.0
    buyers_90: set[str] = set()
    for tr in insiders:
        if not tr.get("is_open_market"):
            continue
        usd = float(tr.get("usd_value") or 0.0)
        code = str(tr.get("tx_code") or "").upper()
        ym = str(tr.get("tx_date") or "")[:7]
        if ym:
            b = monthly_buckets.setdefault(ym, {"bought": 0.0, "sold": 0.0})
            if code == "P":
                b["bought"] += usd
            elif code == "S":
                b["sold"] += usd
        if str(tr.get("tx_date") or "") >= cutoff_90:
            if code == "P":
                net_buy_90 += usd
                buyers_90.add(str(tr.get("insider_name") or ""))
            elif code == "S":
                net_buy_90 -= usd

    monthly_flow = [
        {"month": m, "bought": round(v["bought"], 2), "sold": round(v["sold"], 2)}
        for m, v in sorted(monthly_buckets.items())[-14:]
    ]
    fresh_mcap = _clean_num(
        (chart_data.get("key_stats") or {}).get("market_cap")
        or (chart_data.get("snapshot") or {}).get("market_cap"),
        0,
    )
    mcap = (
        fresh_mcap
        if (chart_is_newer and fresh_mcap)
        else _clean_num((snap_row or {}).get("market_cap"), 0)
    )
    ins_summary = {
        "net_90d_usd": round(net_buy_90, 2),
        "net_90d_pct_mcap": (
            _clean_num((net_buy_90 / mcap) * 100.0, 4) if mcap and mcap > 0 else None
        ),
        "buyers_90d": len([b for b in buyers_90 if b]),
        "total_trades": len(insiders),
        "monthly_flow": monthly_flow,
    }

    institutions = db.list_super_investor_holdings(symbol=sym, limit=100)
    congress = db.list_congress_trades(symbol=sym, limit=100)
    conv_all = db.list_convergence_signals(min_score=1, limit=500)
    convergence = next((c for c in conv_all if c.get("symbol") == sym), None)

    company_info = chart_data.get("company") or {}
    company_name = str(
        (snap_row or uni_row or {}).get("name") or company_info.get("name") or sym
    )
    earnings = _build_earnings_analytics(sym, prices.get("bars") or [], include_live)
    news = _fetch_live_news(sym, include_live, company_name=company_name)

    # Clean snapshot scalar metrics
    clean_metrics: Dict[str, Any] = {}
    if snap_row:
        for k, v in snap_row.items():
            if k in {
                "security_id",
                "ticker",
                "name",
                "exchange",
                "indices",
                "cik",
                "sic",
            }:
                continue
            if isinstance(v, (int, float)):
                clean_metrics[k] = _clean_num(v, 4)
            elif v is not None and str(v) != "nan":
                clean_metrics[k] = str(v)

    _hydrate_metrics_from_chart_data(
        clean_metrics,
        chart_data,
        prices,
        returns_compared,
        overwrite=chart_is_newer,
    )
    exchange_str = str(
        (snap_row or uni_row or {}).get("exchange")
        or company_info.get("exchange")
        or ""
    )
    scoring_source: Optional[str] = "snapshot" if snap_row is not None else None
    if not scoring_models and snap_row is None and not snap_df.empty:
        scoring_models, synth_audit = _score_synthetic_row(
            snap_df,
            sym,
            company_name,
            exchange_str,
            clean_metrics,
            snap_meta.get("date"),
        )
        if primary_audit is None:
            primary_audit = synth_audit
        if scoring_models or primary_audit:
            scoring_source = "report_metrics"

    html_path = _paths.html_path(sym)
    etf_profile = dict((chart_data or {}).get("etf_profile") or {})
    asset_type = str(
        (chart_data or {}).get("asset_type") or ("etf" if etf_profile else "stock")
    )
    etf_all_holdings = normalize_etf_holdings(
        etf_profile.get("holdings") or etf_profile.get("top_holdings")
    )
    if asset_type == "etf" and len(etf_all_holdings) < 10 and include_live:
        try:
            from ..tools.etf_holdings import (
                fetch_sec_etf_holdings,
                merge_sec_into_etf_profile,
            )

            sec_etf = fetch_sec_etf_holdings(
                sym,
                fund_name=company_name,
                fund_family=etf_profile.get("fund_family"),
            )
            if sec_etf.get("holdings"):
                etf_profile = merge_sec_into_etf_profile(etf_profile, sec_etf)
                etf_all_holdings = normalize_etf_holdings(etf_profile.get("holdings"))
        except Exception:
            pass
    etf_holdings = etf_all_holdings[:10]

    return {
        "symbol": sym,
        "name": company_name,
        "asset_type": asset_type,
        "etf_profile": etf_profile or None,
        "etf_holdings": etf_holdings,
        "etf_all_holdings": etf_all_holdings,
        "etf_holdings_as_of": etf_profile.get("holdings_as_of") or None,
        "etf_holdings_source": etf_profile.get("holdings_source") or None,
        "exchange": exchange_str,
        "sic": str((snap_row or uni_row or {}).get("sic") or ""),
        "cik": cik,
        "sector": company_info.get("sector"),
        "industry": company_info.get("industry"),
        "description": company_info.get("description") or "",
        "employees": company_info.get("employees"),
        "snapshot_date": snap_meta.get("date"),
        "metrics": clean_metrics,
        "scoring_source": scoring_source,
        "scoring_models": scoring_models,
        "primary_audit": primary_audit,
        "prices": prices,
        "returns_compared": returns_compared,
        "peers": peers,
        "statements": statements,
        "insiders": {"summary": ins_summary, "trades": insiders},
        "institutions": institutions,
        "congress": congress,
        "convergence": convergence,
        "earnings": earnings,
        "news": news,
        "has_ai_report": bool(html_path and html_path.exists()),
        "chart_data": chart_data or None,
    }
