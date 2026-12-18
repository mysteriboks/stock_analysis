"""Options & realized/implied volatility analytics for single stocks & ETFs."""

from __future__ import annotations

import logging
import math
from datetime import date
from typing import Any, Dict, List, Optional

from ..symbols import safe_symbol

_logger = logging.getLogger(__name__)


def _clean(val: Any, digits: int = 2) -> Optional[float]:
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return round(f, digits)
    except (TypeError, ValueError):
        return None


def _realized_vol_pct(closes: List[float], window: int) -> Optional[float]:
    if len(closes) < window + 1 or window < 2:
        return None
    sample = closes[-(window + 1) :]
    rets: List[float] = []
    for a, b in zip(sample[:-1], sample[1:]):
        if a > 0 and b > 0:
            rets.append(math.log(b / a))
    if len(rets) < 2:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return round(math.sqrt(var) * math.sqrt(252.0) * 100.0, 2)


def _compute_rv_block(closes: List[float]) -> Dict[str, Any]:
    rv30 = _realized_vol_pct(closes, 30)
    rv60 = _realized_vol_pct(closes, 60)
    rv90 = _realized_vol_pct(closes, 90)
    rv30_pct_rank = None
    if rv30 is not None and len(closes) >= 90:
        rolling = [
            _realized_vol_pct(closes[:idx], 30) for idx in range(31, len(closes) + 1, 5)
        ]
        valid = [r for r in rolling if r is not None]
        if valid:
            below = sum(1 for r in valid if r <= rv30)
            rv30_pct_rank = round((below / len(valid)) * 100.0, 1)
    return {
        "rv_30d_pct": rv30,
        "rv_60d_pct": rv60,
        "rv_90d_pct": rv90,
        "rv_30d_percentile": rv30_pct_rank,
    }


def _mid_price(row: Dict[str, Any]) -> Optional[float]:
    bid = _clean(row.get("bid"), 4)
    ask = _clean(row.get("ask"), 4)
    last = _clean(row.get("lastPrice"), 4)
    if bid is not None and ask is not None and ask > 0 and bid >= 0:
        return round((bid + ask) / 2.0, 4)
    return last if last is not None and last > 0 else None


def _nearest_strike_row(
    rows: List[Dict[str, Any]], target: float
) -> Optional[Dict[str, Any]]:
    valid = [r for r in rows if _clean(r.get("strike"), 4) is not None]
    if not valid:
        return None
    return min(valid, key=lambda r: abs(float(r["strike"]) - target))


