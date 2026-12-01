"""Provider-gated Congressional STOCK Act trade ingestion and bracket parsing."""

from __future__ import annotations

import logging
import re
import uuid
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from ...config.settings import settings
from ...tools.providers import ROUTER
from ...web import db

_logger = logging.getLogger(__name__)

_NUM_RE = re.compile(r"\$?\s*([\d,]+(?:\.\d+)?)")


def congress_provider_configured() -> bool:
    """Return True when a provider capable of Congress data is configured."""
    return bool((settings.fmp_api_key or "").strip())


def parse_amount_range(raw: str) -> Tuple[Optional[float], Optional[float]]:
    """Parse an official STOCK Act bracket string into ``(low, high)`` USD floats."""
    text = (raw or "").strip()
    if not text:
        return None, None
    nums = [
        float(m.replace(",", ""))
        for m in _NUM_RE.findall(text)
        if m.replace(",", "").replace(".", "", 1).isdigit()
    ]
    if not nums:
        return None, None
    lower_txt = text.lower()
    if len(nums) >= 2:
        return nums[0], nums[1]
    if "over" in lower_txt or "+" in lower_txt or "greater" in lower_txt:
        return nums[0], None
    return nums[0], nums[0]


def _lag_days(tx_date: str, disclosure_date: str) -> Optional[int]:
    try:
        d_tx = date.fromisoformat(tx_date[:10])
        d_disc = date.fromisoformat(disclosure_date[:10])
        return max(0, (d_disc - d_tx).days)
    except ValueError:
        return None


def sync_congress_trades(
    *,
    symbol: Optional[str] = None,
    limit: int = 200,
) -> Dict[str, Any]:
    """Sync Congress STOCK Act trades via provider ``ROUTER``.

    Returns ``{"available": False, "inserted": 0}`` cleanly with zero scraping
    when no keyed provider supplies Congress data.
    """
    payload = ROUTER.get_congress_trades(symbol=symbol, limit=limit)
    if not payload:
        return {"available": False, "inserted": 0}
    if payload.get("error"):
        _logger.warning("Congress trade sync error: %s", payload["error"])
        return {"available": True, "inserted": 0, "error": str(payload["error"])}

    raw_trades = payload.get("trades") or []
    rows: List[Dict[str, Any]] = []
    for r in raw_trades:
        sym = str(r.get("symbol") or "").strip().upper()
        tx_date = str(r.get("tx_date") or "")[:10]
        disc_date = str(r.get("disclosure_date") or tx_date)[:10]
        if not sym or not tx_date:
            continue
        amount_range = str(r.get("amount_range") or "").strip()
        lo, hi = parse_amount_range(amount_range)
        rows.append(
            {
                "id": uuid.uuid4().hex,
                "source": str(r.get("source") or payload.get("source") or "provider"),
                "disclosure_id": str(r.get("disclosure_id") or uuid.uuid4().hex),
                "symbol": sym,
                "member": str(r.get("member") or "Unknown"),
                "chamber": str(r.get("chamber") or ""),
                "party": str(r.get("party") or ""),
                "owner": str(r.get("owner") or "Self"),
                "tx_type": str(r.get("tx_type") or "purchase").lower(),
                "amount_range": amount_range,
                "amount_low": lo,
                "amount_high": hi,
                "tx_date": tx_date,
                "disclosure_date": disc_date,
                "lag_days": _lag_days(tx_date, disc_date),
            }
        )

    inserted = db.insert_congress_trades(rows)
    return {"available": True, "inserted": inserted}
