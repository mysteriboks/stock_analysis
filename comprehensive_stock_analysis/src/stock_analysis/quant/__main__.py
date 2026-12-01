"""CLI entry point: ``python -m stock_analysis.quant <command>``."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import date
from typing import List, Optional

from ..config.settings import settings
from .backtest.pit_store import build_benchmarks, build_pit_monthly_partitions
from .disclosures.pipeline import (
    run_13f_sync,
    run_congress_sync,
    run_convergence_job,
    run_form4_poll,
)
from .filing_diff import compute_filing_diff
from .formula import evaluate_formula, validate_formula
from .prices import backfill_prices
from .sec_facts import backfill_facts
from .snapshot import (
    build_snapshot,
    get_latest_snapshot_meta,
    load_latest_snapshot_df,
)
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

    p_f4 = sub.add_parser("poll-form4", help="Poll EDGAR Form 4 insider filings")
    p_f4.add_argument("--limit", type=int, default=100)

    p_13f = sub.add_parser("sync-13f", help="Sync curated 13F super investor holdings")
    p_13f.add_argument("--quarters", type=int, default=2)

    p_cong = sub.add_parser("sync-congress", help="Sync provider-gated Congress trades")
    p_cong.add_argument("--limit", type=int, default=200)

    p_conv = sub.add_parser(
        "compute-convergence", help="Compute 60d convergence scores"
    )
    p_conv.add_argument("--date", type=str, default=None, help="YYYY-MM-DD")

    p_bm = sub.add_parser("build-benchmarks", help="Build SPY and T-bill benchmarks")
    p_bm.add_argument("--years", type=int, default=20)

    p_pit = sub.add_parser(
        "build-pit-store", help="Build monthly PIT partitions for backtesting"
    )
    p_pit.add_argument("--start-date", type=str, default=None, help="YYYY-MM-DD")
    p_pit.add_argument("--end-date", type=str, default=None, help="YYYY-MM-DD")

    p_fdiff = sub.add_parser(
        "filing-diff", help="Diff consecutive 10-K/10-Q filings for red flags"
    )
    p_fdiff.add_argument("symbol", type=str)
    p_fdiff.add_argument("--form", type=str, default="10-K", choices=["10-K", "10-Q"])
    p_fdiff.add_argument("--summarize", action="store_true")

    p_form = sub.add_parser(
        "eval-formula", help="Validate and preview a formula against latest snapshot"
    )
    p_form.add_argument("expression", type=str)
    p_form.add_argument("--top", type=int, default=10)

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

    if args.command == "poll-form4":
        print(json.dumps(run_form4_poll(limit=args.limit), indent=2))
        return 0

    if args.command == "sync-13f":
        print(json.dumps(run_13f_sync(quarters=args.quarters), indent=2))
        return 0

    if args.command == "sync-congress":
        print(json.dumps(run_congress_sync(limit=args.limit), indent=2))
        return 0

    if args.command == "compute-convergence":
        print(
            json.dumps(run_convergence_job(as_of_date=_parse_date(args.date)), indent=2)
        )
        return 0

    if args.command == "build-benchmarks":
        bm = build_benchmarks(years=args.years)
        print(json.dumps({"rows": len(bm)}, indent=2))
        return 0

    if args.command == "build-pit-store":
        res = build_pit_monthly_partitions(
            start_date=_parse_date(args.start_date),
            end_date=_parse_date(args.end_date),
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "filing-diff":
        res = compute_filing_diff(
            args.symbol, form_type=args.form, summarize=bool(args.summarize)
        )
        print(
            json.dumps(
                {
                    "symbol": res["symbol"],
                    "form_type": res["form_type"],
                    "risk_delta_level": res["risk_delta_level"],
                    "red_flag_counts": res["red_flag_counts"],
                    "red_flags": res["red_flags"][:15],
                    "ai_summary": res.get("ai_summary"),
                },
                indent=2,
            )
        )
        return 0

    if args.command == "eval-formula":
        v = validate_formula(args.expression)
        df, _ = load_latest_snapshot_df()
        series = evaluate_formula(v.expression, df)
        out_df = df[["ticker", "name"]].copy()
        out_df["value"] = series
        top_df = (
            out_df.dropna(subset=["value"])
            .sort_values("value", ascending=False)
            .head(args.top)
        )
        print(
            json.dumps(
                {
                    "expression": v.expression,
                    "referenced_metrics": v.referenced_metrics,
                    "top": top_df.to_dict(orient="records"),
                },
                indent=2,
            )
        )
        return 0

    return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
