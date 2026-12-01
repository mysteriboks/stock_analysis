"""Vectorized multi-factor scoring, auditability, and model comparison engine."""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from ..metrics import MetricDef, load_metric_registry
from .normalize import normalize_series, percentile_rank
from .schemas import (
    AuditResponse,
    CompareItem,
    CompareModelsResponse,
    MetricBreakdown,
    ScoringModelSpec,
    UniverseFilter,
)

_FORENSIC_META: Dict[str, Tuple[str, str, str]] = {
    "piotroski_f": (
        "Piotroski F-Score",
        "financial_health",
        "9-point accounting strength score (0-9)",
    ),
    "altman_z": (
        "Altman Z-Score",
        "financial_health",
        "1.2*X1 + 1.4*X2 + 3.3*X3 + 0.6*X4 + 1.0*X5",
    ),
    "beneish_m": (
        "Beneish M-Score",
        "financial_health",
        "8-variable earnings manipulation detector (flag > -1.78)",
    ),
}


@dataclass
class ScoreResult:
    """Internal result bundle returned by :func:`score_universe`."""

    scored_df: pd.DataFrame
    total_universe: int
    filtered_count: int
    elapsed_ms: float
    subscores: Dict[str, pd.Series]
    effective_weights: np.ndarray
    factor_ids: List[str]
    factor_directions: Dict[str, str]
    factor_weights: Dict[str, float]
    two_stage_applied: bool = False


def _parse_sic_num(series: pd.Series) -> pd.Series:
    cleaned = series.fillna("").astype(str).str.extract(r"(\d+)", expand=False)
    return pd.to_numeric(cleaned, errors="coerce")


def _sic_exclusion_mask(df: pd.DataFrame, exclude_sics: Sequence[str]) -> pd.Series:
    keep = pd.Series(True, index=df.index)
    if not exclude_sics or "sic" not in df.columns or df.empty:
        return keep
    sic_nums = _parse_sic_num(df["sic"])
    for spec in exclude_sics:
        text = str(spec).strip()
        if "-" in text:
            lo_s, hi_s = text.split("-", 1)
            try:
                lo, hi = int(lo_s), int(hi_s)
                keep &= ~((sic_nums >= lo) & (sic_nums <= hi))
            except ValueError:
                continue
        else:
            try:
                code = int(text)
                keep &= sic_nums != code
            except ValueError:
                continue
    return keep


def _apply_single_filter(df: pd.DataFrame, flt: UniverseFilter) -> pd.Series:
    if flt.field not in df.columns:
        return pd.Series(False, index=df.index)

    col = df[flt.field]
    if flt.field == "indices":
        targets = (
            [str(x).strip().upper() for x in flt.value]
            if isinstance(flt.value, (list, tuple, set))
            else [str(flt.value).strip().upper()]
        )
        tokens_series = col.fillna("").astype(str).str.upper().str.split(",")
        if flt.op in {"eq", "in"}:
            return tokens_series.map(
                lambda toks: any(t.strip() in targets for t in toks if t.strip())
            )
        return pd.Series(True, index=df.index)

    if flt.op in {"gt", "gte", "lt", "lte", "between"}:
        num = pd.to_numeric(col, errors="coerce")
        if flt.op == "gt":
            return num > float(flt.value)
        if flt.op == "gte":
            return num >= float(flt.value)
        if flt.op == "lt":
            return num < float(flt.value)
        if flt.op == "lte":
            return num <= float(flt.value)
        lo, hi = float(flt.value[0]), float(flt.value[1])
        return (num >= lo) & (num <= hi)

    if flt.op == "eq":
        if isinstance(flt.value, (int, float)) and not isinstance(flt.value, bool):
            return pd.to_numeric(col, errors="coerce") == float(flt.value)
        return col.fillna("").astype(str).str.upper() == str(flt.value).strip().upper()

    if flt.op == "in":
        if all(
            isinstance(v, (int, float)) and not isinstance(v, bool) for v in flt.value
        ):
            vals = {float(v) for v in flt.value}
            return pd.to_numeric(col, errors="coerce").isin(vals)
        vals_str = {str(v).strip().upper() for v in flt.value}
        return col.fillna("").astype(str).str.upper().isin(vals_str)

    return pd.Series(True, index=df.index)


