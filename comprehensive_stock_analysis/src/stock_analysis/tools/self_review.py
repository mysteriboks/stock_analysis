"""Deterministic pre-publish audit for draft research narratives and exhibits.

Checks prose figures against ``ReportModel`` (market cap, trailing P/E,
EV/EBITDA), cover tile integrity (e.g. non-truncated horizon), appendix rating
consistency, prompt-leak rules, and cross-artifact narrative consistency.

Zero LLM calls on clean runs; returns a structured issue list plus an
``authoritative_facts`` summary used by the flow's single surgical repair pass
when discrepancies are detected.
"""

import logging
import re
from typing import Any, Dict, List, Optional

from . import pdf_report
from .report_model import ReportModel, _num

_logger = logging.getLogger(__name__)

_MCAP_BEFORE_RE = re.compile(
    r"\$([\d,.]+)\s*(trillion|billion|T|B)\s*(?:of\s+)?"
    r"market\s+(?:cap(?:italization)?|value)\b",
    re.IGNORECASE,
)
_MCAP_AFTER_RE = re.compile(
    r"\bmarket\s+(?:cap(?:italization)?|value)\s+"
    r"(?:of|around|roughly|at|near|is)\s+\$([\d,.]+)\s*(trillion|billion|T|B)\b",
    re.IGNORECASE,
)
_PE_BEFORE_RE = re.compile(
    r"([\d,.]+)\s*(?:-\s*times|times|x)\s+(?:trailing\s+earnings|trailing\s+P/E)\b",
    re.IGNORECASE,
)
_PE_AFTER_RE = re.compile(
    r"\btrailing\s+P/E\s+(?:of|at|around|roughly|is)\s+"
    r"([\d,.]+)\s*(?:-\s*times|times|x)\b",
    re.IGNORECASE,
)
_EV_BEFORE_RE = re.compile(
    r"([\d,.]+)\s*(?:-\s*times|times|x)\s+EV/EBITDA\b",
    re.IGNORECASE,
)
_EV_AFTER_RE = re.compile(
    r"\bEV/EBITDA\s+(?:of|at|around|roughly|is)\s+"
    r"([\d,.]+)\s*(?:-\s*times|times|x)\b",
    re.IGNORECASE,
)
_RATING_HEAD_RE = re.compile(
    r"(?:^|\n|\*\*)\s*Rating\s*:\s*\*{0,2}(?:Strong\s+)?(Buy|Hold|Sell)\b",
    re.IGNORECASE,
)
_RATING_VERB_RE = re.compile(
    r"\b(?:we\s+)?(?:rate|reiterate|maintain|assign|recommend)\s+"
    r"(?:(?:the\s+stock|the\s+shares|shares(?:\s+of)?|[A-Z]{1,6})\s+)?"
    r"(?:a\s+|at\s+|as\s+)?\*{0,2}(?:Strong\s+)?(Buy|Hold|Sell)\b",
    re.IGNORECASE,
)
_TARGET_LABEL_RE = re.compile(
    r"\b(?:price\s+target|target\s+price|target\s*:)\s*"
    r"(?:of\s+|at\s+|is\s+|:\s*)?\$([\d,.]+)\b",
    re.IGNORECASE,
)
_TARGET_PHRASE_RE = re.compile(
    r"\b(?:our|house|published|reiterate[^.\n]{0,30})\s+\$([\d,.]+)\s+target\b",
    re.IGNORECASE,
)
_STREET_PREFIX_RE = re.compile(
    r"\b(?:consensus|street|analyst|analysts'|median|mean|average|avg|"
    r"range|prior|previous|bull|bear)\b",
    re.IGNORECASE,
)
_IDENTITY_CONTRADICTION_RES = (
    re.compile(
        r"\bidentity\s+of\s+the\s+company[^.\n]{0,60}"
        r"(?:uncertain|unverified|unknown|cannot\s+be\s+confirmed)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bentity\s+behind\s+(?:this\s+)?ticker[^.\n]{0,60}"
        r"(?:uncertain|unverified|unknown|cannot\s+be\s+confirmed)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\breass?igned\s+symbol\b|\bunverified\s+ticker\b", re.IGNORECASE),
)
_CASH_BURN_RE = re.compile(
    r"\b(?:burned|cash\s+burn(?:\s+of)?)\s+"
    r"(?:roughly\s+|about\s+|approximately\s+|over\s+|nearly\s+)?"
    r"\$([\d,.]+)\s*(trillion|billion|million|T|B|M)\b",
    re.IGNORECASE,
)
_STOP_LOSS_RE = re.compile(
    r"\b(?:short-cover\s+)?stop[-\s]loss\s+(?:at\s+|of\s+|is\s+|:\s*)?\$([\d,.]+)\b",
    re.IGNORECASE,
)


