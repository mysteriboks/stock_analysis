"""Grade recorded recommendations against realized & SPY-excess forward returns.

Preserves backward compatibility for 30/60/90d directional grading while adding
180/365d horizons, SPY benchmark excess returns, rating breakdown, and
confidence-calibration buckets (Phase H.4). Pure functions; DB access lives in routes.
"""

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from ..symbols import safe_symbol
from ..tools.providers import ROUTER

HORIZONS_DAYS = (30, 60, 90)
EXTENDED_HORIZONS = (30, 60, 90, 180, 365)
# A hold is "correct" when the price stayed within ±HOLD_BAND of the rec price.
HOLD_BAND_PCT = 10.0
_FETCH_BUFFER_DAYS = 14  # slack beyond the longest horizon for market holidays


def _parse_ts(recorded_at: Optional[str]) -> Optional[date]:
    """Parse an ISO timestamp; tolerate naive backfill mtimes."""
    if not recorded_at:
        return None
    try:
        return datetime.fromisoformat(recorded_at).date()
    except (ValueError, TypeError):
        return None


def _close_on_or_after(bars: List[Dict[str, Any]], start: date) -> Optional[float]:
    """First close on/after `start` — the market's answer at that horizon."""
    for b in bars:
        try:
            d = date.fromisoformat(str(b.get("date", ""))[:10])
        except ValueError:
            continue
        if d >= start and b.get("close") is not None:
            return float(b["close"])
    return None


def _rating_bucket(recommendation: Optional[str]) -> Optional[str]:
    if not recommendation:
        return None
    rec = recommendation.lower()
    if "buy" in rec or "outperform" in rec:
        return "Buy"
    if "sell" in rec or "underperform" in rec:
        return "Sell"
    if "hold" in rec:
        return "Hold"
    return None


def grade_direction(
    recommendation: Optional[str], ret_pct: Optional[float]
) -> Optional[str]:
    """'correct' | 'wrong' | None (ungradeable — no call or no price data)."""
    if recommendation is None or ret_pct is None:
        return None
    bucket = _rating_bucket(recommendation)
    if bucket == "Buy":
        return "correct" if ret_pct > 0 else "wrong"
    if bucket == "Sell":
        return "correct" if ret_pct < 0 else "wrong"
    if bucket == "Hold":
        return "correct" if abs(ret_pct) <= HOLD_BAND_PCT else "wrong"
    return None


def _avg(vals: List[float]) -> Optional[float]:
    return round(sum(vals) / len(vals), 2) if vals else None