def build_options_analytics(
    symbol: str,
    ticker: Optional[Any] = None,
) -> Dict[str, Any]:
    """Compute RV vs. ATM IV, straddle implied move, skew, and option payoffs."""
    sym = safe_symbol(symbol)
    if not sym:
        raise ValueError(f"invalid symbol: {symbol!r}")

    if ticker is None:
        import yfinance as yf

        ticker = yf.Ticker(sym)

    closes: List[float] = []
    spot: Optional[float] = None
    try:
        hist = ticker.history(period="1y", interval="1d")
        if hist is not None and not hist.empty and "Close" in hist.columns:
            closes = [float(x) for x in hist["Close"].dropna().tolist()]
            if closes:
                spot = round(closes[-1], 2)
    except Exception as exc:
        _logger.debug("history lookup failed for %s: %s", sym, exc)

    if spot is None:
        try:
            fi = getattr(ticker, "fast_info", None)
            if fi is not None:
                spot = _clean(fi.get("last_price") or fi.get("lastPrice"), 2)
        except Exception:
            pass

    rv_block = _compute_rv_block(closes)

    try:
        expirations = list(getattr(ticker, "options", None) or [])
    except Exception as exc:
        _logger.debug("options list failed for %s: %s", sym, exc)
        expirations = []

    if not expirations or spot is None or spot <= 0:
        return {
            "symbol": sym,
            "available": False,
            "spot": spot,
            "reason": "No listed options expirations found",
            "realized_vol": rv_block,
            "strike_profile": [],
            "covered_calls": [],
            "protective_puts": [],
        }

    today = date.today()
    exp_with_dte: List[tuple[str, int]] = []
    for exp in expirations:
        try:
            dte = max(1, (date.fromisoformat(exp[:10]) - today).days)
            exp_with_dte.append((exp, dte))
        except ValueError:
            continue
    if not exp_with_dte:
        return {
            "symbol": sym,
            "available": False,
            "spot": spot,
            "reason": "No valid options expiration dates",
            "realized_vol": rv_block,
            "strike_profile": [],
            "covered_calls": [],
            "protective_puts": [],
        }

    near_exp, near_dte = next(
        ((e, d) for e, d in exp_with_dte if d >= 5), exp_with_dte[0]
    )
    monthly_exp, monthly_dte = min(exp_with_dte, key=lambda ed: abs(ed[1] - 35))

    def _read_chain(exp_str: str) -> tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        chain = ticker.option_chain(exp_str)
        calls_df = getattr(chain, "calls", None)
        puts_df = getattr(chain, "puts", None)
        calls = (
            calls_df.to_dict("records")
            if calls_df is not None and not calls_df.empty
            else []
        )
        puts = (
            puts_df.to_dict("records")
            if puts_df is not None and not puts_df.empty
            else []
        )
        return calls, puts

    near_calls, near_puts = _read_chain(near_exp)
    if monthly_exp == near_exp:
        m_calls, m_puts = near_calls, near_puts
    else:
        m_calls, m_puts = _read_chain(monthly_exp)

    if not near_calls and not near_puts:
        return {
            "symbol": sym,
            "available": False,
            "spot": spot,
            "reason": f"Empty options chain for {near_exp}",
            "realized_vol": rv_block,
            "strike_profile": [],
            "covered_calls": [],
            "protective_puts": [],
        }

    atm_call = _nearest_strike_row(near_calls, spot)
    atm_put = _nearest_strike_row(near_puts, spot)
    call_iv = _clean((atm_call or {}).get("impliedVolatility"), 4)
    put_iv = _clean((atm_put or {}).get("impliedVolatility"), 4)
    ivs = [v * 100.0 for v in (call_iv, put_iv) if v is not None and v > 0]
    atm_iv_pct = round(sum(ivs) / len(ivs), 2) if ivs else None
    rv30 = rv_block.get("rv_30d_pct")
    iv_rv_ratio = (
        round(atm_iv_pct / rv30, 2)
        if atm_iv_pct is not None and rv30 is not None and rv30 > 0
        else None
    )

    c_mid = _mid_price(atm_call or {})
    p_mid = _mid_price(atm_put or {})
    straddle_move_pct = (
        round(((c_mid + p_mid) / spot) * 100.0, 2)
        if c_mid is not None and p_mid is not None
        else None
    )

    call_vol = sum(int(_clean(r.get("volume"), 0) or 0) for r in near_calls)
    put_vol = sum(int(_clean(r.get("volume"), 0) or 0) for r in near_puts)
    call_oi = sum(int(_clean(r.get("openInterest"), 0) or 0) for r in near_calls)
    put_oi = sum(int(_clean(r.get("openInterest"), 0) or 0) for r in near_puts)

    by_strike: Dict[float, Dict[str, Any]] = {}
    for side_rows, prefix in ((near_calls, "call"), (near_puts, "put")):
        for r in side_rows:
            k = _clean(r.get("strike"), 2)
            if k is None:
                continue
            slot = by_strike.setdefault(
                k,
                {
                    "strike": k,
                    "call_oi": 0,
                    "put_oi": 0,
                    "call_vol": 0,
                    "put_vol": 0,
                    "call_iv_pct": None,
                    "put_iv_pct": None,
                },
            )
            slot[f"{prefix}_oi"] = int(_clean(r.get("openInterest"), 0) or 0)
            slot[f"{prefix}_vol"] = int(_clean(r.get("volume"), 0) or 0)
            iv_raw = _clean(r.get("impliedVolatility"), 4)
            if iv_raw is not None and iv_raw > 0:
                slot[f"{prefix}_iv_pct"] = round(iv_raw * 100.0, 1)

    sorted_strikes = sorted(by_strike.keys(), key=lambda k: abs(k - spot))[:13]
    strike_profile = [by_strike[k] for k in sorted(sorted_strikes)]

    covered_calls: List[Dict[str, Any]] = []
    for label, mult in (("ATM", 1.0), ("+5% OTM", 1.05), ("+10% OTM", 1.10)):
        row = _nearest_strike_row(m_calls, spot * mult)
        if not row:
            continue
        k = float(row["strike"])
        prem = _mid_price(row) or _clean(row.get("bid"), 4) or 0.0
        yld = (prem / spot) * 100.0
        ann_yld = yld * (365.0 / max(monthly_dte, 1))
        max_up = (((k - spot) + prem) / spot) * 100.0
        covered_calls.append(
            {
                "label": label,
                "expiration": monthly_exp,
                "dte": monthly_dte,
                "strike": round(k, 2),
                "bid": _clean(row.get("bid"), 2),
                "mid": round(prem, 2),
                "premium_yield_pct": round(yld, 2),
                "annualized_yield_pct": round(ann_yld, 1),
                "max_upside_pct": round(max_up, 2),
                "breakeven": round(spot - prem, 2),
            }
        )

    protective_puts: List[Dict[str, Any]] = []
    for label, mult in (("-5% OTM", 0.95), ("-10% OTM", 0.90)):
        row = _nearest_strike_row(m_puts, spot * mult)
        if not row:
            continue
        k = float(row["strike"])
        prem = _mid_price(row) or _clean(row.get("ask"), 4) or 0.0
        cost_pct = (prem / spot) * 100.0
        max_loss_pct = (((k - spot) - prem) / spot) * 100.0
        protective_puts.append(
            {
                "label": label,
                "expiration": monthly_exp,
                "dte": monthly_dte,
                "strike": round(k, 2),
                "ask": _clean(row.get("ask"), 2),
                "mid": round(prem, 2),
                "cost_pct": round(cost_pct, 2),
                "max_loss_pct": round(max_loss_pct, 2),
                "breakeven": round(spot + prem, 2),
            }
        )

    return {
        "symbol": sym,
        "available": True,
        "spot": spot,
        "near_expiration": near_exp,
        "near_dte": near_dte,
        "monthly_expiration": monthly_exp,
        "monthly_dte": monthly_dte,
        "expirations": expirations[:10],
        "atm_iv_pct": atm_iv_pct,
        "iv_rv_ratio": iv_rv_ratio,
        "straddle_implied_move_pct": straddle_move_pct,
        "put_call_volume_ratio": (
            round(put_vol / call_vol, 2) if call_vol > 0 else None
        ),
        "put_call_oi_ratio": (round(put_oi / call_oi, 2) if call_oi > 0 else None),
        "total_call_oi": call_oi,
        "total_put_oi": put_oi,
        "realized_vol": rv_block,
        "strike_profile": strike_profile,
        "covered_calls": covered_calls,
        "protective_puts": protective_puts,
    }
