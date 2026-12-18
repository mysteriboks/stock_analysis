"""Macro & factor-regime dashboard aggregator (zero LLM calls).

Combines Treasury yields, VIX / credit-spread risk indicators, 11 SPDR sector
relative strength rankings vs. SPY, and local quant-snapshot factor spreads.
"""

from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from ..config.settings import settings

_logger = logging.getLogger(__name__)

SECTOR_ETFS: List[tuple[str, str]] = [
    ("XLK", "Technology"),
    ("XLF", "Financials"),
    ("XLV", "Health Care"),
    ("XLE", "Energy"),
    ("XLI", "Industrials"),
    ("XLY", "Consumer Discretionary"),
    ("XLP", "Consumer Staples"),
    ("XLU", "Utilities"),
    ("XLRE", "Real Estate"),
    ("XLB", "Materials"),
    ("XLC", "Communication Services"),
]

_MACRO_CACHE: Dict[str, Any] = {"ts": 0.0, "payload": None}


def clear_macro_cache() -> None:
    """Clear in-process macro cache (used in tests and manual refreshes)."""
    _MACRO_CACHE["ts"] = 0.0
    _MACRO_CACHE["payload"] = None


def _bar_closes(symbol: str, start: str, end: str) -> List[Dict[str, Any]]:
    from .providers import ROUTER

    res = ROUTER.get_daily_bars(symbol, start, end) or {}
    bars = res.get("bars") or []
    return [b for b in bars if b.get("close") is not None]


def _pct_return(bars: List[Dict[str, Any]], lookback: int) -> Optional[float]:
    if len(bars) <= lookback or lookback <= 0:
        return None
    end_px = float(bars[-1]["close"])
    start_px = float(bars[-1 - lookback]["close"])
    if start_px <= 0:
        return None
    return round(((end_px / start_px) - 1.0) * 100.0, 2)


def _ytd_return(bars: List[Dict[str, Any]], year_prefix: str) -> Optional[float]:
    if len(bars) < 2:
        return None
    ytd_bars = [b for b in bars if str(b.get("date", "")).startswith(year_prefix)]
    if len(ytd_bars) < 2:
        return None
    # Use last close prior to current year when available, else first bar of year
    prior = [b for b in bars if str(b.get("date", "")) < f"{year_prefix}-01-01"]
    base = float(prior[-1]["close"]) if prior else float(ytd_bars[0]["close"])
    if base <= 0:
        return None
    return round(((float(ytd_bars[-1]["close"]) / base) - 1.0) * 100.0, 2)


def _fetch_fred_latest(series_id: str) -> Optional[float]:
    api_key = getattr(settings, "fred_api_key", "") or ""
    if not api_key or api_key == "demo":
        return None
    try:
        from ._http import SESSION

        resp = SESSION.get(
            "https://api.stlouisfed.org/fred/series/observations",
            params={
                "series_id": series_id,
                "api_key": api_key,
                "file_type": "json",
                "sort_order": "desc",
                "limit": 5,
            },
            timeout=6,
        )
        if resp.status_code != 200:
            return None
        for obs in resp.json().get("observations") or []:
            val = obs.get("value")
            if val not in (None, "", "."):
                return round(float(val), 2)
    except Exception as exc:
        _logger.debug("FRED %s lookup skipped: %s", series_id, exc)
    return None


def _compute_factor_leadership() -> Dict[str, Any]:
    """Compute Q5 - Q1 factor spreads from the latest local quant snapshot."""
    try:
        from ..quant.snapshot import load_latest_snapshot_df

        df, meta = load_latest_snapshot_df()
    except Exception:
        return {"available": False, "snapshot_date": None, "factors": []}

    if df is None or df.empty:
        return {"available": False, "snapshot_date": None, "factors": []}

    ret_col = next(
        (c for c in ("ret_1m", "ret_20d", "momentum_1m", "ret_3m") if c in df.columns),
        None,
    )
    ret_3m_col = next((c for c in ("ret_3m", "momentum_3m") if c in df.columns), None)
    if ret_col is None and ret_3m_col is None:
        return {
            "available": False,
            "snapshot_date": (meta or {}).get("snapshot_date"),
            "factors": [],
        }

    candidates = [
        ("value_score", "Value"),
        ("quality_score", "Quality"),
        ("momentum_score", "Momentum"),
        ("low_vol_score", "Low Volatility"),
        ("growth_score", "Growth"),
        ("composite_score", "Composite"),
    ]
    factors: List[Dict[str, Any]] = []
    for col, label in candidates:
        if col not in df.columns:
            continue
        sub = df.dropna(subset=[col])
        if len(sub) < 10:
            continue
        q80 = sub[col].quantile(0.8)
        q20 = sub[col].quantile(0.2)
        top = sub[sub[col] >= q80]
        bot = sub[sub[col] <= q20]
        if top.empty or bot.empty:
            continue
        spread_1m = None
        if ret_col and ret_col in sub.columns:
            t1 = top[ret_col].dropna().mean()
            b1 = bot[ret_col].dropna().mean()
            if t1 == t1 and b1 == b1:
                spread_1m = round((float(t1) - float(b1)) * 100.0, 2)
        spread_3m = None
        if ret_3m_col and ret_3m_col in sub.columns:
            t3 = top[ret_3m_col].dropna().mean()
            b3 = bot[ret_3m_col].dropna().mean()
            if t3 == t3 and b3 == b3:
                spread_3m = round((float(t3) - float(b3)) * 100.0, 2)
        factors.append(
            {
                "id": col,
                "label": label,
                "spread_1m_pct": spread_1m,
                "spread_3m_pct": spread_3m,
                "universe_count": int(len(sub)),
            }
        )
    factors.sort(
        key=lambda f: (f["spread_1m_pct"] is not None, f["spread_1m_pct"] or -999.0),
        reverse=True,
    )
    return {
        "available": bool(factors),
        "snapshot_date": (meta or {}).get("snapshot_date"),
        "factors": factors,
    }