def _issue(severity: str, code: str, detail: str) -> Dict[str, str]:
    return {"severity": severity, "code": code, "detail": detail}


def _parse_num(raw: str) -> Optional[float]:
    try:
        return float(raw.replace(",", ""))
    except (TypeError, ValueError):
        return None


def _fmt_mcap(mcap: Optional[float]) -> str:
    if mcap is None or mcap <= 0:
        return "N/A"
    if mcap >= 1e12:
        return f"${mcap / 1e12:,.2f}T (${mcap / 1e12:,.2f} trillion)"
    return f"${mcap / 1e9:,.1f}B (${mcap / 1e9:,.1f} billion)"


def _authoritative_facts(model: ReportModel) -> str:
    ks = model.chart.get("key_stats") or {}
    snap = model.chart.get("snapshot") or {}
    comp = model.chart.get("company") or {}
    lines: List[str] = []
    if comp.get("name"):
        meta = ", ".join(p for p in (comp.get("sector"), comp.get("industry")) if p)
        lines.append(
            f"- Verified issuer: {comp['name']} ({model.symbol})"
            + (f" — {meta}" if meta else "")
        )
    if model.price is not None:
        as_of = snap.get("price_date") or model.price_label or "latest close"
        lines.append(f"- Current price: ${model.price:,.2f} ({as_of})")
    if model.market_cap is not None:
        lines.append(f"- Market cap: {_fmt_mcap(model.market_cap)}")
    pe = _num(ks.get("pe_ratio"))
    if pe is not None and pe > 0:
        lines.append(f"- Trailing P/E: {pe:.1f}x")
    fwd_pe = _num(ks.get("fwd_pe"))
    if fwd_pe is not None and fwd_pe > 0:
        lines.append(f"- Forward P/E: {fwd_pe:.1f}x")
    ev = _num(ks.get("ev_to_ebitda"))
    if ev is not None and ev > 0:
        lines.append(f"- EV/EBITDA (TTM): {ev:.1f}x")
    if model.rating:
        target_str = (
            f"${model.target:,.2f}" if model.target is not None else "No price target"
        )
        horizon = str(model.rec.get("time_horizon") or "").strip() or "unspecified"
        lines.append(
            f"- Rating: {model.rating} | Target price: {target_str} | "
            f"Horizon: {horizon}"
        )
    if model.stop_loss_display is not None:
        lines.append(f"- {model.stop_loss_label}: ${model.stop_loss_display:,.2f}")
    else:
        lines.append("- Stop-loss: None published — do not cite a stop-loss in prose")
    fin = model.chart.get("financials") or {}
    inc = fin.get("annual_income") or {}
    cf = fin.get("cash_flow") or {}
    if isinstance(inc, dict) and inc:
        latest = max(inc)
        ni = _num(inc[latest].get("net_income_m"))
        rev = _num(inc[latest].get("revenue_m"))
        ocf = _num((cf.get(latest) or {}).get("operating_cf_m"))
        fcf = _num((cf.get(latest) or {}).get("free_cash_flow_m"))
        bits = []
        if rev is not None:
            bits.append(f"Revenue ${rev:,.1f}M")
        if ni is not None:
            bits.append(f"GAAP Net Income ${ni:,.1f}M")
        if ocf is not None:
            bits.append(f"Operating CF ${ocf:,.1f}M")
        if fcf is not None:
            bits.append(f"FCF ${fcf:,.1f}M")
        if bits:
            lines.append(f"- Latest FY ({latest}): " + ", ".join(bits))
    return "\n".join(lines)


def _check_prose_market_cap(
    narrative: str, actual: Optional[float], issues: List[Dict[str, str]]
) -> None:
    if actual is None or actual <= 0:
        return
    for pattern in (_MCAP_BEFORE_RE, _MCAP_AFTER_RE):
        for match in pattern.finditer(narrative):
            val = _parse_num(match.group(1))
            if val is None or val <= 0:
                continue
            unit = match.group(2).lower()
            mult = 1e12 if unit.startswith("t") else 1e9
            claimed = val * mult
            if abs(claimed - actual) / actual > 0.03:
                issues.append(
                    _issue(
                        "error",
                        "prose_market_cap_mismatch",
                        f"prose cites {match.group(0)!r} while authoritative "
                        f"market cap is {_fmt_mcap(actual)}",
                    )
                )


def _check_prose_multiple(
    narrative: str,
    patterns: tuple,
    actual: Optional[float],
    code: str,
    label: str,
    issues: List[Dict[str, str]],
) -> None:
    if actual is None or actual <= 0:
        return
    for pattern in patterns:
        for match in pattern.finditer(narrative):
            prefix = narrative[max(0, match.start() - 40) : match.start()]
            if re.search(r"median\s+(?:of\s+)?$", prefix, re.IGNORECASE):
                continue
            claimed = _parse_num(match.group(1))
            if claimed is None or claimed <= 0:
                continue
            if abs(claimed - actual) / actual > 0.05:
                issues.append(
                    _issue(
                        "error",
                        code,
                        f"prose cites {match.group(0)!r} while authoritative "
                        f"{label} is {actual:.1f}x",
                    )
                )


