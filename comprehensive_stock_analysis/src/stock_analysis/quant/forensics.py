"""Auditable forensic & accounting quality scores (Piotroski F, Altman Z, Beneish M)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Mapping, Optional


@dataclass(frozen=True)
class ForensicResult:
    """Structured result for a forensic score with component breakdown."""

    value: Optional[float]
    components: Dict[str, Any] = field(default_factory=dict)
    inputs: Dict[str, Optional[float]] = field(default_factory=dict)
    reason_if_none: Optional[str] = None
    flag: Optional[bool] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "value": self.value,
            "components": self.components,
            "inputs": self.inputs,
            "reason_if_none": self.reason_if_none,
            "flag": self.flag,
        }


def _sic_int(sic: Optional[str]) -> Optional[int]:
    if not sic:
        return None
    digits = "".join(ch for ch in str(sic) if ch.isdigit())
    if not digits:
        return None
    return int(digits)


def _is_financial_sic(sic: Optional[str]) -> bool:
    code = _sic_int(sic)
    return code is not None and 6000 <= code <= 6999


def _is_utility_sic(sic: Optional[str]) -> bool:
    code = _sic_int(sic)
    return code is not None and 4900 <= code <= 4999


def _safe_div(num: Optional[float], den: Optional[float]) -> Optional[float]:
    if num is None or den is None or den == 0:
        return None
    return float(num) / float(den)


def piotroski_f_score(
    curr: Mapping[str, float], prev: Mapping[str, float]
) -> ForensicResult:
    """Compute Piotroski F-Score (0–9) across all 9 binary criteria."""
    ni = curr.get("net_income")
    cfo = curr.get("operating_cash_flow")
    ta_curr = curr.get("total_assets")
    ta_prev = prev.get("total_assets")
    ltd_curr = curr.get("long_term_debt", 0.0)
    ltd_prev = prev.get("long_term_debt", 0.0)
    ca_curr = curr.get("current_assets")
    cl_curr = curr.get("current_liabilities")
    ca_prev = prev.get("current_assets")
    cl_prev = prev.get("current_liabilities")
    shares_curr = curr.get("shares_outstanding")
    shares_prev = prev.get("shares_outstanding")
    gp_curr = curr.get("gross_profit")
    rev_curr = curr.get("revenue")
    gp_prev = prev.get("gross_profit")
    rev_prev = prev.get("revenue")
    ni_prev = prev.get("net_income")

    if ta_curr is None or ta_prev is None or ta_curr <= 0 or ta_prev <= 0:
        return ForensicResult(
            value=None,
            reason_if_none="Missing positive current or prior total assets",
        )

    roa_curr = _safe_div(ni, ta_prev)
    roa_prev = _safe_div(ni_prev, ta_prev)
    cr_curr = _safe_div(ca_curr, cl_curr)
    cr_prev = _safe_div(ca_prev, cl_prev)
    gm_curr = _safe_div(gp_curr, rev_curr)
    gm_prev = _safe_div(gp_prev, rev_prev)
    at_curr = _safe_div(rev_curr, ta_curr)
    at_prev = _safe_div(rev_prev, ta_prev)
    lev_curr = _safe_div(ltd_curr, ta_curr)
    lev_prev = _safe_div(ltd_prev, ta_prev)

    if any(
        v is None
        for v in (
            roa_curr,
            cfo,
            ni,
            roa_prev,
            lev_curr,
            lev_prev,
            cr_curr,
            cr_prev,
            shares_curr,
            shares_prev,
            gm_curr,
            gm_prev,
            at_curr,
            at_prev,
        )
    ):
        return ForensicResult(
            value=None,
            reason_if_none="Missing required current or prior-year inputs",
        )

    assert (
        roa_curr is not None
        and cfo is not None
        and ni is not None
        and roa_prev is not None
        and lev_curr is not None
        and lev_prev is not None
        and cr_curr is not None
        and cr_prev is not None
        and shares_curr is not None
        and shares_prev is not None
        and gm_curr is not None
        and gm_prev is not None
        and at_curr is not None
        and at_prev is not None
    )

    components: Dict[str, int] = {
        "roa_positive": int(roa_curr > 0),
        "cfo_positive": int(cfo > 0),
        "delta_roa_positive": int(roa_curr > roa_prev),
        "accruals_quality": int(cfo > ni),
        "delta_leverage_down": int(
            (lev_curr < lev_prev) or (ltd_curr == 0 and ltd_prev == 0)
        ),
        "delta_liquidity_up": int(cr_curr > cr_prev),
        "no_dilution": int(shares_curr <= shares_prev),
        "delta_gross_margin_up": int(gm_curr > gm_prev),
        "delta_asset_turnover_up": int(at_curr > at_prev),
    }
    total = float(sum(components.values()))
    return ForensicResult(
        value=total,
        components=components,
        inputs={
            "roa_curr": roa_curr,
            "roa_prev": roa_prev,
            "cfo": float(cfo),
            "net_income": float(ni),
            "lev_curr": lev_curr,
            "lev_prev": lev_prev,
            "cr_curr": cr_curr,
            "cr_prev": cr_prev,
            "gm_curr": gm_curr,
            "gm_prev": gm_prev,
            "at_curr": at_curr,
            "at_prev": at_prev,
        },
    )


def altman_z_score(
    curr: Mapping[str, float],
    market_cap: Optional[float],
    sic: Optional[str] = None,
) -> ForensicResult:
    """Compute original Altman Z-Score (manufacturing specification)."""
    if _is_financial_sic(sic) or _is_utility_sic(sic):
        return ForensicResult(
            value=None,
            reason_if_none=f"Excluded sector SIC {sic} (financials/utilities)",
        )

    ta = curr.get("total_assets")
    tl = curr.get("total_liabilities")
    ca = curr.get("current_assets")
    cl = curr.get("current_liabilities")
    re = curr.get("retained_earnings")
    ebit = curr.get("ebit", curr.get("operating_income"))
    rev = curr.get("revenue")

    if (
        ta is None
        or tl is None
        or ca is None
        or cl is None
        or re is None
        or ebit is None
        or rev is None
        or market_cap is None
        or ta <= 0
        or tl <= 0
    ):
        return ForensicResult(
            value=None,
            reason_if_none=(
                "Missing required balance sheet, income, or market cap inputs"
            ),
        )

    wc = ca - cl
    x1 = wc / ta
    x2 = re / ta
    x3 = ebit / ta
    x4 = market_cap / tl
    x5 = rev / ta
    z = 1.2 * x1 + 1.4 * x2 + 3.3 * x3 + 0.6 * x4 + 1.0 * x5

    return ForensicResult(
        value=round(float(z), 4),
        components={"X1": x1, "X2": x2, "X3": x3, "X4": x4, "X5": x5},
        inputs={
            "working_capital": float(wc),
            "retained_earnings": float(re),
            "ebit": float(ebit),
            "market_cap": float(market_cap),
            "total_liabilities": float(tl),
            "revenue": float(rev),
            "total_assets": float(ta),
        },
        flag=bool(z < 1.81),
    )


def beneish_m_score(
    curr: Mapping[str, float],
    prev: Mapping[str, float],
    sic: Optional[str] = None,
) -> ForensicResult:
    """Compute 8-variable Beneish M-Score; ``flag=True`` when ``M > -1.78``."""
    if _is_financial_sic(sic):
        return ForensicResult(
            value=None,
            reason_if_none=f"Excluded sector SIC {sic} (financials)",
        )

    required_keys = (
        "revenue",
        "cost_of_revenue",
        "accounts_receivable",
        "current_assets",
        "ppe_net",
        "total_assets",
        "depreciation_amortization",
        "sga_expense",
        "current_liabilities",
        "long_term_debt",
    )
    if any(k not in curr or k not in prev for k in required_keys):
        return ForensicResult(
            value=None,
            reason_if_none="Missing required current or prior-year inputs",
        )
    if "net_income" not in curr or "operating_cash_flow" not in curr:
        return ForensicResult(
            value=None,
            reason_if_none="Missing net_income or operating_cash_flow for TATA",
        )

    rev_c, rev_p = curr["revenue"], prev["revenue"]
    cor_c, cor_p = curr["cost_of_revenue"], prev["cost_of_revenue"]
    ar_c, ar_p = curr["accounts_receivable"], prev["accounts_receivable"]
    ca_c, ca_p = curr["current_assets"], prev["current_assets"]
    ppe_c, ppe_p = curr["ppe_net"], prev["ppe_net"]
    ta_c, ta_p = curr["total_assets"], prev["total_assets"]
    da_c, da_p = curr["depreciation_amortization"], prev["depreciation_amortization"]
    sga_c, sga_p = curr["sga_expense"], prev["sga_expense"]
    cl_c, cl_p = curr["current_liabilities"], prev["current_liabilities"]
    ltd_c, ltd_p = curr["long_term_debt"], prev["long_term_debt"]

    if any(v <= 0 for v in (rev_c, rev_p, ta_c, ta_p)):
        return ForensicResult(
            value=None,
            reason_if_none="Non-positive revenue or total assets",
        )

    dsri = _safe_div(_safe_div(ar_c, rev_c), _safe_div(ar_p, rev_p))
    gm_c = (rev_c - cor_c) / rev_c
    gm_p = (rev_p - cor_p) / rev_p
    gmi = _safe_div(gm_p, gm_c)
    aq_c = 1.0 - (ca_c + ppe_c) / ta_c
    aq_p = 1.0 - (ca_p + ppe_p) / ta_p
    aqi = 1.0 if (aq_c == 0 and aq_p == 0) else _safe_div(aq_c, aq_p)
    sgi = rev_c / rev_p
    dep_rate_c = _safe_div(da_c, da_c + ppe_c)
    dep_rate_p = _safe_div(da_p, da_p + ppe_p)
    depi = _safe_div(dep_rate_p, dep_rate_c)
    sgai = _safe_div(sga_c / rev_c, sga_p / rev_p)
    lvgi = _safe_div((cl_c + ltd_c) / ta_c, (cl_p + ltd_p) / ta_p)
    tata = (curr["net_income"] - curr["operating_cash_flow"]) / ta_c

    variables = {
        "DSRI": dsri,
        "GMI": gmi,
        "AQI": aqi,
        "SGI": sgi,
        "DEPI": depi,
        "SGAI": sgai,
        "LVGI": lvgi,
        "TATA": tata,
    }
    if any(v is None for v in variables.values()):
        return ForensicResult(
            value=None,
            reason_if_none="Zero denominator in one or more Beneish ratios",
        )

    assert (
        dsri is not None
        and gmi is not None
        and aqi is not None
        and depi is not None
        and sgai is not None
        and lvgi is not None
    )
    m_score = (
        -4.84
        + 0.92 * dsri
        + 0.528 * gmi
        + 0.404 * aqi
        + 0.892 * sgi
        + 0.115 * depi
        - 0.172 * sgai
        + 4.679 * tata
        - 0.327 * lvgi
    )
    return ForensicResult(
        value=round(float(m_score), 4),
        components={
            k: round(float(v), 4) for k, v in variables.items() if v is not None
        },
        flag=bool(m_score > -1.78),
    )