def _classify_regime(
    vix: Optional[float], hyg_lqd_20d: Optional[float], spread_10_3m: Optional[float]
) -> Dict[str, Any]:
    reasons: List[str] = []
    label = "Neutral"
    if vix is not None and vix >= 25.0:
        label = "Risk-Off"
        reasons.append(f"Elevated VIX ({vix:.1f})")
    elif hyg_lqd_20d is not None and hyg_lqd_20d <= -2.0:
        label = "Risk-Off"
        reasons.append(f"Credit underperformance (HYG/LQD {hyg_lqd_20d:+.2f}%)")
    elif (
        vix is not None and vix < 18.5 and (hyg_lqd_20d is None or hyg_lqd_20d >= -0.5)
    ):
        label = "Risk-On"
        reasons.append(f"Calm volatility (VIX {vix:.1f})")
    else:
        if vix is not None:
            reasons.append(f"Moderate VIX ({vix:.1f})")

    if spread_10_3m is not None and spread_10_3m < -0.1:
        reasons.append(f"Inverted 10Y-3M curve ({spread_10_3m:+.2f}%)")
    elif hyg_lqd_20d is not None and label != "Risk-Off":
        reasons.append(f"HYG/LQD 20d {hyg_lqd_20d:+.2f}%")

    return {
        "label": label,
        "rationale": " · ".join(reasons) if reasons else "Insufficient macro signals",
    }