def _check_inverted_stop_loss(model: ReportModel, issues: List[Dict[str, str]]) -> None:
    stop = _num(model.rec.get("stop_loss"))
    px = model.price
    rating = str(model.rating or "").upper()
    if stop is None or stop <= 0 or px is None or px <= 0:
        return
    if "SELL" in rating and stop <= px:
        issues.append(
            _issue(
                "error",
                "inverted_stop_loss",
                f"SELL stop_loss ${stop:,.2f} is at or below current price "
                f"${px:,.2f}; a Sell stop must be an upside short-cover level "
                "above the current price",
            )
        )
    elif ("BUY" in rating or rating == "HOLD") and stop >= px:
        issues.append(
            _issue(
                "error",
                "inverted_stop_loss",
                f"{rating} stop_loss ${stop:,.2f} is at or above current price "
                f"${px:,.2f}; a Buy/Hold stop must sit below the current price",
            )
        )


def _rating_bucket(raw: str) -> str:
    up = str(raw or "").upper().strip()
    if "BUY" in up:
        return "BUY"
    if "SELL" in up:
        return "SELL"
    if "HOLD" in up:
        return "HOLD"
    return ""


def _check_rating_consistency(
    narrative: str, model: ReportModel, issues: List[Dict[str, str]]
) -> None:
    expected = _rating_bucket(model.rating)
    if not expected:
        return
    for pattern in (_RATING_HEAD_RE, _RATING_VERB_RE):
        for match in pattern.finditer(narrative):
            claimed = _rating_bucket(match.group(1))
            if claimed and claimed != expected:
                issues.append(
                    _issue(
                        "error",
                        "prose_rating_contradiction",
                        f"prose declares {claimed!r} ({match.group(0).strip()!r}) "
                        f"while authoritative rating is {model.rating}",
                    )
                )


def _check_target_consistency(
    narrative: str, model: ReportModel, issues: List[Dict[str, str]]
) -> None:
    for pattern in (_TARGET_LABEL_RE, _TARGET_PHRASE_RE):
        for match in pattern.finditer(narrative):
            prefix = narrative[max(0, match.start() - 50) : match.start()]
            if _STREET_PREFIX_RE.search(prefix):
                continue
            claimed = _parse_num(match.group(1))
            if claimed is None or claimed <= 0:
                continue
            if model.target is None:
                issues.append(
                    _issue(
                        "error",
                        "prose_target_mismatch",
                        f"prose cites house target ${claimed:,.2f} while no price "
                        "target is published",
                    )
                )
            elif abs(claimed - model.target) / model.target > 0.02:
                issues.append(
                    _issue(
                        "error",
                        "prose_target_mismatch",
                        f"prose cites target ${claimed:,.2f} while authoritative "
                        f"target is ${model.target:,.2f}",
                    )
                )


def _check_issuer_identity_consistency(
    narrative: str, model: ReportModel, issues: List[Dict[str, str]]
) -> None:
    comp_name = str((model.chart.get("company") or {}).get("name") or "").strip()
    if not comp_name:
        return
    for pattern in _IDENTITY_CONTRADICTION_RES:
        m = pattern.search(narrative)
        if m:
            issues.append(
                _issue(
                    "error",
                    "prose_identity_contradiction",
                    f"prose questions ticker identity ({m.group(0)!r}) despite "
                    f"verified issuer {comp_name} ({model.symbol})",
                )
            )
            return


def _check_cash_burn_conflation(
    narrative: str, model: ReportModel, issues: List[Dict[str, str]]
) -> None:
    fin = model.chart.get("financials") or {}
    inc = fin.get("annual_income") or {}
    cf = fin.get("cash_flow") or {}
    if not (isinstance(inc, dict) and inc):
        return
    latest = max(inc)
    ni_m = _num(inc[latest].get("net_income_m"))
    ocf_m = _num((cf.get(latest) or {}).get("operating_cf_m"))
    fcf_m = _num((cf.get(latest) or {}).get("free_cash_flow_m"))
    if ni_m is None or ni_m >= 0:
        return
    burns = [abs(v) for v in (ocf_m, fcf_m) if v is not None and v < 0]
    max_burn = max(burns) if burns else 0.0
    if max_burn <= 0 or abs(ni_m) <= 2.0 * max_burn:
        return
    for match in _CASH_BURN_RE.finditer(narrative):
        val = _parse_num(match.group(1))
        if val is None or val <= 0:
            continue
        unit = match.group(2).lower()
        mult = 1e6 if unit.startswith("t") else (1e3 if unit.startswith("b") else 1.0)
        claimed_m = val * mult
        if (
            abs(claimed_m - abs(ni_m)) / abs(ni_m) <= 0.15
            and claimed_m > 2.0 * max_burn
        ):
            issues.append(
                _issue(
                    "error",
                    "prose_cash_burn_conflation",
                    f"prose cites {match.group(0)!r} matching GAAP net loss "
                    f"(${abs(ni_m):,.1f}M) rather than actual cash flow "
                    f"(OCF ${ocf_m or 0:,.1f}M, FCF ${fcf_m or 0:,.1f}M)",
                )
            )


