"""End-to-end quant nightly pipeline orchestration (non-LLM)."""

from __future__ import annotations

import logging
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from .prices import backfill_prices, update_prices
from .sec_client import SecClient
from .sec_facts import backfill_facts, update_facts_incremental
from .snapshot import build_snapshot
from .universe import build_universe

_logger = logging.getLogger(__name__)


def run_pipeline(
    as_of_date: Optional[date] = None,
    *,
    incremental: bool = True,
    data_dir: Optional[Path] = None,
    sec_client: Optional[SecClient] = None,
    min_rows: int = 480,
    max_row_delta_pct: float = 0.10,
    core_null_ceilings: Optional[Mapping[str, float]] = None,
    apply_liquidity_gate: bool = True,
) -> Dict[str, Any]:
    """Execute ``universe -> prices -> facts -> snapshot`` with timing logs."""
    run_date = as_of_date or date.today()
    client = sec_client or SecClient()
    timings: Dict[str, float] = {}

    t0 = time.perf_counter()
    universe_df = build_universe(client, as_of=run_date, data_dir=data_dir)
    timings["universe_s"] = round(time.perf_counter() - t0, 3)
    active_df = universe_df[universe_df["active"] == True]  # noqa: E712
    _logger.info(
        "[quant.pipeline] universe built: %d active (%d total) in %.2fs",
        len(active_df),
        len(universe_df),
        timings["universe_s"],
    )

    t1 = time.perf_counter()
    if incremental:
        price_res = update_prices(
            active_df,
            start_date=run_date - timedelta(days=7),
            end_date=run_date,
            data_dir=data_dir,
        )
    else:
        price_res = backfill_prices(
            active_df, years=20, as_of_date=run_date, data_dir=data_dir
        )
    timings["prices_s"] = round(time.perf_counter() - t1, 3)
    _logger.info(
        "[quant.pipeline] prices (%s): %d rows in %.2fs",
        price_res.get("source"),
        price_res.get("rows_written", 0),
        timings["prices_s"],
    )

    t2 = time.perf_counter()
    ciks = list(active_df["cik"].astype(str).unique())
    if incremental:
        facts_res = update_facts_incremental(
            ciks,
            since_date=run_date - timedelta(days=7),
            sec_client=client,
            data_dir=data_dir,
        )
    else:
        facts_res = backfill_facts(ciks, sec_client=client, data_dir=data_dir)
    timings["facts_s"] = round(time.perf_counter() - t2, 3)
    _logger.info(
        "[quant.pipeline] facts: %d CIKs written (%d rows) in %.2fs",
        facts_res.get("ciks_written", 0),
        facts_res.get("rows_written", 0),
        timings["facts_s"],
    )

    t3 = time.perf_counter()
    snap_df, quality = build_snapshot(
        as_of_date=run_date,
        data_dir=data_dir,
        min_rows=min_rows,
        max_row_delta_pct=max_row_delta_pct,
        core_null_ceilings=core_null_ceilings,
        apply_liquidity_gate=apply_liquidity_gate,
    )
    timings["snapshot_s"] = round(time.perf_counter() - t3, 3)
    timings["total_s"] = round(time.perf_counter() - t0, 3)
    _logger.info(
        "[quant.pipeline] snapshot %s: %d rows, passed=%s in %.2fs (total %.2fs)",
        run_date.isoformat(),
        len(snap_df),
        quality.passed,
        timings["snapshot_s"],
        timings["total_s"],
    )

    return {
        "date": run_date.isoformat(),
        "universe_active": len(active_df),
        "prices": price_res,
        "facts": facts_res,
        "quality": quality.to_dict(),
        "timings": timings,
    }
