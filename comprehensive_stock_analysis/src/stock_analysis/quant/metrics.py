"""Metric registry and vectorized snapshot metric calculator."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

import numpy as np
import pandas as pd
import yaml

from ..tools._indicators import _last, atr, roc, rsi, sma
from .forensics import (
    _is_financial_sic,
    altman_z_score,
    beneish_m_score,
    piotroski_f_score,
)

_DEFAULT_METRICS_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "metrics.yaml"
)


@dataclass(frozen=True)
class MetricDef:
    """Metadata for a single metric in ``config/metrics.yaml``."""

    id: str
    label: str
    category: str
    unit: str
    direction: str
    scorable: bool
    formula: str
    inapplicable_sics: List[str]


def load_metric_registry(path: Optional[Path] = None) -> List[MetricDef]:
    """Load the metric registry from ``config/metrics.yaml``."""
    target = path or _DEFAULT_METRICS_PATH
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    out: List[MetricDef] = []
    for item in raw.get("metrics") or []:
        out.append(
            MetricDef(
                id=str(item["id"]),
                label=str(item["label"]),
                category=str(item["category"]),
                unit=str(item.get("unit") or ""),
                direction=str(item.get("direction") or "neutral"),
                scorable=bool(item.get("scorable", False)),
                formula=str(item.get("formula") or ""),
                inapplicable_sics=list(item.get("inapplicable_sics") or []),
            )
        )
    return out


def _sdiv(num: Optional[float], den: Optional[float]) -> float:
    if num is None or den is None or np.isnan(num) or np.isnan(den) or den == 0:
        return math.nan
    return float(num) / float(den)


def _growth(curr: Optional[float], prev: Optional[float]) -> float:
    if curr is None or prev is None or np.isnan(curr) or np.isnan(prev) or prev == 0:
        return math.nan
    return (float(curr) - float(prev)) / abs(float(prev))


def _trailing_return(series: pd.Series, offset: int) -> float:
    if len(series) <= offset:
        return math.nan
    end_val = float(series.iloc[-1])
    start_val = float(series.iloc[-1 - offset])
    if start_val <= 0:
        return math.nan
    return (end_val / start_val) - 1.0


def _compute_price_metrics(
    p_df: pd.DataFrame,
    corp_df: Optional[pd.DataFrame],
    as_of_date: date,
) -> Dict[str, Any]:
    if p_df.empty:
        return {"price_as_of": None}

    p = p_df[p_df["date"] <= as_of_date].sort_values("date")
    if p.empty:
        return {"price_as_of": None}

    close = p["close"].astype(float).reset_index(drop=True)
    adj = p["adj_close"].astype(float).reset_index(drop=True)
    high = (
        p["high"].fillna(p["close"]).astype(float).reset_index(drop=True)
        if "high" in p.columns
        else close
    )
    low = (
        p["low"].fillna(p["close"]).astype(float).reset_index(drop=True)
        if "low" in p.columns
        else close
    )
    vol = (
        p["volume"].fillna(0).astype(float).reset_index(drop=True)
        if "volume" in p.columns
        else pd.Series([0.0] * len(close))
    )

    last_close = float(close.iloc[-1])
    last_adj = float(adj.iloc[-1])
    price_as_of = p["date"].iloc[-1]

    rets = adj.pct_change().dropna()
    vol_20d = (
        float(rets.tail(20).std() * math.sqrt(252)) if len(rets) >= 10 else math.nan
    )
    vol_60d = (
        float(rets.tail(60).std() * math.sqrt(252)) if len(rets) >= 20 else math.nan
    )
    vol_1y = (
        float(rets.tail(252).std() * math.sqrt(252)) if len(rets) >= 60 else math.nan
    )

    ret_12m = _trailing_return(adj, 252)
    mom_12_1 = (
        (float(adj.iloc[-22]) / float(adj.iloc[-253])) - 1.0
        if len(adj) > 252 and float(adj.iloc[-253]) > 0
        else math.nan
    )

    w52_high = float(high.tail(252).max())
    w52_low = float(low.tail(252).min())
    adj_1y = adj.tail(252)
    roll_peak = adj_1y.cummax()
    max_dd_1y = (
        float(((adj_1y / roll_peak) - 1.0).min()) if not adj_1y.empty else math.nan
    )

    sma20 = _last(sma(close, 20))
    sma50 = _last(sma(close, 50))
    sma200 = _last(sma(close, 200))
    rsi14 = _last(rsi(close, 14))
    atr14 = _last(atr(high, low, close, 14))
    roc20 = _last(roc(close, 20))

    avg_vol_20 = float(vol.tail(20).mean()) if len(vol) >= 1 else math.nan
    dollar_vol_20 = (
        float((close.tail(20) * vol.tail(20)).median()) if len(vol) >= 1 else math.nan
    )
    vol_ratio = _sdiv(float(vol.iloc[-1]), avg_vol_20)

    dps_ttm = 0.0
    if corp_df is not None and not corp_df.empty:
        cutoff = as_of_date - timedelta(days=365)
        divs = corp_df[
            (corp_df["type"] == "dividend")
            & (corp_df["date"] > cutoff)
            & (corp_df["date"] <= as_of_date)
        ]
        if not divs.empty:
            dps_ttm = float(divs["value"].astype(float).sum())

    return {
        "price_as_of": price_as_of,
        "close_price": last_close,
        "adj_close_price": last_adj,
        "return_1w": _trailing_return(adj, 5),
        "return_1m": _trailing_return(adj, 21),
        "return_3m": _trailing_return(adj, 63),
        "return_6m": _trailing_return(adj, 126),
        "return_12m": ret_12m,
        "momentum_12m_1m": mom_12_1,
        "high_52w": w52_high,
        "low_52w": w52_low,
        "dist_from_52w_high": (
            _sdiv(last_close, w52_high) - 1.0 if w52_high > 0 else math.nan
        ),
        "dist_from_52w_low": (
            _sdiv(last_close, w52_low) - 1.0 if w52_low > 0 else math.nan
        ),
        "volatility_20d": vol_20d,
        "volatility_60d": vol_60d,
        "volatility_1y": vol_1y,
        "sharpe_1y": _sdiv(ret_12m, vol_1y),
        "max_drawdown_1y": max_dd_1y,
        "rsi_14": float(rsi14) if rsi14 is not None else math.nan,
        "price_vs_sma_20": (_sdiv(last_close, sma20) - 1.0 if sma20 else math.nan),
        "price_vs_sma_50": (_sdiv(last_close, sma50) - 1.0 if sma50 else math.nan),
        "price_vs_sma_200": (_sdiv(last_close, sma200) - 1.0 if sma200 else math.nan),
        "atr_pct_14": _sdiv(atr14, last_close),
        "roc_20": float(roc20) if roc20 is not None else math.nan,
        "avg_volume_20d": avg_vol_20,
        "median_dollar_volume_20d": dollar_vol_20,
        "dollar_volume_ratio": vol_ratio,
        "dividends_per_share_ttm": dps_ttm,
        "dividend_yield": _sdiv(dps_ttm, last_close),
    }


def _compute_fundamental_metrics(
    curr: Mapping[str, float],
    prev: Mapping[str, float],
    close_price: Optional[float],
    sic: Optional[str],
) -> Dict[str, Any]:
    rev = curr.get("revenue")
    cor = curr.get("cost_of_revenue")
    gp = curr.get("gross_profit")
    if gp is None and rev is not None and cor is not None:
        gp = rev - cor
    op_inc = curr.get("operating_income")
    ebit = curr.get("ebit", op_inc)
    da = curr.get("depreciation_amortization")
    ebitda = (ebit + da) if (ebit is not None and da is not None) else math.nan
    ni = curr.get("net_income")
    cfo = curr.get("operating_cash_flow")
    raw_capex = curr.get("capex")
    capex = abs(raw_capex) if raw_capex is not None else None
    fcf = (cfo - capex) if (cfo is not None and capex is not None) else math.nan

    ta = curr.get("total_assets")
    tl = curr.get("total_liabilities")
    ca = curr.get("current_assets")
    cl = curr.get("current_liabilities")
    inv = curr.get("inventory")
    ar = curr.get("accounts_receivable")
    ppe = curr.get("ppe_net")
    gw = curr.get("goodwill", 0.0)
    intang = curr.get("intangibles", 0.0)
    equity = curr.get("stockholders_equity")
    shares = curr.get("shares_outstanding")
    cash = curr.get("cash_and_equivalents", 0.0) + curr.get(
        "short_term_investments", 0.0
    )
    has_cash = "cash_and_equivalents" in curr or "short_term_investments" in curr
    cash_val = cash if has_cash else math.nan
    st_debt = curr.get("short_term_debt", 0.0)
    lt_debt = curr.get("long_term_debt", 0.0)
    has_debt = "short_term_debt" in curr or "long_term_debt" in curr
    total_debt = (st_debt + lt_debt) if has_debt else math.nan
    net_debt = (
        total_debt - cash_val
        if (not np.isnan(total_debt) and not np.isnan(cash_val))
        else math.nan
    )
    tbv = equity - gw - intang if equity is not None else math.nan

    mkt_cap = (
        float(close_price) * float(shares)
        if (
            close_price is not None
            and not np.isnan(close_price)
            and shares is not None
            and shares > 0
        )
        else math.nan
    )
    ev = (
        mkt_cap + net_debt
        if (not np.isnan(mkt_cap) and not np.isnan(net_debt))
        else mkt_cap
    )

    divs_paid = abs(curr["dividends_paid"]) if "dividends_paid" in curr else math.nan
    buybacks = (
        abs(curr["share_repurchases"]) if "share_repurchases" in curr else math.nan
    )
    total_cash_ret = (
        (0.0 if np.isnan(divs_paid) else divs_paid)
        + (0.0 if np.isnan(buybacks) else buybacks)
        if (not np.isnan(divs_paid) or not np.isnan(buybacks))
        else math.nan
    )

    # Prior period helpers for growth & margin deltas
    p_rev = prev.get("revenue")
    p_cor = prev.get("cost_of_revenue")
    p_gp = prev.get("gross_profit")
    if p_gp is None and p_rev is not None and p_cor is not None:
        p_gp = p_rev - p_cor
    p_op = prev.get("operating_income")
    p_ni = prev.get("net_income")
    p_cfo = prev.get("operating_cash_flow")
    p_capex = abs(prev["capex"]) if "capex" in prev else None
    p_fcf = (
        (p_cfo - p_capex) if (p_cfo is not None and p_capex is not None) else math.nan
    )
    p_ta = prev.get("total_assets")
    p_eq = prev.get("stockholders_equity")

    pretax = curr.get("pretax_income")
    tax = curr.get("income_tax")
    eff_tax = (
        min(max(tax / pretax, 0.0), 0.5)
        if (pretax is not None and tax is not None and pretax > 0)
        else 0.21
    )
    nopat = ebit * (1.0 - eff_tax) if ebit is not None else math.nan
    invested_cap = (
        (0.0 if np.isnan(total_debt) else total_debt)
        + (equity or 0.0)
        - (0.0 if np.isnan(cash_val) else cash_val)
        if equity is not None
        else math.nan
    )

    gm = _sdiv(gp, rev)
    p_gm = _sdiv(p_gp, p_rev)
    om = _sdiv(op_inc, rev)
    p_om = _sdiv(p_op, p_rev)
    roa_v = _sdiv(ni, ta)
    p_roa_v = _sdiv(p_ni, p_ta)
    pe = _sdiv(mkt_cap, ni) if (ni is not None and ni > 0) else math.nan
    eps_g = _growth(curr.get("eps_diluted"), prev.get("eps_diluted"))

    interest_exp = (
        abs(curr["interest_expense"]) if "interest_expense" in curr else math.nan
    )
    wc = (ca - cl) if (ca is not None and cl is not None) else math.nan

    is_fin = _is_financial_sic(sic)

    out: Dict[str, Any] = {
        # Line items
        "revenue_ttm": rev if rev is not None else math.nan,
        "cost_of_revenue_ttm": cor if cor is not None else math.nan,
        "gross_profit_ttm": gp if gp is not None else math.nan,
        "operating_income_ttm": op_inc if op_inc is not None else math.nan,
        "ebit_ttm": ebit if ebit is not None else math.nan,
        "ebitda_ttm": ebitda,
        "net_income_ttm": ni if ni is not None else math.nan,
        "operating_cash_flow_ttm": cfo if cfo is not None else math.nan,
        "capex_ttm": capex if capex is not None else math.nan,
        "free_cash_flow_ttm": fcf,
        "total_assets": ta if ta is not None else math.nan,
        "total_liabilities": tl if tl is not None else math.nan,
        "total_debt": total_debt,
        "net_debt": net_debt,
        "cash_and_short_term_investments": cash_val,
        "stockholders_equity": equity if equity is not None else math.nan,
        "shares_outstanding": shares if shares is not None else math.nan,
        "tangible_book_value": tbv,
        "market_cap": mkt_cap,
        "enterprise_value": ev,
        # Valuation
        "pe_ratio": pe,
        "earnings_yield": _sdiv(ni, mkt_cap),
        "pb_ratio": (
            _sdiv(mkt_cap, equity) if (equity is not None and equity > 0) else math.nan
        ),
        "ps_ratio": _sdiv(mkt_cap, rev) if (rev is not None and rev > 0) else math.nan,
        "pcf_ratio": _sdiv(mkt_cap, cfo) if (cfo is not None and cfo > 0) else math.nan,
        "pfcf_ratio": (
            _sdiv(mkt_cap, fcf) if (not np.isnan(fcf) and fcf > 0) else math.nan
        ),
        "fcf_yield": _sdiv(fcf, mkt_cap),
        "ev_to_ebitda": (
            _sdiv(ev, ebitda)
            if (not is_fin and not np.isnan(ebitda) and ebitda > 0)
            else math.nan
        ),
        "ev_to_ebit": (
            _sdiv(ev, ebit)
            if (not is_fin and ebit is not None and ebit > 0)
            else math.nan
        ),
        "ebit_ev_yield": _sdiv(ebit, ev) if not is_fin else math.nan,
        "ev_to_sales": (
            _sdiv(ev, rev) if (not is_fin and rev is not None and rev > 0) else math.nan
        ),
        "ev_to_fcf": (
            _sdiv(ev, fcf)
            if (not is_fin and not np.isnan(fcf) and fcf > 0)
            else math.nan
        ),
        "peg_ratio": (
            _sdiv(pe, eps_g * 100.0)
            if (not np.isnan(pe) and not np.isnan(eps_g) and eps_g > 0)
            else math.nan
        ),
        "price_to_tangible_book": (
            _sdiv(mkt_cap, tbv) if (not np.isnan(tbv) and tbv > 0) else math.nan
        ),
        "shareholder_yield": _sdiv(total_cash_ret, mkt_cap),
        # Profitability
        "gross_margin": gm if not is_fin else math.nan,
        "operating_margin": om,
        "ebitda_margin": _sdiv(ebitda, rev) if not is_fin else math.nan,
        "net_margin": _sdiv(ni, rev),
        "fcf_margin": _sdiv(fcf, rev),
        "roa": roa_v,
        "roe": _sdiv(ni, equity) if (equity is not None and equity > 0) else math.nan,
        "roic": (
            _sdiv(nopat, invested_cap)
            if (not is_fin and not np.isnan(invested_cap) and invested_cap > 0)
            else math.nan
        ),
        "roce": (
            _sdiv(ebit, (ta - cl) if (ta is not None and cl is not None) else math.nan)
            if not is_fin
            else math.nan
        ),
        "asset_turnover": _sdiv(rev, ta) if not is_fin else math.nan,
        "fixed_asset_turnover": _sdiv(rev, ppe) if not is_fin else math.nan,
        "inventory_turnover": _sdiv(cor, inv) if not is_fin else math.nan,
        "receivables_turnover": _sdiv(rev, ar) if not is_fin else math.nan,
        "cfo_to_net_income": (
            _sdiv(cfo, ni) if (ni is not None and ni > 0) else math.nan
        ),
        # Growth
        "revenue_growth_1y": _growth(rev, p_rev),
        "gross_profit_growth_1y": _growth(gp, p_gp) if not is_fin else math.nan,
        "operating_income_growth_1y": _growth(op_inc, p_op),
        "net_income_growth_1y": _growth(ni, p_ni),
        "eps_growth_1y": eps_g,
        "fcf_growth_1y": _growth(fcf, p_fcf),
        "cfo_growth_1y": _growth(cfo, p_cfo),
        "asset_growth_1y": _growth(ta, p_ta),
        "equity_growth_1y": _growth(equity, p_eq),
        "gross_margin_change_1y": (
            (gm - p_gm)
            if (not is_fin and not np.isnan(gm) and not np.isnan(p_gm))
            else math.nan
        ),
        "operating_margin_change_1y": (
            (om - p_om) if (not np.isnan(om) and not np.isnan(p_om)) else math.nan
        ),
        "roa_change_1y": (
            (roa_v - p_roa_v)
            if (not np.isnan(roa_v) and not np.isnan(p_roa_v))
            else math.nan
        ),
        # Financial Health
        "debt_to_equity": (
            _sdiv(total_debt, equity)
            if (equity is not None and equity > 0)
            else math.nan
        ),
        "debt_to_assets": _sdiv(total_debt, ta),
        "net_debt_to_ebitda": (
            _sdiv(net_debt, ebitda)
            if (not is_fin and not np.isnan(ebitda) and ebitda > 0)
            else math.nan
        ),
        "long_term_debt_to_assets": _sdiv(curr.get("long_term_debt"), ta),
        "current_ratio": _sdiv(ca, cl) if not is_fin else math.nan,
        "quick_ratio": (
            _sdiv(ca - inv, cl)
            if (not is_fin and ca is not None and inv is not None)
            else math.nan
        ),
        "cash_ratio": _sdiv(cash_val, cl) if not is_fin else math.nan,
        "interest_coverage": _sdiv(ebit, interest_exp) if not is_fin else math.nan,
        "working_capital_to_assets": _sdiv(wc, ta) if not is_fin else math.nan,
        "equity_to_assets": _sdiv(equity, ta),
        "cash_to_assets": _sdiv(cash_val, ta),
        "accruals_ratio": (
            _sdiv(ni - cfo, ta) if (ni is not None and cfo is not None) else math.nan
        ),
        "capex_to_revenue": _sdiv(capex, rev) if not is_fin else math.nan,
        "capex_to_cfo": _sdiv(capex, cfo),
        # Cash return / payout
        "dividend_payout_ratio": (
            _sdiv(divs_paid, ni) if (ni is not None and ni > 0) else math.nan
        ),
        "fcf_payout_ratio": (
            _sdiv(divs_paid, fcf) if (not np.isnan(fcf) and fcf > 0) else math.nan
        ),
        "buyback_yield": _sdiv(buybacks, mkt_cap),
        "total_cash_returned": total_cash_ret,
    }
    return out


def compute_metrics(
    universe_df: pd.DataFrame,
    prices_df: pd.DataFrame,
    fundamentals_by_cik: Mapping[str, Mapping[str, Any]],
    *,
    corp_actions_df: Optional[pd.DataFrame] = None,
    as_of_date: Optional[date] = None,
) -> pd.DataFrame:
    """Compute all metrics and forensic scores for *universe_df*."""
    run_date = as_of_date or date.today()
    registry = load_metric_registry()
    metric_ids = [m.id for m in registry]

    prices_by_id: Dict[str, pd.DataFrame] = {}
    if not prices_df.empty:
        for sec_id, grp in prices_df.groupby("security_id"):
            prices_by_id[str(sec_id)] = grp

    corp_by_id: Dict[str, pd.DataFrame] = {}
    if corp_actions_df is not None and not corp_actions_df.empty:
        for sec_id, grp in corp_actions_df.groupby("security_id"):
            corp_by_id[str(sec_id)] = grp

    rows: List[Dict[str, Any]] = []
    for urow in universe_df.to_dict(orient="records"):
        sec_id = str(urow["security_id"])
        cik = str(urow["cik"])
        sic = urow.get("sic")

        p_metrics = _compute_price_metrics(
            prices_by_id.get(sec_id, pd.DataFrame()),
            corp_by_id.get(sec_id),
            run_date,
        )
        ttm_bundle = fundamentals_by_cik.get(cik) or {}
        curr = ttm_bundle.get("current") or {}
        prev = ttm_bundle.get("prior") or {}
        latest_filing_date = ttm_bundle.get("latest_filing_date")

        close_px = p_metrics.get("close_price")
        f_metrics = _compute_fundamental_metrics(curr, prev, close_px, sic)

        # Normalize NaN -> float64 consistently across all registry columns.
        combined: Dict[str, Any] = {
            "security_id": sec_id,
            "ticker": str(urow["ticker"]),
            "cik": cik,
            "name": str(urow["name"]),
            "exchange": str(urow["exchange"]),
            "indices": urow.get("indices"),
            "sic": sic,
            "asset_type": str(urow.get("asset_type") or "equity"),
            "price_as_of": p_metrics.get("price_as_of"),
            "latest_filing_date": latest_filing_date,
        }
        merged_vals = {**f_metrics, **p_metrics}
        for mid in metric_ids:
            val = merged_vals.get(mid, math.nan)
            combined[mid] = float(val) if val is not None else math.nan

        mkt_cap_val = combined.get("market_cap")
        mkt_cap_clean = (
            float(mkt_cap_val)
            if (mkt_cap_val is not None and not np.isnan(mkt_cap_val))
            else None
        )
        f_res = piotroski_f_score(curr, prev)
        z_res = altman_z_score(curr, mkt_cap_clean, sic)
        m_res = beneish_m_score(curr, prev, sic)

        combined["piotroski_f"] = int(f_res.value) if f_res.value is not None else None
        combined["altman_z"] = z_res.value
        combined["beneish_m"] = m_res.value
        combined["forensics_json"] = json.dumps(
            {
                "piotroski": f_res.to_dict(),
                "altman": z_res.to_dict(),
                "beneish": m_res.to_dict(),
            }
        )
        rows.append(combined)

    return pd.DataFrame(rows)