def build_scorecard(records: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute graded outcomes and post-mortem attribution across rec_history."""
    by_symbol: Dict[str, List[Dict[str, Any]]] = {}
    all_dates: List[date] = []
    for r in records:
        sym = safe_symbol(r.get("symbol") or "")
        if sym:
            by_symbol.setdefault(sym, []).append(r)
            dt = _parse_ts(r.get("recorded_at"))
            if dt:
                all_dates.append(dt)

    today = date.today()
    spy_bars: List[Dict[str, Any]] = []
    if all_dates:
        spy_fetched = ROUTER.get_daily_bars(
            "SPY",
            min(all_dates).isoformat(),
            (today + timedelta(days=_FETCH_BUFFER_DAYS)).isoformat(),
        )
        if spy_fetched and "error" not in spy_fetched:
            spy_bars = spy_fetched.get("bars") or []

    items: List[Dict[str, Any]] = []
    for sym, recs in sorted(by_symbol.items()):
        earliest = min(
            (d for d in (_parse_ts(r.get("recorded_at")) for r in recs) if d),
            default=None,
        )
        bars: List[Dict[str, Any]] = []
        if earliest:
            fetched = ROUTER.get_daily_bars(
                sym,
                earliest.isoformat(),
                (today + timedelta(days=_FETCH_BUFFER_DAYS)).isoformat(),
            )
            if fetched and "error" not in fetched:
                bars = fetched.get("bars") or []

        for r in recs:
            rec_date = _parse_ts(r.get("recorded_at"))
            entry: Dict[str, Any] = {
                "symbol": sym,
                "recorded_at": r.get("recorded_at"),
                "recommendation": r.get("recommendation"),
                "confidence": r.get("confidence"),
                "price_at_rec": r.get("price_at_rec"),
                "returns": {},
                "excess_returns": {},
                "grade": None,
            }
            if rec_date is None or not bars:
                items.append(entry)
                continue
            base = r.get("price_at_rec") or _close_on_or_after(bars, rec_date)
            spy_base = _close_on_or_after(spy_bars, rec_date) if spy_bars else None
            returns: Dict[str, Optional[float]] = {}
            excess_returns: Dict[str, Optional[float]] = {}
            latest_ret: Optional[float] = None
            for h in EXTENDED_HORIZONS:
                target_dt = rec_date + timedelta(days=h)
                px = _close_on_or_after(bars, target_dt)
                val = round((px - base) / base * 100, 2) if (base and px) else None
                returns[str(h)] = val
                spy_px = _close_on_or_after(spy_bars, target_dt) if spy_bars else None
                if val is not None and spy_base and spy_px:
                    spy_ret = (spy_px - spy_base) / spy_base * 100
                    excess_returns[str(h)] = round(val - spy_ret, 2)
                else:
                    excess_returns[str(h)] = None
                if h == HORIZONS_DAYS[-1]:
                    latest_ret = val
            entry["returns"] = returns
            entry["excess_returns"] = excess_returns
            entry["grade"] = grade_direction(r.get("recommendation"), latest_ret)
            items.append(entry)

    graded = [i for i in items if i["grade"]]
    correct = sum(1 for i in graded if i["grade"] == "correct")
    ex_90 = [
        i["excess_returns"]["90"]
        for i in items
        if isinstance(i.get("excess_returns", {}).get("90"), (int, float))
    ]

    by_horizon: List[Dict[str, Any]] = []
    for h in EXTENDED_HORIZONS:
        hk = str(h)
        rets: List[float] = []
        exs: List[float] = []
        h_graded = 0
        h_correct = 0
        for it in items:
            rv = it["returns"].get(hk)
            if isinstance(rv, (int, float)):
                rets.append(float(rv))
                g = grade_direction(it.get("recommendation"), float(rv))
                if g:
                    h_graded += 1
                    if g == "correct":
                        h_correct += 1
            ev = it["excess_returns"].get(hk)
            if isinstance(ev, (int, float)):
                exs.append(float(ev))
        by_horizon.append(
            {
                "horizon_days": h,
                "count": len(rets),
                "accuracy_pct": (
                    round(h_correct / h_graded * 100, 1) if h_graded else None
                ),
                "avg_return_pct": _avg(rets),
                "avg_excess_pct": _avg(exs),
            }
        )

    by_rating: List[Dict[str, Any]] = []
    for label in ("Buy", "Hold", "Sell"):
        bucket_items = [
            i for i in items if _rating_bucket(i.get("recommendation")) == label
        ]
        b_graded = [i for i in bucket_items if i["grade"]]
        b_correct = sum(1 for i in b_graded if i["grade"] == "correct")
        b_ex90 = [
            float(i["excess_returns"]["90"])
            for i in bucket_items
            if isinstance(i["excess_returns"].get("90"), (int, float))
        ]
        by_rating.append(
            {
                "rating": label,
                "total": len(bucket_items),
                "graded": len(b_graded),
                "correct": b_correct,
                "accuracy_pct": (
                    round(b_correct / len(b_graded) * 100, 1) if b_graded else None
                ),
                "avg_excess_90d_pct": _avg(b_ex90),
            }
        )

    cal_defs = [
        ("50–60%", 0.5, 0.6, 55.0),
        ("60–70%", 0.6, 0.7, 65.0),
        ("70–80%", 0.7, 0.8, 75.0),
        ("80–100%", 0.8, 1.01, 90.0),
    ]
    calibration_buckets: List[Dict[str, Any]] = []
    for label, lo, hi, mid in cal_defs:
        matches = []
        for it in graded:
            c = it.get("confidence")
            if isinstance(c, (int, float)):
                cn = float(c) / 100.0 if float(c) > 1.0 else float(c)
                if lo <= cn < hi:
                    matches.append(it)
        c_ok = sum(1 for m in matches if m["grade"] == "correct")
        calibration_buckets.append(
            {
                "bucket": label,
                "predicted_mid_pct": mid,
                "count": len(matches),
                "actual_accuracy_pct": (
                    round(c_ok / len(matches) * 100, 1) if matches else None
                ),
            }
        )

    return {
        "items": items,
        "summary": {
            "total": len(items),
            "graded": len(graded),
            "correct": correct,
            "accuracy_pct": round(correct / len(graded) * 100, 1) if graded else None,
            "avg_excess_90d_pct": _avg([float(x) for x in ex_90]),
        },
        "attribution": {
            "by_horizon": by_horizon,
            "by_rating": by_rating,
            "calibration_buckets": calibration_buckets,
        },
    }
