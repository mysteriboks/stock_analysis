"""CLI entry point: ``python -m stock_analysis.quant <command>``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from typing import List, Optional

from ..config.settings import settings
from .prices import backfill_prices
from .sec_facts import backfill_facts
from .snapshot import build_snapshot, get_latest_snapshot_meta
from .universe import build_universe, load_security_master


def _parse_date(raw: Optional[str]) -> Optional[date]:
    return date.fromisoformat(raw) if raw else None


def main(argv: Optional[List[str]] = None) -> int:
    logging.basicConfig(
        level=getattr(logging, settings.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(
        prog="python -m stock_analysis.quant",
        description="Quant analytical data store CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_uni = sub.add_parser("build-universe", help="Build security_master.parquet")
    p_uni.add_argument("--fetch-sic", action="store_true")

    sub.add_parser("backfill-facts", help="Backfill SEC companyfacts per CIK")

    p_px = sub.add_parser("backfill-prices", help="Backfill daily OHLCV prices")
    p_px.add_argument("--years", type=int, default=20)

    p_snap = sub.add_parser("build-snapshot", help="Build daily metrics snapshot")
    p_snap.add_argument("--date", type=str, default=None, help="YYYY-MM-DD")
    p_snap.add_argument("--min-rows", type=int, default=480)
    p_snap.add_argument("--no-liquidity-gate", action="store_true")

    sub.add_parser("status", help="Show current quant snapshot metadata")

    args = parser.parse_args(argv)

    if args.command == "build-universe":
        df = build_universe(fetch_sic=bool(args.fetch_sic))
        active = int((df["active"] == True).sum())  # noqa: E712
        print(json.dumps({"active": active, "total": len(df)}))
        return 0

    if args.command == "backfill-facts":
        uni = load_security_master()
        ciks = list(uni[uni["active"].astype(bool)]["cik"].astype(str).unique())
        print(json.dumps(backfill_facts(ciks), indent=2))
        return 0

    if args.command == "backfill-prices":
        uni = load_security_master()
        print(json.dumps(backfill_prices(uni, years=args.years), indent=2))
        return 0

    if args.command == "build-snapshot":
        snap_df, report = build_snapshot(
            as_of_date=_parse_date(args.date),
            min_rows=args.min_rows,
            apply_liquidity_gate=not args.no_liquidity_gate,
        )
        print(json.dumps({"rows": len(snap_df), "quality": report.to_dict()}, indent=2))
        return 0 if report.passed else 1

    if args.command == "status":
        meta = get_latest_snapshot_meta()
        uni = load_security_master()
        print(
            json.dumps(
                {
                    "quant_enabled": settings.quant_enabled,
                    "quant_data_dir": settings.quant_data_dir,
                    "universe_rows": len(uni),
                    "latest_snapshot": meta,
                },
                indent=2,
            )
        )
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
