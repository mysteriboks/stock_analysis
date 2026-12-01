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
    if tag_df.empty or "period_start" not in tag_df.columns:
        return None

    q_best: Dict[Tuple[date, date], Tuple[date, float]] = {}
    fy_best: Dict[Tuple[date, date], Tuple[date, float]] = {}
    has_filed = "filed" in tag_df.columns
    filed_col = tag_df["filed"] if has_filed else [date.min] * len(tag_df)

    for ps, pe, fl, val in zip(
        tag_df["period_start"],
        tag_df["period_end"],
        filed_col,
        tag_df["value"],
    ):
        if ps is None or pd.isna(ps) or pe is None or pd.isna(pe):
            continue
        if pe > end_cutoff:
            continue
        days = (pe - ps).days
        fl_d = fl if fl is not None and not pd.isna(fl) else date.min
        fval = float(val)
        key = (ps, pe)
        if _MIN_Q_DAYS <= days <= _MAX_Q_DAYS:
            prev = q_best.get(key)
            if prev is None or fl_d > prev[0]:
                q_best[key] = (fl_d, fval)
        elif _MIN_FY_DAYS <= days <= _MAX_FY_DAYS:
            prev = fy_best.get(key)
            if prev is None or fl_d > prev[0]:
                fy_best[key] = (fl_d, fval)

    if not q_best and not fy_best:
        return None

    q_rows: List[Tuple[date, date, float]] = [
        (ps, pe, v) for (ps, pe), (_, v) in q_best.items()
    ]
    annuals_sorted = sorted(
        ((ps, pe, v) for (ps, pe), (_, v) in fy_best.items()),
        key=lambda x: x[1],
        reverse=True,
    )

    # Synthesize Q4 when an annual FY covers Q1..Q3 but Q4 wasn't filed separately.
    for fy_start, fy_end, fy_val in annuals_sorted:
        if any(abs((qe - fy_end).days) <= 7 for _, qe, _ in q_rows):
            continue
        inner_qs = [
            (qs, qe, val)
            for qs, qe, val in q_rows
            if qs >= fy_start - timedelta(days=7) and qe < fy_end - timedelta(days=60)
        ]
        if len(inner_qs) >= 3:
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
            gap = (prev_start - qe).days
            if -5 <= gap <= 20:
                selected.append((qs, qe, val))
        if len(selected) == 4:
            break

    if len(selected) == 4:
        return float(sum(v for _, _, v in selected)), selected[0][1]

    if annuals_sorted:
        _, fy_end, fy_val = annuals_sorted[0]
        if not selected or fy_end >= selected[0][1]:
            return float(fy_val), fy_end

    return None


def _select_instant_value(
    tag_df: pd.DataFrame, end_cutoff: date
) -> Optional[Tuple[float, date]]:
    if tag_df.empty:
        return None
    has_ps = "period_start" in tag_df.columns
    has_filed = "filed" in tag_df.columns
    ps_col = tag_df["period_start"] if has_ps else [None] * len(tag_df)
    filed_col = tag_df["filed"] if has_filed else [date.min] * len(tag_df)

    best_instant: Optional[Tuple[date, date, float]] = None
    best_any: Optional[Tuple[date, date, float]] = None
    for ps, pe, fl, val in zip(
        ps_col, tag_df["period_end"], filed_col, tag_df["value"]
    ):
        if pe is None or pd.isna(pe) or pe > end_cutoff:
            continue
        fl_d = fl if fl is not None and not pd.isna(fl) else date.min
        cand = (pe, fl_d, float(val))
        if ps is None or pd.isna(ps):
            if best_instant is None or cand[:2] > best_instant[:2]:
                best_instant = cand
        if best_any is None or cand[:2] > best_any[:2]:
            best_any = cand

    chosen = best_instant or best_any
    return (chosen[2], chosen[0]) if chosen is not None else None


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

    by_tag = {str(t): grp for t, grp in df.groupby("tag", sort=False)}
    current: Dict[str, float] = {}
    prior: Dict[str, float] = {}

    for metric_name, candidate_tags in duration_map.items():
        for tag in candidate_tags:
            sub = by_tag.get(tag)
            if sub is None or sub.empty:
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
            sub = by_tag.get(tag)
            if sub is None or sub.empty:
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
