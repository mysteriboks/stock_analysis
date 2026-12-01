"""Natural-Language-to-Filter search engine with zero-LLM fast path.

Order of execution:
1. Deterministic fast path (exact ticker, company name, sector, or preset) —
   0 LLM calls.
2. Single schema-constrained LLM call via ``quant/llm_isolated.py`` with at most
   one Pydantic validation-repair retry.
3. Deterministic execution against the latest Parquet snapshot & SQLite
   disclosures tables, logging zero-result / failed queries to ``nl_search_log``.
"""

from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple

import pandas as pd
import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from .formula import known_metric_ids
from .llm_isolated import (
    HourlyCallLimiter,
    isolated_json_completion,
    isolated_limiter,
)
from .scoring.presets import load_presets
from .scoring.schemas import is_custom_formula_id

_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "nl_search.yaml"

_OP_TO_ENGINE = {
    ">": "gt",
    ">=": "gte",
    "<": "lt",
    "<=": "lte",
    "between": "between",
    "in": "in",
    "gt": "gt",
    "gte": "gte",
    "lt": "lt",
    "lte": "lte",
    "eq": "eq",
}

_KNOWN_SECTORS = (
    "Technology",
    "Healthcare",
    "Financial Services",
    "Consumer Cyclical",
    "Consumer Defensive",
    "Industrials",
    "Communication Services",
    "Energy",
    "Utilities",
    "Real Estate",
    "Basic Materials",
)

_SECTOR_ALIASES = {
    "tech": "Technology",
    "technology": "Technology",
    "healthcare": "Healthcare",
    "health care": "Healthcare",
    "biotech": "Healthcare",
    "financials": "Financial Services",
    "financial": "Financial Services",
    "financial services": "Financial Services",
    "banks": "Financial Services",
    "industrials": "Industrials",
    "industrial": "Industrials",
    "energy": "Energy",
    "oil": "Energy",
    "utilities": "Utilities",
    "real estate": "Real Estate",
    "reits": "Real Estate",
    "consumer defensive": "Consumer Defensive",
    "consumer staples": "Consumer Defensive",
    "staples": "Consumer Defensive",
    "consumer cyclical": "Consumer Cyclical",
    "consumer discretionary": "Consumer Cyclical",
    "communication services": "Communication Services",
    "telecom": "Communication Services",
    "basic materials": "Basic Materials",
    "materials": "Basic Materials",
}


class NLSearchValidationError(ValueError):
    """Raised when an NL query cannot be mapped to a valid FilterAST."""


class NLFilterCondition(BaseModel):
    metric_id: str
    op: Literal[">", ">=", "<", "<=", "between", "in", "gt", "gte", "lt", "lte", "eq"]
    value: Any

    @field_validator("metric_id")
    @classmethod
    def check_metric(cls, v: str) -> str:
        clean = v.strip()
        if clean not in known_metric_ids() and not is_custom_formula_id(clean):
            raise ValueError(f"Unknown metric_id: {v!r}")
        return clean

    @model_validator(mode="after")
    def check_val_shape(self) -> "NLFilterCondition":
        if self.op == "between":
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 2:
                raise ValueError("'between' requires a [low, high] pair")
        elif self.op == "in":
            if not isinstance(self.value, (list, tuple)) or not self.value:
                raise ValueError("'in' requires a non-empty list")
        return self


class TrackerConditions(BaseModel):
    net_insider_buy_90d_min: Optional[float] = None
    congress_buy_60d: bool = False
    super_investor_holders_min: Optional[int] = Field(default=None, ge=1)
    convergence_score_min: Optional[int] = Field(default=None, ge=1, le=4)


class FilterAST(BaseModel):
    intent: Literal["filter", "ticker_lookup", "preset"] = "filter"
    tickers: List[str] = Field(default_factory=list)
    preset_id: Optional[str] = None
    sectors: List[str] = Field(default_factory=list)
    conditions: List[NLFilterCondition] = Field(default_factory=list)
    tracker_conditions: TrackerConditions = Field(default_factory=TrackerConditions)
    sort_by: Optional[str] = None
    sort_dir: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=50, ge=1, le=500)
    explanation: str = ""

    @field_validator("preset_id")
    @classmethod
    def check_preset(cls, v: Optional[str]) -> Optional[str]:
        if v is None or not str(v).strip():
            return None
        clean = str(v).strip()
        presets = load_presets()
        if clean not in presets:
            raise ValueError(f"Unknown preset_id: {v!r}")
        return clean

    @field_validator("tickers")
    @classmethod
    def norm_tickers(cls, v: List[str]) -> List[str]:
        return [t.strip().upper() for t in v if str(t).strip()]


@lru_cache(maxsize=1)
def _load_nl_prompts() -> Dict[str, str]:
    with _CONFIG_PATH.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return {
        "system_prompt": str(data.get("system_prompt") or ""),
        "repair_prompt": str(data.get("repair_prompt") or ""),
    }


def _strip_json_fences(raw: str) -> str:
    txt = raw.strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", txt)
        txt = re.sub(r"\s*```$", "", txt)
    return txt.strip()