def _check_prose_stop_loss(
    narrative: str, model: ReportModel, issues: List[Dict[str, str]]
) -> None:
    expected = model.stop_loss_display
    px = model.price
    rating = str(model.rating or "").upper()
    for match in _STOP_LOSS_RE.finditer(narrative):
        claimed = _parse_num(match.group(1))
        if claimed is None or claimed <= 0:
            continue
        if expected is None:
            issues.append(
                _issue(
                    "error",
                    "prose_stop_loss_mismatch",
                    f"prose quotes {match.group(0)!r} while no valid stop-loss is "
                    "published for client documents",
                )
            )
        elif abs(claimed - expected) / expected > 0.02 or (
            px
            and px > 0
            and (
                ("SELL" in rating and claimed <= px)
                or (("BUY" in rating or rating == "HOLD") and claimed >= px)
            )
        ):
            issues.append(
                _issue(
                    "error",
                    "prose_stop_loss_mismatch",
                    f"prose quotes {match.group(0)!r} while published "
                    f"{model.stop_loss_label} is ${expected:,.2f}",
                )
            )


def audit_report_draft(symbol: str, narrative: str) -> Dict[str, Any]:
    """Audit a generated narrative and rendered exhibits before final output.

    Returns ``{"ok", "issues", "authoritative_facts"}``.
    """
    issues: List[Dict[str, str]] = []
    model = ReportModel(symbol)
    ks = model.chart.get("key_stats") or {}
    text = narrative or ""

    _check_prose_market_cap(text, model.market_cap, issues)
    _check_inverted_stop_loss(model, issues)
    _check_rating_consistency(text, model, issues)
    _check_target_consistency(text, model, issues)
    _check_issuer_identity_consistency(text, model, issues)
    _check_cash_burn_conflation(text, model, issues)
    _check_prose_stop_loss(text, model, issues)
    _check_prose_multiple(
        text,
        (_PE_BEFORE_RE, _PE_AFTER_RE),
        _num(ks.get("pe_ratio")),
        "prose_pe_mismatch",
        "trailing P/E",
        issues,
    )
    _check_prose_multiple(
        text,
        (_EV_BEFORE_RE, _EV_AFTER_RE),
        _num(ks.get("ev_to_ebitda")),
        "prose_ev_ebitda_mismatch",
        "EV/EBITDA",
        issues,
    )

    tiles = dict(model.key_stat_tiles())
    horizon = str(tiles.get("Horizon") or "").strip()
    if horizon and re.fullmatch(r"\d+", horizon):
        issues.append(
            _issue(
                "error",
                "truncated_horizon_tile",
                f"cover Horizon tile is bare number {horizon!r} without units",
            )
        )

    if model.target is not None:
        try:
            appendix_src = pdf_report._appendix(model)
            if "Not Rated / No Price Target" in appendix_src:
                issues.append(
                    _issue(
                        "error",
                        "appendix_not_rated_contradiction",
                        f"appendix states 'Not Rated / No Price Target' even "
                        f"though published target is ${model.target:,.2f}",
                    )
                )
        except Exception as exc:  # pragma: no cover - defensive
            _logger.debug("appendix self-review check skipped: %s", exc)

    try:
        from ..web import run_review

        run_review._check_prompt_leaks(symbol, issues)
        run_review._check_narrative_consistency(symbol, issues)
    except Exception as exc:  # pragma: no cover - best-effort reuse
        _logger.debug("run_review self-review checks skipped: %s", exc)

    try:
        from . import citation_linker

        manifest = citation_linker.load_citations_manifest(symbol)
        bad_tags = citation_linker.find_unknown_citation_tags(text, manifest)
        if bad_tags:
            issues.append(
                _issue(
                    "warning",
                    "unverified_citation_tag",
                    f"prose contains unverified citation tag(s): {', '.join(bad_tags)}",
                )
            )
    except Exception as exc:  # pragma: no cover - defensive
        _logger.debug("citation self-review check skipped: %s", exc)

    return {
        "ok": not issues,
        "issues": issues,
        "authoritative_facts": _authoritative_facts(model),
    }