def apply_filters(
    df: pd.DataFrame,
    filters: Sequence[UniverseFilter] = (),
    exclude_sics: Sequence[str] = (),
) -> pd.DataFrame:
    """Apply universe filters and SIC exclusions strictly before normalization."""
    if df.empty:
        return df.copy()
    mask = _sic_exclusion_mask(df, exclude_sics)
    for flt in filters:
        mask &= _apply_single_filter(df, flt)
    return df[mask].reset_index(drop=True)


def _compute_composite_matrix(
    sub_mat: np.ndarray,
    weights: np.ndarray,
    method: str,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute composite scores and effective weights cleanly with NumPy."""
    valid = np.isfinite(sub_mat)
    raw_w = valid * weights[None, :]
    row_sums = raw_w.sum(axis=1, keepdims=True)
    has_any = row_sums[:, 0] > 0.0

    safe_sums = np.where(row_sums > 0.0, row_sums, 1.0)
    eff_w = raw_w / safe_sums

    if method == "geometric_mean":
        floored = np.maximum(np.where(valid, sub_mat, 1.0), 1.0)
        log_terms = np.where(valid, np.log(floored) * eff_w, 0.0)
        log_comp = log_terms.sum(axis=1)
        comp = np.where(has_any, np.exp(log_comp), np.nan)
    else:
        comp = np.where(
            has_any,
            np.where(valid, sub_mat, 0.0).__mul__(eff_w).sum(axis=1),
            np.nan,
        )
    return comp, eff_w, has_any


def score_universe(
    snapshot_df: pd.DataFrame,
    model: ScoringModelSpec,
    *,
    filters: Optional[Sequence[UniverseFilter]] = None,
    missing_policy: Optional[str] = None,
    sector_neutral: Optional[bool] = None,
) -> ScoreResult:
    """Filter, normalize, and score *snapshot_df* using *model*."""
    t0 = time.perf_counter()
    total_universe = len(snapshot_df)
    combined_filters = list(model.filters) + list(filters or [])
    policy = missing_policy or model.missing_policy
    use_sector = model.sector_neutral if sector_neutral is None else sector_neutral

    filtered_df = apply_filters(
        snapshot_df, combined_filters, exclude_sics=model.exclude_sics
    )
    filtered_count = len(filtered_df)

    factor_ids = [f.metric_id for f in model.factors]
    factor_dirs = {f.metric_id: f.direction for f in model.factors}
    raw_weights = np.array([float(f.weight) for f in model.factors], dtype="float64")
    norm_weights = raw_weights / raw_weights.sum()
    factor_weights = {mid: float(w) for mid, w in zip(factor_ids, norm_weights)}

    if filtered_df.empty:
        empty = filtered_df.copy()
        empty["composite_score"] = pd.Series(dtype="float64")
        empty["rank"] = pd.Series(dtype="int64")
        empty["missing_count"] = pd.Series(dtype="int64")
        return ScoreResult(
            scored_df=empty,
            total_universe=total_universe,
            filtered_count=0,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            subscores={},
            effective_weights=np.empty((0, len(factor_ids))),
            factor_ids=factor_ids,
            factor_directions=factor_dirs,
            factor_weights=factor_weights,
        )

    # Ensure every factor column exists as float64 (missing column -> NaN).
    work = filtered_df.copy()
    for mid in factor_ids:
        if mid in work.columns:
            work[mid] = pd.to_numeric(work[mid], errors="coerce").astype("float64")
        else:
            work[mid] = np.nan

    raw_mat = work[factor_ids].to_numpy(dtype="float64")
    finite_mask = np.isfinite(raw_mat)
    missing_counts = (~finite_mask).sum(axis=1)

    if policy == "exclude":
        keep_mask = missing_counts == 0
    else:
        keep_mask = finite_mask.any(axis=1)

    if model.two_stage_top_pct and model.second_stage_metric:
        sec_col = model.second_stage_metric
        sec_vals = (
            pd.to_numeric(work[sec_col], errors="coerce").to_numpy(dtype="float64")
            if sec_col in work.columns
            else np.full(len(work), np.nan)
        )
        keep_mask &= np.isfinite(sec_vals)

    work = work[keep_mask].reset_index(drop=True)
    missing_counts = missing_counts[keep_mask]

    if work.empty:
        work["composite_score"] = pd.Series(dtype="float64")
        work["rank"] = pd.Series(dtype="int64")
        work["missing_count"] = pd.Series(dtype="int64")
        return ScoreResult(
            scored_df=work,
            total_universe=total_universe,
            filtered_count=filtered_count,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            subscores={},
            effective_weights=np.empty((0, len(factor_ids))),
            factor_ids=factor_ids,
            factor_directions=factor_dirs,
            factor_weights=factor_weights,
        )

    sector_series = work["sic"] if (use_sector and "sic" in work.columns) else None
    subscores: Dict[str, pd.Series] = {}
    sub_cols: List[np.ndarray] = []
    for f in model.factors:
        normed = normalize_series(
            work[f.metric_id],
            model.method,
            f.direction,
            sector_series=sector_series,
        )
        subscores[f.metric_id] = normed
        sub_cols.append(normed.to_numpy(dtype="float64"))

    sub_mat = np.column_stack(sub_cols)
    comp, eff_w, _ = _compute_composite_matrix(sub_mat, norm_weights, model.method)

    two_stage_applied = False
    if model.two_stage_top_pct and model.second_stage_metric:
        two_stage_applied = True
        work["_stage1_score"] = comp
        n_keep = max(1, int(math.ceil(len(work) * float(model.two_stage_top_pct))))
        top_idx = (
            work.sort_values(by=["_stage1_score", "ticker"], ascending=[False, True])
            .head(n_keep)
            .index
        )
        keep_bool = work.index.isin(top_idx)
        work = work[keep_bool].reset_index(drop=True)
        missing_counts = missing_counts[keep_bool]
        subscores = {
            k: v.loc[top_idx].reset_index(drop=True) for k, v in subscores.items()
        }
        eff_w = eff_w[keep_bool]

        sec_col = model.second_stage_metric
        stage2_scores = percentile_rank(work[sec_col], direction="higher")
        subscores[sec_col] = stage2_scores
        comp = stage2_scores.to_numpy(dtype="float64")

    work["composite_score"] = np.round(comp, 4)
    work["missing_count"] = missing_counts.astype("int64")
    work = work.sort_values(
        by=["composite_score", "ticker"], ascending=[False, True], kind="mergesort"
    )
    order_idx = work.index.to_numpy()
    work = work.reset_index(drop=True)
    work["rank"] = np.arange(1, len(work) + 1, dtype="int64")

    # Align subscores & effective weights with final sorted order
    subscores = {
        k: v.iloc[order_idx].reset_index(drop=True) for k, v in subscores.items()
    }
    eff_w = eff_w[order_idx]

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return ScoreResult(
        scored_df=work,
        total_universe=total_universe,
        filtered_count=filtered_count,
        elapsed_ms=elapsed_ms,
        subscores=subscores,
        effective_weights=eff_w,
        factor_ids=factor_ids,
        factor_directions=factor_dirs,
        factor_weights=factor_weights,
        two_stage_applied=two_stage_applied,
    )


def _metric_meta_lookup() -> Dict[str, MetricDef]:
    return {m.id: m for m in load_metric_registry()}


def _clean_opt_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return round(f, 6) if math.isfinite(f) else None


def audit_symbol(
    snapshot_df: pd.DataFrame,
    symbol: str,
    model: ScoringModelSpec,
    *,
    filters: Optional[Sequence[UniverseFilter]] = None,
    missing_policy: Optional[str] = None,
    sector_neutral: Optional[bool] = None,
    snapshot_date: Optional[str] = None,
) -> AuditResponse:
    """Return full per-metric breakdown reconciling to ``composite_score``."""
    res = score_universe(
        snapshot_df,
        model,
        filters=filters,
        missing_policy=missing_policy,
        sector_neutral=sector_neutral,
    )
    sym = symbol.strip().upper()
    df = res.scored_df
    matches = df.index[df["ticker"].astype(str).str.upper() == sym].tolist()
    if not matches:
        raise LookupError(f"Symbol {sym!r} not present in scored universe")

    pos = matches[0]
    row = df.iloc[pos]
    comp = float(row["composite_score"])
    sic_prefix = str(row.get("sic") or "")[:2]
    meta_map = _metric_meta_lookup()

    def _medians(mid: str) -> Tuple[Optional[float], Optional[float]]:
        if mid not in df.columns:
            return None, None
        series = pd.to_numeric(df[mid], errors="coerce")
        univ_med = _clean_opt_float(series.median())
        sec_med = None
        if sic_prefix and "sic" in df.columns:
            sec_mask = (
                df["sic"].fillna("").astype(str).str.strip().str[:2] == sic_prefix
            )
            sec_vals = series[sec_mask].dropna()
            if not sec_vals.empty:
                sec_med = _clean_opt_float(sec_vals.median())
        return univ_med, sec_med

    breakdown: List[MetricBreakdown] = []

    if res.two_stage_applied and model.second_stage_metric:
        sec_mid = model.second_stage_metric
        mdef = meta_map.get(sec_mid)
        raw_v = _clean_opt_float(row.get(sec_mid))
        norm_v = _clean_opt_float(res.subscores[sec_mid].iloc[pos])
        univ_med, sec_med = _medians(sec_mid)
        breakdown.append(
            MetricBreakdown(
                metric_id=sec_mid,
                label=mdef.label if mdef else sec_mid,
                category=mdef.category if mdef else "technicals",
                direction="higher",
                raw_value=raw_v,
                normalized_score=round(norm_v, 4) if norm_v is not None else None,
                weight=1.0,
                effective_weight=1.0,
                weighted_points=round(comp, 4),
                universe_median=univ_med,
                sector_median=sec_med,
                formula=(
                    f"Stage 2 rank on {mdef.formula if mdef else sec_mid} "
                    f"(top {int(round((model.two_stage_top_pct or 0.1) * 100))}% "
                    "value decile)"
                ),
            )
        )
    else:
        eff_row = res.effective_weights[pos]
        if model.method == "geometric_mean":
            logs: List[float] = []
            norms: List[Optional[float]] = []
            for j, mid in enumerate(res.factor_ids):
                nv = _clean_opt_float(res.subscores[mid].iloc[pos])
                norms.append(nv)
                if nv is not None and eff_row[j] > 0:
                    logs.append(float(eff_row[j]) * math.log(max(nv, 1.0)))
                else:
                    logs.append(0.0)
            log_total = sum(logs)
            active_n = sum(1 for j in range(len(res.factor_ids)) if eff_row[j] > 0)
            pts_list = [
                (
                    round(comp * (lg / log_total), 4)
                    if log_total > 0 and eff_row[j] > 0
                    else (
                        round(comp / active_n, 4)
                        if active_n > 0 and eff_row[j] > 0
                        else 0.0
                    )
                )
                for j, lg in enumerate(logs)
            ]
        else:
            pts_list = []
            for j, mid in enumerate(res.factor_ids):
                nv = _clean_opt_float(res.subscores[mid].iloc[pos])
                pts_list.append(
                    round(float(nv) * float(eff_row[j]), 4) if nv is not None else 0.0
                )

        for j, mid in enumerate(res.factor_ids):
            mdef = meta_map.get(mid)
            fmeta = _FORENSIC_META.get(mid)
            label = mdef.label if mdef else (fmeta[0] if fmeta else mid)
            cat = mdef.category if mdef else (fmeta[1] if fmeta else "metadata")
            formula = mdef.formula if mdef else (fmeta[2] if fmeta else mid)
            raw_v = _clean_opt_float(row.get(mid))
            norm_v = _clean_opt_float(res.subscores[mid].iloc[pos])
            univ_med, sec_med = _medians(mid)
            breakdown.append(
                MetricBreakdown(
                    metric_id=mid,
                    label=label,
                    category=cat,
                    direction=res.factor_directions[mid],  # type: ignore[arg-type]
                    raw_value=raw_v,
                    normalized_score=round(norm_v, 4) if norm_v is not None else None,
                    weight=round(res.factor_weights[mid], 4),
                    effective_weight=round(float(eff_row[j]), 4),
                    weighted_points=pts_list[j],
                    universe_median=univ_med,
                    sector_median=sec_med,
                    formula=formula,
                )
            )

    forensics_raw = row.get("forensics_json")
    forensics_detail: Dict[str, Any] = {}
    if isinstance(forensics_raw, str) and forensics_raw:
        try:
            forensics_detail = json.loads(forensics_raw)
        except json.JSONDecodeError:
            forensics_detail = {}

    return AuditResponse(
        symbol=sym,
        snapshot_date=snapshot_date,
        model_name=model.name,
        method=model.method,
        composite_score=round(comp, 4),
        rank=int(row["rank"]),
        scored_count=len(df),
        breakdown=breakdown,
        forensics={
            "piotroski_f": (
                int(row["piotroski_f"]) if pd.notna(row.get("piotroski_f")) else None
            ),
            "altman_z": _clean_opt_float(row.get("altman_z")),
            "beneish_m": _clean_opt_float(row.get("beneish_m")),
            "details": forensics_detail,
        },
    )


def compare_models(
    snapshot_df: pd.DataFrame,
    model_a: ScoringModelSpec,
    model_b: ScoringModelSpec,
    *,
    filters: Optional[Sequence[UniverseFilter]] = None,
    snapshot_date: Optional[str] = None,
) -> CompareModelsResponse:
    """Compare rankings and score deltas between *model_a* and *model_b*."""
    res_a = score_universe(snapshot_df, model_a, filters=filters).scored_df
    res_b = score_universe(snapshot_df, model_b, filters=filters).scored_df

    if res_a.empty or res_b.empty:
        return CompareModelsResponse(
            snapshot_date=snapshot_date,
            model_a=model_a.name,
            model_b=model_b.name,
            total_compared=0,
            items=[],
        )

    merged = res_a[["ticker", "name", "composite_score", "rank"]].merge(
        res_b[["ticker", "composite_score", "rank"]],
        on="ticker",
        suffixes=("_a", "_b"),
    )
    items: List[CompareItem] = []
    for r in merged.to_dict(orient="records"):
        sa = float(r["composite_score_a"])
        sb = float(r["composite_score_b"])
        ra = int(r["rank_a"])
        rb = int(r["rank_b"])
        items.append(
            CompareItem(
                ticker=str(r["ticker"]),
                name=str(r["name"]),
                score_a=round(sa, 4),
                rank_a=ra,
                score_b=round(sb, 4),
                rank_b=rb,
                score_delta=round(sb - sa, 4),
                rank_delta=ra - rb,
            )
        )
    items.sort(key=lambda x: (-abs(x.rank_delta), x.rank_b))
    return CompareModelsResponse(
        snapshot_date=snapshot_date,
        model_a=model_a.name,
        model_b=model_b.name,
        total_compared=len(items),
        items=items,
    )