def try_fast_path(
    query: str,
    snapshot_df: Optional[pd.DataFrame] = None,
) -> Optional[FilterAST]:
    """Deterministic zero-LLM matching for tickers, names, sectors, and presets."""
    q = (query or "").strip()
    if not q:
        return None
    q_low = q.lower()
    q_up = q.upper()

    # 1. Preset exact id, slug, or name match
    presets = load_presets()
    for pid, spec in presets.items():
        pid_words = pid.lower().replace("_", " ")
        if (
            q_low == pid.lower()
            or q_low == pid_words
            or q_low == spec.name.lower()
            or (len(q_low) >= 6 and q_low in spec.name.lower())
        ):
            return FilterAST(
                intent="preset",
                preset_id=pid,
                explanation=f"Preset screen: {spec.name}",
            )

    # 2. Sector alias match
    if q_low in _SECTOR_ALIASES:
        sec = _SECTOR_ALIASES[q_low]
        return FilterAST(
            intent="filter",
            sectors=[sec],
            explanation=f"Sector filter: {sec}",
        )

    # 3. Exact ticker or exact/unique company name match against snapshot
    if snapshot_df is not None and not snapshot_df.empty:
        if "ticker" in snapshot_df.columns:
            tickers = set(snapshot_df["ticker"].astype(str).str.upper())
            # Single ticker or comma/space-separated ticker list (e.g. "AAPL, MSFT")
            tokens = [t for t in re.split(r"[\s,]+", q_up) if t]
            if tokens and all(t in tickers for t in tokens):
                return FilterAST(
                    intent="ticker_lookup",
                    tickers=tokens,
                    explanation=f"Ticker lookup: {', '.join(tokens)}",
                )
        if "name" in snapshot_df.columns and len(q_low) >= 3:
            names = snapshot_df["name"].astype(str)
            exact = snapshot_df[names.str.lower() == q_low]
            if not exact.empty:
                syms = exact["ticker"].astype(str).str.upper().tolist()[:5]
                return FilterAST(
                    intent="ticker_lookup",
                    tickers=syms,
                    explanation=f"Company match: {q}",
                )
            starts = snapshot_df[names.str.lower().str.startswith(q_low)]
            if len(starts) == 1:
                sym = str(starts["ticker"].iloc[0]).upper()
                return FilterAST(
                    intent="ticker_lookup",
                    tickers=[sym],
                    explanation=f"Company match: {starts['name'].iloc[0]} ({sym})",
                )

    return None


def parse_nl_query(
    query: str,
    *,
    snapshot_df: Optional[pd.DataFrame] = None,
    limiter: Optional[HourlyCallLimiter] = None,
    completion_fn: Any = None,
) -> Tuple[FilterAST, str]:
    """Parse ``query`` into ``(FilterAST, path)`` where path is fast_path or llm."""
    q = (query or "").strip()
    if not q:
        raise NLSearchValidationError("Search query cannot be empty.")

    fast = try_fast_path(q, snapshot_df=snapshot_df)
    if fast is not None:
        return fast, "fast_path"

    prompts = _load_nl_prompts()
    metric_list = ", ".join(sorted(known_metric_ids())[:80])
    preset_list = ", ".join(sorted(load_presets().keys()))
    sys_prompt = (
        prompts["system_prompt"]
        .replace("{metrics}", metric_list)
        .replace("{presets}", preset_list)
    )

    caller = completion_fn or isolated_json_completion
    active_limiter = limiter or isolated_limiter

    def _call(u_prompt: str) -> str:
        if completion_fn is not None:
            return str(caller(sys_prompt, u_prompt))
        return caller(sys_prompt, u_prompt, limiter=active_limiter)

    raw1 = _call(q)
    try:
        data1 = json.loads(_strip_json_fences(raw1))
        return FilterAST.model_validate(data1), "llm"
    except (json.JSONDecodeError, ValidationError, TypeError) as err1:
        repair_user = prompts["repair_prompt"].format(
            error=str(err1),
            query=q,
            previous_output=raw1[:1500],
        )
        raw2 = _call(repair_user)
        try:
            data2 = json.loads(_strip_json_fences(raw2))
            return FilterAST.model_validate(data2), "llm"
        except (json.JSONDecodeError, ValidationError, TypeError) as err2:
            raise NLSearchValidationError(
                f"Could not parse query into valid screen filters: {err2}"
            ) from err2


