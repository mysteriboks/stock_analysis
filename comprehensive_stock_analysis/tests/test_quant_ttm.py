"""Unit tests for quant.ttm (quarterly stitching, Q4 derivation, instant balances)."""

from __future__ import annotations

from datetime import date

import pandas as pd

from src.stock_analysis.quant.ttm import compute_ttm


def _row(
    tag: str,
    start: date | None,
    end: date,
    val: float,
    filed: date,
    fp: str = "Q1",
    form: str = "10-Q",
) -> dict:
    return {
        "cik": "0000320193",
        "tag": tag,
        "unit": "USD",
        "fy": end.year,
        "fp": fp,
        "form": form,
        "period_start": start,
        "period_end": end,
        "value": val,
        "filed": filed,
        "accn": f"0001-{filed.year}-0001",
    }


def test_compute_ttm_derives_q4_from_fy_and_uses_alias_fallback() -> None:
    rows = [
        # Prior year FY (for YoY prior comparison)
        _row(
            "SalesRevenueNet",
            date(2024, 1, 1),
            date(2024, 12, 31),
            400.0,
            date(2025, 2, 15),
            fp="FY",
            form="10-K",
        ),
        # Current year: Q1, Q2, Q3 + full FY (no standalone Q4 row)
        _row(
            "SalesRevenueNet",
            date(2025, 1, 1),
            date(2025, 3, 31),
            110.0,
            date(2025, 5, 1),
        ),
        _row(
            "SalesRevenueNet",
            date(2025, 4, 1),
            date(2025, 6, 30),
            120.0,
            date(2025, 8, 1),
            fp="Q2",
        ),
        _row(
            "SalesRevenueNet",
            date(2025, 7, 1),
            date(2025, 9, 30),
            130.0,
            date(2025, 11, 1),
            fp="Q3",
        ),
        _row(
            "SalesRevenueNet",
            date(2025, 1, 1),
            date(2025, 12, 31),
            500.0,
            date(2026, 2, 15),
            fp="FY",
            form="10-K",
        ),
        # Instant balance-sheet items
        _row(
            "Assets",
            None,
            date(2024, 12, 31),
            900.0,
            date(2025, 2, 15),
            fp="FY",
            form="10-K",
        ),
        _row(
            "Assets",
            None,
            date(2025, 12, 31),
            1050.0,
            date(2026, 2, 15),
            fp="FY",
            form="10-K",
        ),
    ]
    df = pd.DataFrame(rows)

    # As of 2026-02-16 (D+1 after 10-K), Q4 = 500 - (110+120+130) = 140; TTM = 500.
    res = compute_ttm(df, date(2026, 2, 16))
    assert res["current"]["revenue"] == 500.0
    assert res["prior"]["revenue"] == 400.0
    assert res["current"]["total_assets"] == 1050.0
    assert res["prior"]["total_assets"] == 900.0
    assert res["latest_filing_date"] == date(2026, 2, 15)


def test_compute_ttm_stitches_four_standalone_quarters() -> None:
    rows = [
        _row("Revenues", date(2025, 1, 1), date(2025, 3, 31), 10.0, date(2025, 5, 1)),
        _row("Revenues", date(2025, 4, 1), date(2025, 6, 30), 20.0, date(2025, 8, 1)),
        _row("Revenues", date(2025, 7, 1), date(2025, 9, 30), 30.0, date(2025, 11, 1)),
        _row("Revenues", date(2025, 10, 1), date(2025, 12, 31), 40.0, date(2026, 2, 1)),
        _row("Revenues", date(2026, 1, 1), date(2026, 3, 31), 15.0, date(2026, 5, 1)),
    ]
    df = pd.DataFrame(rows)
    res = compute_ttm(df, date(2026, 5, 2))
    # Latest 4 quarters: 20 + 30 + 40 + 15 = 105
    assert res["current"]["revenue"] == 105.0
