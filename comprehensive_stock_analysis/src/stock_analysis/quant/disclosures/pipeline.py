"""Non-LLM orchestration pipelines for Phase C disclosures and rule evaluation."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any, Dict, Optional

from .congress import sync_congress_trades
from .convergence import compute_convergence
from .form4 import poll_recent_form4
from .form13f import sync_super_investors

_logger = logging.getLogger(__name__)


def run_form4_poll(*, limit: int = 100) -> Dict[str, Any]:
    """Poll recent EDGAR Form 4 filings and evaluate insider buy rules."""
    summary = poll_recent_form4(limit=limit)
    try:
        from ...web import rules as rules_mod

        summary["alerts_fired"] = rules_mod.evaluate_insider_rules()
    except Exception as exc:
        _logger.debug("Insider rule evaluation skipped: %s", exc)
        summary["alerts_fired"] = 0
    return summary


def run_13f_sync(*, quarters: int = 2) -> Dict[str, Any]:
    """Sync curated 13F super investors and evaluate new-position rules."""
    summary = sync_super_investors(quarters=quarters)
    try:
        from ...web import rules as rules_mod

        summary["alerts_fired"] = rules_mod.evaluate_super_investor_rules()
    except Exception as exc:
        _logger.debug("13F rule evaluation skipped: %s", exc)
        summary["alerts_fired"] = 0
    return summary


def run_congress_sync(*, limit: int = 200) -> Dict[str, Any]:
    """Sync provider-gated Congressional disclosures if configured."""
    return sync_congress_trades(limit=limit)


def run_convergence_job(as_of_date: Optional[date] = None) -> Dict[str, Any]:
    """Compute 60-day convergence signals and evaluate convergence alert rules."""
    records = compute_convergence(as_of_date=as_of_date)
    alerts_fired = 0
    try:
        from ...web import rules as rules_mod

        alerts_fired = rules_mod.evaluate_convergence_rules()
    except Exception as exc:
        _logger.debug("Convergence rule evaluation skipped: %s", exc)
    return {
        "as_of_date": (as_of_date or date.today()).isoformat(),
        "signals_computed": len(records),
        "alerts_fired": alerts_fired,
    }
