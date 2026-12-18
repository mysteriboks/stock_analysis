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
    lines: List[str] = []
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
