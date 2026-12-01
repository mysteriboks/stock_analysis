"""Deterministic trailing-twelve-month (TTM) financial statement builder."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import yaml

_DEFAULT_TAGS_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "xbrl_tags.yaml"
)

_MIN_Q_DAYS = 70
_MAX_Q_DAYS = 115
_MIN_FY_DAYS = 330
_MAX_FY_DAYS = 390


def load_xbrl_tag_aliases(
    path: Optional[Path] = None,
) -> Dict[str, Dict[str, List[str]]]:
    """Load canonical duration/instant XBRL tag aliases from YAML."""
    target = path or _DEFAULT_TAGS_PATH
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return {
        "duration_items": dict(data.get("duration_items") or {}),
        "instant_items": dict(data.get("instant_items") or {}),
    }


def _select_quarterly_window(
    tag_df: pd.DataFrame, end_cutoff: date
) -> Optional[Tuple[float, date]]:
    """Sum 4 non-overlapping quarters <= *end_cutoff*, deriving Q4 from FY if needed."""
    scoped = tag_df[tag_df["period_end"] <= end_cutoff].copy()
    if scoped.empty or "period_start" not in scoped.columns:
        return None
    scoped = scoped[scoped["period_start"].notna()].copy()
    if scoped.empty:
        return None

    scoped["_days"] = scoped.apply(
        lambda r: (r["period_end"] - r["period_start"]).days, axis=1
    )

    quarters = scoped[
        (scoped["_days"] >= _MIN_Q_DAYS) & (scoped["_days"] <= _MAX_Q_DAYS)
    ].sort_values(by=["period_end", "filed"], ascending=[False, False])
    quarters = quarters.drop_duplicates(
        subset=["period_start", "period_end"], keep="first"
    )

    annuals = scoped[
        (scoped["_days"] >= _MIN_FY_DAYS) & (scoped["_days"] <= _MAX_FY_DAYS)
    ].sort_values(by=["period_end", "filed"], ascending=[False, False])
    annuals = annuals.drop_duplicates(
        subset=["period_start", "period_end"], keep="first"
    )

    # Synthesize Q4 when an annual FY covers Q1..Q3 but Q4 wasn't filed separately.
    q_rows: List[Tuple[date, date, float]] = [
        (r["period_start"], r["period_end"], float(r["value"]))
        for r in quarters.to_dict(orient="records")
    ]

    for fy in annuals.to_dict(orient="records"):
        fy_start: date = fy["period_start"]
        fy_end: date = fy["period_end"]
        fy_val = float(fy["value"])
        # Check whether a standalone Q4 ending near fy_end already exists.
        has_q4 = any(abs((qe - fy_end).days) <= 7 for _, qe, _ in q_rows)
        if has_q4:
            continue
        inner_qs = [
            (qs, qe, val)
            for qs, qe, val in q_rows
            if qs >= fy_start - timedelta(days=7) and qe < fy_end - timedelta(days=60)
        ]
        if len(inner_qs) >= 3:
            # Take the 3 latest non-overlapping quarters inside this FY.
            inner_sorted = sorted(inner_qs, key=lambda x: x[1], reverse=True)
            picked: List[Tuple[date, date, float]] = []
            for qs, qe, val in inner_sorted:
                if not picked or qe <= picked[-1][0] + timedelta(days=5):
                    picked.append((qs, qe, val))
                if len(picked) == 3:
                    break
            if len(picked) == 3:
                q4_start = max(pe for _, pe, _ in picked) + timedelta(days=1)
                q4_val = fy_val - sum(v for _, _, v in picked)
                q_rows.append((q4_start, fy_end, q4_val))

    q_rows.sort(key=lambda x: x[1], reverse=True)
    selected: List[Tuple[date, date, float]] = []
    for qs, qe, val in q_rows:
        if not selected:
            selected.append((qs, qe, val))
        else:
            prev_start = selected[-1][0]
            # Must precede previous quarter with small tolerance and no huge gap.
            gap = (prev_start - qe).days
            if -5 <= gap <= 20:
                selected.append((qs, qe, val))
        if len(selected) == 4:
            break

    if len(selected) == 4:
        return float(sum(v for _, _, v in selected)), selected[0][1]

    # Fallback: if there are no 4 quarters, check latest FY ending <= end_cutoff.
    if not annuals.empty:
        latest_fy = annuals.iloc[0]
        if not selected or latest_fy["period_end"] >= selected[0][1]:
            return float(latest_fy["value"]), latest_fy["period_end"]

    return None


def _select_instant_value(
    tag_df: pd.DataFrame, end_cutoff: date
) -> Optional[Tuple[float, date]]:
    scoped = tag_df[tag_df["period_end"] <= end_cutoff].copy()
    if scoped.empty:
        return None
    if "period_start" in scoped.columns:
        instants = scoped[scoped["period_start"].isna()]
        if not instants.empty:
            scoped = instants
    scoped = scoped.sort_values(by=["period_end", "filed"], ascending=[False, False])
    row = scoped.iloc[0]
    return float(row["value"]), row["period_end"]


def compute_ttm(
    facts_df: pd.DataFrame,
    as_of_date: date,
    tag_aliases: Optional[Dict[str, Dict[str, List[str]]]] = None,
) -> Dict[str, Any]:
    """Compute current and prior-year TTM financials from PIT facts."""
    aliases = tag_aliases or load_xbrl_tag_aliases()
    duration_map = aliases.get("duration_items", {})
    instant_map = aliases.get("instant_items", {})

    if facts_df.empty:
        return {"current": {}, "prior": {}, "latest_filing_date": None}

    # Defense in depth: enforce D+1 PIT visibility even on caller-provided frames.
    if "filed" in facts_df.columns:
        df = facts_df[facts_df["filed"] < as_of_date].copy()
    else:
        df = facts_df.copy()

    if df.empty:
        return {"current": {}, "prior": {}, "latest_filing_date": None}

    latest_filing_date: Optional[date] = None
    if "filed" in df.columns and not df["filed"].dropna().empty:
        raw_max = df["filed"].max()
        latest_filing_date = raw_max.date() if hasattr(raw_max, "date") else raw_max

    current: Dict[str, float] = {}
    prior: Dict[str, float] = {}

    for metric_name, candidate_tags in duration_map.items():
        for tag in candidate_tags:
            sub = df[df["tag"] == tag]
            if sub.empty:
                continue
            curr_res = _select_quarterly_window(sub, as_of_date)
            if curr_res is not None:
                curr_val, latest_end = curr_res
                current[metric_name] = curr_val
                prev_res = _select_quarterly_window(
                    sub, latest_end - timedelta(days=300)
                )
                if prev_res is not None:
                    prior[metric_name] = prev_res[0]
                break

    for metric_name, candidate_tags in instant_map.items():
        for tag in candidate_tags:
            sub = df[df["tag"] == tag]
            if sub.empty:
                continue
            res = _select_instant_value(sub, as_of_date)
            if res is not None:
                val, latest_end = res
                current[metric_name] = val
                prev_res = _select_instant_value(sub, latest_end - timedelta(days=300))
                if prev_res is not None:
                    prior[metric_name] = prev_res[0]
                break

    return {
        "current": current,
        "prior": prior,
        "latest_filing_date": latest_filing_date,
    }
