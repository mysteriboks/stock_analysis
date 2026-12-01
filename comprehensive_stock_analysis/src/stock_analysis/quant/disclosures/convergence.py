"""60-day multi-family disclosure & quantitative convergence signal engine."""

from __future__ import annotations

import logging
import math
import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from ...config.settings import settings
from ...web import db
from ..scoring.engine import score_universe
from ..scoring.presets import get_preset
from ..snapshot import load_latest_snapshot_df

_logger = logging.getLogger(__name__)

_OFFICER_ROLES = frozenset({"CEO", "CFO", "Officer"})
_CSUITE_ROLES = frozenset({"CEO", "CFO"})
_CSUITE_MIN_USD = 100_000.0


def compute_convergence(
    as_of_date: Optional[date] = None,
    *,
    window_days: int = 60,
    model_id: Optional[str] = None,
    data_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Evaluate 4-family signal convergence over ``[as_of - window_days, as_of]``.

    Signal families:
      1. ``insider_flag``: ``>= 2`` distinct officers with open-market ``P`` buys
         OR ``>= 1`` CEO/CFO ``P`` buy ``>= $100,000``.
      2. ``super_investor_flag``: ``>= 1`` curated 13F manager ``new`` or ``add``
         position filed within the window.
      3. ``congress_flag``: ``>= 1`` Congressional ``purchase`` disclosed cleanly.
      4. ``quant_flag``: Top-decile composite rank on *model_id* (default
         ``settings.quant_convergence_model``).
    """
    ref = as_of_date or date.today()
    ref_iso = ref.isoformat()
    since_iso = (ref - timedelta(days=int(window_days))).isoformat()

    # 1. Insider cluster
    insider_rows = db.list_insider_trades(
        tx_code="P",
        open_market_only=True,
        since_date=since_iso,
        limit=20000,
    )
    insider_by_sym: Dict[str, List[Dict[str, Any]]] = {}
    for r in insider_rows:
        if r["tx_date"] > ref_iso or r.get("filed_date", "") > ref_iso:
            continue
        insider_by_sym.setdefault(str(r["symbol"]).upper(), []).append(r)

    insider_hits: Dict[str, Dict[str, Any]] = {}
    for sym, rows in insider_by_sym.items():
        officers: Set[str] = set()
        big_csuite = False
        ids: List[str] = []
        total_usd = 0.0
        for r in rows:
            role = str(r.get("role_bucket") or "")
            usd = float(r["usd_value"]) if r.get("usd_value") is not None else 0.0
            if role in _OFFICER_ROLES:
                officers.add(str(r.get("insider_name") or ""))
                ids.append(str(r["id"]))
                total_usd += usd
            if role in _CSUITE_ROLES and usd >= _CSUITE_MIN_USD:
                big_csuite = True
        if len(officers) >= 2 or big_csuite:
            insider_hits[sym] = {
                "officers": sorted(officers),
                "csuite_100k": big_csuite,
                "total_usd": round(total_usd, 2),
                "ids": ids,
            }

    # 2. Super-investor 13F new / add positions
    holding_rows = db.list_super_investor_holdings(
        actions=["new", "add"],
        since_filed_date=since_iso,
        limit=10000,
    )
    si_hits: Dict[str, Dict[str, Any]] = {}
    for r in holding_rows:
        sym = str(r.get("symbol") or "").strip().upper()
        if not sym or str(r.get("filed_date") or "") > ref_iso:
            continue
        bucket = si_hits.setdefault(sym, {"managers": [], "ids": []})
        mgr = str(r["manager_name"])
        if mgr not in bucket["managers"]:
            bucket["managers"].append(mgr)
        bucket["ids"].append(str(r["id"]))

    # 3. Congress purchases (empty when keyless)
    cong_rows = db.list_congress_trades(
        tx_type="purchase",
        since_date=since_iso,
        limit=10000,
    )
    cong_hits: Dict[str, Dict[str, Any]] = {}
    for r in cong_rows:
        sym = str(r.get("symbol") or "").strip().upper()
        if (
            not sym
            or str(r.get("tx_date") or "") > ref_iso
            or str(r.get("disclosure_date") or "") > ref_iso
        ):
            continue
        bucket = cong_hits.setdefault(sym, {"members": [], "ids": []})
        member = str(r["member"])
        if member not in bucket["members"]:
            bucket["members"].append(member)
        bucket["ids"].append(str(r["id"]))

    # 4. Quant top-decile rank
    quant_hits: Dict[str, Dict[str, Any]] = {}
    resolved_model = model_id or settings.quant_convergence_model
    try:
        snap_df, _meta = load_latest_snapshot_df(data_dir=data_dir)
        spec = get_preset(resolved_model)
        scored = score_universe(snap_df, spec).scored_df
        if not scored.empty:
            cutoff_rank = max(1, int(math.ceil(0.10 * len(scored))))
            top_df = scored[scored["rank"] <= cutoff_rank]
            for row in top_df.to_dict(orient="records"):
                sym = str(row["ticker"]).upper()
                quant_hits[sym] = {
                    "model_id": resolved_model,
                    "rank": int(row["rank"]),
                    "scored_count": len(scored),
                    "composite_score": float(row["composite_score"]),
                }
    except Exception as exc:
        _logger.debug("Quant top-decile signal skipped in convergence: %s", exc)

    all_symbols = sorted(
        set(insider_hits) | set(si_hits) | set(cong_hits) | set(quant_hits)
    )
    records: List[Dict[str, Any]] = []
    for sym in all_symbols:
        ins = insider_hits.get(sym)
        si = si_hits.get(sym)
        cg = cong_hits.get(sym)
        qt = quant_hits.get(sym)
        score = int(bool(ins)) + int(bool(si)) + int(bool(cg)) + int(bool(qt))
        if score < 1:
            continue
        families: Dict[str, Any] = {}
        evidence: Dict[str, Any] = {}
        if ins:
            families["insider_cluster"] = {
                "officer_count": len(ins["officers"]),
                "csuite_100k": ins["csuite_100k"],
                "total_usd": ins["total_usd"],
            }
            evidence["insider_trade_ids"] = ins["ids"]
        if si:
            families["super_investor"] = {
                "manager_count": len(si["managers"]),
                "managers": si["managers"][:5],
            }
            evidence["holding_ids"] = si["ids"]
        if cg:
            families["congress_purchase"] = {
                "member_count": len(cg["members"]),
                "members": cg["members"][:5],
            }
            evidence["congress_trade_ids"] = cg["ids"]
        if qt:
            families["quant_top_decile"] = qt
            evidence["quant_rank"] = qt["rank"]

        records.append(
            {
                "id": uuid.uuid4().hex,
                "as_of_date": ref_iso,
                "symbol": sym,
                "score": score,
                "insider_flag": bool(ins),
                "super_investor_flag": bool(si),
                "congress_flag": bool(cg),
                "quant_flag": bool(qt),
                "families": families,
                "evidence": evidence,
            }
        )

    records.sort(
        key=lambda r: (
            -int(r["score"]),
            r["evidence"].get("quant_rank") or 999999,
            r["symbol"],
        )
    )
    db.upsert_convergence_signals(records)
    return records