def build_macro_dashboard(use_cache: bool = True) -> Dict[str, Any]:
    """Build macro rates, risk regime, 11-sector rotation, and factor spreads."""
    ttl = int(getattr(settings, "macro_cache_ttl", 14400) or 0)
    now_ts = time.time()
    if (
        use_cache
        and ttl > 0
        and _MACRO_CACHE["payload"] is not None
        and (now_ts - float(_MACRO_CACHE["ts"])) < ttl
    ):
        cached = dict(_MACRO_CACHE["payload"])
        cached["cached"] = True
        return cached

    end_dt = date.today() + timedelta(days=1)
    start_dt = date.today() - timedelta(days=400)
    start_s = start_dt.isoformat()
    end_s = end_dt.isoformat()
    year_prefix = f"{date.today().year}"

    def safe_bars(sym: str) -> List[Dict[str, Any]]:
        try:
            return _bar_closes(sym, start_s, end_s)
        except Exception as exc:
            _logger.debug("Macro bar fetch failed for %s: %s", sym, exc)
            return []

    tnx_bars = safe_bars("^TNX")
    irx_bars = safe_bars("^IRX")
    vix_bars = safe_bars("^VIX")
    dxy_bars = safe_bars("DX-Y.NYB")
    wti_bars = safe_bars("CL=F")
    gold_bars = safe_bars("GC=F")
    hyg_bars = safe_bars("HYG")
    lqd_bars = safe_bars("LQD")
    spy_bars = safe_bars("SPY")

    ten_y = (
        round(float(tnx_bars[-1]["close"]), 2)
        if tnx_bars
        else _fetch_fred_latest("DGS10")
    )
    three_m = (
        round(float(irx_bars[-1]["close"]), 2)
        if irx_bars
        else _fetch_fred_latest("DTB3")
    )
    two_y = _fetch_fred_latest("DGS2")
    if two_y is None:
        two_bars = safe_bars("2YY=F")
        if two_bars:
            two_y = round(float(two_bars[-1]["close"]), 2)

    spread_10_2 = (
        round(ten_y - two_y, 2) if ten_y is not None and two_y is not None else None
    )
    spread_10_3m = (
        round(ten_y - three_m, 2) if ten_y is not None and three_m is not None else None
    )
    ref_spread = spread_10_2 if spread_10_2 is not None else spread_10_3m
    if ref_spread is None:
        curve_status = "unknown"
    elif ref_spread < -0.05:
        curve_status = "inverted"
    elif ref_spread < 0.25:
        curve_status = "flat"
    else:
        curve_status = "normal"

    vix_spot = round(float(vix_bars[-1]["close"]), 2) if vix_bars else None
    vix_1y_pct = None
    if vix_bars and vix_spot is not None:
        closes = [float(b["close"]) for b in vix_bars[-252:]]
        below = sum(1 for c in closes if c <= vix_spot)
        vix_1y_pct = round((below / len(closes)) * 100.0, 1)

    hyg_20d = _pct_return(hyg_bars, 20)
    lqd_20d = _pct_return(lqd_bars, 20)
    hyg_lqd_20d = (
        round(hyg_20d - lqd_20d, 2)
        if hyg_20d is not None and lqd_20d is not None
        else None
    )

    spy_1m = _pct_return(spy_bars, 21)
    spy_3m = _pct_return(spy_bars, 63)
    spy_6m = _pct_return(spy_bars, 126)
    spy_ytd = _ytd_return(spy_bars, year_prefix)

    sectors: List[Dict[str, Any]] = []
    for sym, label in SECTOR_ETFS:
        bars = safe_bars(sym)
        r1m = _pct_return(bars, 21)
        r3m = _pct_return(bars, 63)
        r6m = _pct_return(bars, 126)
        rytd = _ytd_return(bars, year_prefix)
        sectors.append(
            {
                "symbol": sym,
                "name": label,
                "price": round(float(bars[-1]["close"]), 2) if bars else None,
                "ret_1m_pct": r1m,
                "ret_3m_pct": r3m,
                "ret_6m_pct": r6m,
                "ret_ytd_pct": rytd,
                "excess_1m_pct": (
                    round(r1m - spy_1m, 2)
                    if r1m is not None and spy_1m is not None
                    else None
                ),
                "excess_3m_pct": (
                    round(r3m - spy_3m, 2)
                    if r3m is not None and spy_3m is not None
                    else None
                ),
                "excess_ytd_pct": (
                    round(rytd - spy_ytd, 2)
                    if rytd is not None and spy_ytd is not None
                    else None
                ),
            }
        )
    sectors.sort(
        key=lambda s: (s["excess_1m_pct"] is not None, s["excess_1m_pct"] or -999.0),
        reverse=True,
    )

    regime_info = _classify_regime(vix_spot, hyg_lqd_20d, spread_10_3m)
    payload: Dict[str, Any] = {
        "as_of": datetime.now().isoformat(timespec="seconds"),
        "cached": False,
        "regime": {
            "label": regime_info["label"],
            "rationale": regime_info["rationale"],
            "vix": vix_spot,
            "vix_1y_pct": vix_1y_pct,
            "hyg_lqd_20d_pct": hyg_lqd_20d,
        },
        "yield_curve": {
            "three_month": three_m,
            "two_year": two_y,
            "ten_year": ten_y,
            "spread_10y_2y": spread_10_2,
            "spread_10y_3m": spread_10_3m,
            "curve_status": curve_status,
            "points": [
                {"tenor": "3M", "yield_pct": three_m},
                {"tenor": "2Y", "yield_pct": two_y},
                {"tenor": "10Y", "yield_pct": ten_y},
            ],
        },
        "commodities_fx": {
            "dxy": round(float(dxy_bars[-1]["close"]), 2) if dxy_bars else None,
            "dxy_1m_pct": _pct_return(dxy_bars, 21),
            "wti": round(float(wti_bars[-1]["close"]), 2) if wti_bars else None,
            "wti_1m_pct": _pct_return(wti_bars, 21),
            "gold": round(float(gold_bars[-1]["close"]), 2) if gold_bars else None,
            "gold_1m_pct": _pct_return(gold_bars, 21),
        },
        "benchmark_spy": {
            "price": round(float(spy_bars[-1]["close"]), 2) if spy_bars else None,
            "ret_1m_pct": spy_1m,
            "ret_3m_pct": spy_3m,
            "ret_6m_pct": spy_6m,
            "ret_ytd_pct": spy_ytd,
        },
        "sectors": sectors,
        "factor_leadership": _compute_factor_leadership(),
    }
    _MACRO_CACHE["ts"] = now_ts
    _MACRO_CACHE["payload"] = payload
    return payload
