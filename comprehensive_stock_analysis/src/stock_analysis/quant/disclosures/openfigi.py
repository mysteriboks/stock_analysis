"""Batched OpenFIGI CUSIP-to-ticker resolver backed by permanent SQLite cache."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

from ...config.settings import settings
from ...tools import _http
from ...web import db

_logger = logging.getLogger(__name__)

_OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"
_PREFERRED_EXCHANGES = ("US", "UN", "UQ", "UA", "UP", "UR")


def _pick_best_equity(candidates: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Select the highest-priority US common-stock OpenFIGI match."""
    if not candidates:
        return None

    def _score(item: Dict[str, Any]) -> tuple[int, int, int, int]:
        exch = str(item.get("exchCode") or "").upper()
        sec_type2 = str(item.get("securityType2") or "").lower()
        sec_type = str(item.get("securityType") or "").lower()
        mkt = str(item.get("marketSector") or "").lower()
        exch_rank = (
            _PREFERRED_EXCHANGES.index(exch)
            if exch in _PREFERRED_EXCHANGES
            else len(_PREFERRED_EXCHANGES)
        )
        is_common = 0 if ("common" in sec_type2 or "common" in sec_type) else 1
        is_eq = 0 if mkt == "equity" else 1
        has_ticker = 0 if item.get("ticker") else 1
        return (has_ticker, is_eq, is_common, exch_rank)

    ranked = sorted(candidates, key=_score)
    best = ranked[0]
    return best if best.get("ticker") else None


def resolve_cusips(
    cusips: Sequence[str],
    *,
    batch_size: Optional[int] = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
) -> Dict[str, Optional[str]]:
    """Resolve 9-char CUSIPs to uppercase tickers using SQLite cache + OpenFIGI.

    Previously resolved mappings (including confirmed ``None`` unmapped CUSIPs)
    are returned from ``cusip_ticker_cache`` with zero HTTP calls.
    """
    clean_unique = list(
        dict.fromkeys(
            str(c).strip().upper() for c in cusips if c and len(str(c).strip()) >= 6
        )
    )
    if not clean_unique:
        return {}

    cached = db.get_cusip_mappings(clean_unique)
    missing = [c for c in clean_unique if c not in cached]
    if not missing:
        return {c: cached.get(c) for c in clean_unique}

    api_key = (settings.openfigi_api_key or "").strip()
    chunk_len = batch_size or (100 if api_key else 10)
    headers: Dict[str, str] = {"Content-Type": "application/json"}
    if api_key:
        headers["X-OPENFIGI-APIKEY"] = api_key

    to_persist: List[Dict[str, Any]] = []
    for i in range(0, len(missing), chunk_len):
        batch = missing[i : i + chunk_len]
        payload = [{"idType": "ID_CUSIP", "idValue": c} for c in batch]
        resp_json: Any = None
        for attempt in range(max_retries + 1):
            try:
                resp = _http.SESSION.post(
                    _OPENFIGI_URL, json=payload, headers=headers, timeout=15
                )
            except Exception as exc:
                _logger.warning("OpenFIGI request error: %s", exc)
                resp = None

            if resp is not None and resp.status_code == 200:
                resp_json = resp.json()
                break
            if resp is not None and resp.status_code == 429 and attempt < max_retries:
                sleep_fn(1.0 * (2**attempt))
                continue
            if resp is not None and resp.status_code >= 500 and attempt < max_retries:
                sleep_fn(0.5 * (2**attempt))
                continue
            break

        if not isinstance(resp_json, list):
            # Do not permanently poison cache on transient HTTP/network outage
            continue

        for cusip, entry in zip(batch, resp_json):
            data = entry.get("data") if isinstance(entry, dict) else None
            best = _pick_best_equity(data) if isinstance(data, list) else None
            ticker = str(best["ticker"]).strip().upper() if best else None
            issuer_name = str(best.get("name") or "") if best else ""
            cached[cusip] = ticker
            to_persist.append(
                {
                    "cusip": cusip,
                    "ticker": ticker,
                    "issuer_name": issuer_name,
                    "source": "openfigi",
                }
            )

    if to_persist:
        db.upsert_cusip_mappings(to_persist)

    return {c: cached.get(c) for c in clean_unique}
