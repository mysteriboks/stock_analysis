"""Read-only quantitative ranking and forensic summary builder for CrewAI prompts."""

from __future__ import annotations

import math
from pathlib import Path
from typing import List, Optional, Tuple

import pandas as pd

from ..snapshot import load_latest_snapshot_df
from .engine import score_universe
from .presets import get_preset

_FALLBACK_MSG = "Quant snapshot not available."
_PRESET_LABELS: Tuple[Tuple[str, str], ...] = (
    ("weighted_ranking", "Weighted Ranking"),
    ("zscore_composite", "Z-Score Composite"),
    ("magic_formula", "Magic Formula"),
)
_KEY_METRICS: Tuple[Tuple[str, str, str], ...] = (
    ("pe_ratio", "P/E (TTM)", "x"),
    ("ev_to_ebitda", "EV/EBITDA", "x"),
    ("fcf_yield", "FCF Yield", "%"),
    ("roic", "ROIC", "%"),
    ("gross_margin", "Gross Margin", "%"),
    ("debt_to_equity", "Debt/Equity", "x"),
    ("revenue_growth_1y", "1Y Revenue Growth", "%"),
    ("momentum_12m_1m", "12M-1M Momentum", "%"),
)
_MAX_CHARS = 2000


def _fmt_val(val: object, unit: str) -> Optional[str]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if unit == "%":
        return f"{f * 100:.1f}%"
    if unit == "x":
        return f"{f:.2f}x"
    return f"{f:.2f}"


def _format_forensics(row: pd.Series) -> str:
    parts: List[str] = []
    pf = row.get("piotroski_f")
    if pf is not None and pd.notna(pf):
        pf_i = int(pf)
        band = "strong" if pf_i >= 7 else ("weak" if pf_i <= 3 else "moderate")
        parts.append(f"Piotroski F-Score {pf_i}/9 ({band})")

    az = row.get("altman_z")
    if az is not None and pd.notna(az) and math.isfinite(float(az)):
        az_f = float(az)
        zone = (
            "safe zone"
            if az_f >= 2.99
            else ("distress zone" if az_f < 1.81 else "grey zone")
        )
        parts.append(f"Altman Z-Score {az_f:.2f} ({zone})")

    bm = row.get("beneish_m")
    if bm is not None and pd.notna(bm) and math.isfinite(float(bm)):
        bm_f = float(bm)
        flag = (
            "elevated manipulation flag (> -1.78)"
            if bm_f > -1.78
            else "low manipulation risk (<= -1.78)"
        )
        parts.append(f"Beneish M-Score {bm_f:.2f} ({flag})")

    return "; ".join(parts)


def build_quant_prompt_block(symbol: str, *, data_dir: Optional[Path] = None) -> str:
    """Build a compact cross-sectional ranking & forensic summary for *symbol*.

    Returns ``"Quant snapshot not available."`` when no validated snapshot
    exists or *symbol* is absent from the tracked universe.
    """
    sym = symbol.strip().upper()
    if not sym:
        return _FALLBACK_MSG

    try:
        df, meta = load_latest_snapshot_df(data_dir=data_dir)
    except Exception:
        return _FALLBACK_MSG

    if df.empty or "ticker" not in df.columns:
        return _FALLBACK_MSG

    tickers_upper = df["ticker"].astype(str).str.upper()
    matches = df.index[tickers_upper == sym].tolist()
    if not matches:
        return _FALLBACK_MSG

    row = df.iloc[matches[0]]
    as_of = meta.get("date") or "latest"
    universe_n = len(df)

    # Multi-preset cross-sectional rankings
    rank_lines: List[str] = []
    for preset_id, label in _PRESET_LABELS:
        try:
            spec = get_preset(preset_id)
            res = score_universe(df, spec)
            sdf = res.scored_df
            hit = sdf.index[sdf["ticker"].astype(str).str.upper() == sym].tolist()
            if not hit:
                continue
            srow = sdf.iloc[hit[0]]
            rk = int(srow["rank"])
            tot = len(sdf)
            sc = float(srow["composite_score"])
            pct = max(1, int(round((1.0 - (rk - 1) / max(tot, 1)) * 100)))
            rank_lines.append(
                f"{label}: score {sc:.1f}/100, rank #{rk} of {tot} ({pct}th percentile)"
            )
        except Exception:
            continue

    forensic_line = _format_forensics(row)

    # Key metrics vs universe medians
    metric_parts: List[str] = []
    for col, label, unit in _KEY_METRICS:
        if col not in df.columns:
            continue
        val_str = _fmt_val(row.get(col), unit)
        if val_str is None:
            continue
        series = pd.to_numeric(df[col], errors="coerce").dropna()
        med_str = _fmt_val(series.median(), unit) if not series.empty else None
        if med_str is not None:
            metric_parts.append(f"{label} {val_str} (universe median {med_str})")
        else:
            metric_parts.append(f"{label} {val_str}")

    lines: List[str] = [
        f"Quantitative Universe Snapshot for {sym} "
        f"(as of {as_of}, {universe_n} tracked equities):",
    ]
    if rank_lines:
        lines.append("- Multi-Factor Rankings: " + "; ".join(rank_lines) + ".")
    if forensic_line:
        lines.append(f"- Forensic Quality Checks: {forensic_line}.")
    if metric_parts:
        lines.append(
            "- Key Fundamentals vs. Universe Median: " + "; ".join(metric_parts) + "."
        )

    text = "\n".join(lines)
    if len(text) > _MAX_CHARS:
        text = text[: _MAX_CHARS - 3].rstrip() + "..."
    return text