def ast_to_chips(ast: FilterAST) -> List[Dict[str, Any]]:
    """Convert a ``FilterAST`` into UI-friendly removable filter chips."""
    chips: List[Dict[str, Any]] = []
    if ast.preset_id:
        chips.append(
            {
                "kind": "preset",
                "field": "preset_id",
                "label": f"Preset: {ast.preset_id}",
                "value": ast.preset_id,
            }
        )
    for t in ast.tickers:
        chips.append(
            {"kind": "ticker", "field": "ticker", "label": f"Ticker: {t}", "value": t}
        )
    for sec in ast.sectors:
        chips.append(
            {
                "kind": "sector",
                "field": "sector",
                "label": f"Sector: {sec}",
                "value": sec,
            }
        )
    for c in ast.conditions:
        chips.append(
            {
                "kind": "condition",
                "field": c.metric_id,
                "op": _OP_TO_ENGINE.get(c.op, c.op),
                "label": f"{c.metric_id} {c.op} {c.value}",
                "value": c.value,
            }
        )
    tc = ast.tracker_conditions
    if tc.net_insider_buy_90d_min is not None:
        chips.append(
            {
                "kind": "tracker",
                "field": "net_insider_buy_90d",
                "op": "gte",
                "label": f"Insider 90d Net >= ${tc.net_insider_buy_90d_min:,.0f}",
                "value": tc.net_insider_buy_90d_min,
            }
        )
    if tc.congress_buy_60d:
        chips.append(
            {
                "kind": "tracker",
                "field": "congress_buy_60d",
                "op": "eq",
                "label": "Congress Buy (60d)",
                "value": True,
            }
        )
    if tc.super_investor_holders_min is not None:
        chips.append(
            {
                "kind": "tracker",
                "field": "super_investor_holders",
                "op": "gte",
                "label": f"Super Investors >= {tc.super_investor_holders_min}",
                "value": tc.super_investor_holders_min,
            }
        )
    if tc.convergence_score_min is not None:
        chips.append(
            {
                "kind": "tracker",
                "field": "convergence_score",
                "op": "gte",
                "label": f"Convergence >= {tc.convergence_score_min}/4",
                "value": tc.convergence_score_min,
            }
        )
    return chips


def execute_nl_search(
    query: str,
    snapshot_df: pd.DataFrame,
    *,
    limiter: Optional[HourlyCallLimiter] = None,
    completion_fn: Any = None,
    log_fn: Any = None,
) -> Dict[str, Any]:
    """Parse ``query`` and deterministically filter ``snapshot_df``."""
    t0 = time.perf_counter()
    try:
        ast, path = parse_nl_query(
            query,
            snapshot_df=snapshot_df,
            limiter=limiter,
            completion_fn=completion_fn,
        )
    except NLSearchValidationError as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        if log_fn is not None:
            log_fn(
                query=query,
                path="llm",
                status="validation_failed",
                error=str(exc),
                latency_ms=ms,
            )
        raise

    df = snapshot_df.copy()

    if ast.tickers and "ticker" in df.columns:
        want = set(ast.tickers)
        df = df[df["ticker"].astype(str).str.upper().isin(want)]

    if ast.sectors and "sector" in df.columns:
        want_sec = {s.lower() for s in ast.sectors}
        df = df[df["sector"].astype(str).str.lower().isin(want_sec)]

    for cond in ast.conditions:
        col = cond.metric_id
        if col not in df.columns:
            continue
        series = pd.to_numeric(df[col], errors="coerce")
        op = _OP_TO_ENGINE.get(cond.op, cond.op)
        if op == "gt":
            df = df[series > float(cond.value)]
        elif op == "gte":
            df = df[series >= float(cond.value)]
        elif op == "lt":
            df = df[series < float(cond.value)]
        elif op == "lte":
            df = df[series <= float(cond.value)]
        elif op == "eq":
            df = df[series == float(cond.value)]
        elif op == "between":
            lo, hi = float(cond.value[0]), float(cond.value[1])
            df = df[(series >= lo) & (series <= hi)]
        elif op == "in":
            df = df[df[col].isin(cond.value)]

    tc = ast.tracker_conditions
    if tc.net_insider_buy_90d_min is not None and "net_insider_buy_90d" in df.columns:
        df = df[
            pd.to_numeric(df["net_insider_buy_90d"], errors="coerce")
            >= float(tc.net_insider_buy_90d_min)
        ]

    if ast.sort_by and ast.sort_by in df.columns:
        df = df.sort_values(
            by=ast.sort_by,
            ascending=(ast.sort_dir == "asc"),
            na_position="last",
        )
    elif "market_cap" in df.columns:
        df = df.sort_values(by="market_cap", ascending=False, na_position="last")

    total = len(df)
    window = df.head(int(ast.limit))
    items: List[Dict[str, Any]] = []
    for r in window.to_dict(orient="records"):
        items.append(
            {
                "ticker": str(r.get("ticker", "")),
                "name": str(r.get("name", "")),
                "sector": r.get("sector"),
                "market_cap": r.get("market_cap"),
                "close_price": r.get("close_price"),
                "pe_ratio": r.get("pe_ratio"),
                "roic": r.get("roic"),
            }
        )

    ms = int((time.perf_counter() - t0) * 1000)
    status = "zero_results" if total == 0 else "ok"
    if log_fn is not None and (status == "zero_results" or path == "llm"):
        log_fn(
            query=query,
            path=path,
            status=status,
            ast=ast.model_dump(),
            result_count=total,
            latency_ms=ms,
        )

    return {
        "query": query,
        "path": path,
        "ast": ast.model_dump(),
        "chips": ast_to_chips(ast),
        "count": total,
        "items": items,
        "latency_ms": ms,
    }
