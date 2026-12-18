"""Grounded interactive 'Ask the Dossier' Q&A over local symbol evidence.

Strictly isolated from CrewAI's global ``llm_budget``, ``token_meter``, and
``JobManager``. All completions pass through ``quant/llm_isolated.py``.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml
from pydantic import BaseModel, Field

from ..config.settings import settings
from ..symbols import safe_symbol
from .dossier import build_stock_dossier
from .llm_isolated import (
    HourlyCallLimiter,
    isolated_json_completion,
    resolve_isolated_model,
)

_PROMPT_PATH = Path(__file__).resolve().parent.parent / "config" / "dossier_qa.yaml"
_MAX_EVIDENCE_CHARS = 32000

dossier_qa_limiter = HourlyCallLimiter()


class QACitation(BaseModel):
    evidence_id: str
    label: str = ""
    tab: str = "overview"
    excerpt: str = ""


class _RawQAResponse(BaseModel):
    answer_markdown: str
    citations: List[QACitation] = Field(default_factory=list)
    unsupported_points: List[str] = Field(default_factory=list)
    insufficient_data: bool = False


@lru_cache(maxsize=1)
def _load_prompts() -> Dict[str, str]:
    with _PROMPT_PATH.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return {
        "system_prompt": str(data.get("system_prompt") or "").strip(),
        "user_template": str(data.get("user_template") or "").strip(),
    }


def _has_any_llm_key() -> bool:
    for env_key in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENROUTER_API_KEY",
        "GEMINI_API_KEY",
        "GROQ_API_KEY",
        "MISTRAL_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        if os.environ.get(env_key):
            return True
    for attr in ("openai_api_key", "anthropic_api_key", "openrouter_api_key"):
        if getattr(settings, attr, None):
            return True
    return False


def _clip(text: str, limit: int = 3200) -> str:
    s = (text or "").strip()
    return s if len(s) <= limit else s[:limit].rstrip() + "…"


def pack_dossier_evidence(symbol: str) -> Tuple[str, Dict[str, Dict[str, str]]]:
    """Assemble numbered [E1..E12] evidence blocks from local dossier/reports."""
    sym = safe_symbol(symbol)
    if not sym:
        raise ValueError(f"invalid symbol: {symbol!r}")

    dossier: Optional[Dict[str, Any]] = None
    try:
        dossier = build_stock_dossier(sym, include_live=False)
    except LookupError:
        dossier = None

    rep_dir = Path(settings.report_output_dir) / sym
    chart: Dict[str, Any] = {}
    rec: Dict[str, Any] = {}
    chart_p = rep_dir / f"{sym}_chart_data.json"
    rec_p = rep_dir / f"{sym}_investment_recommendation.json"
    if chart_p.exists():
        try:
            chart = json.loads(chart_p.read_text(encoding="utf-8"))
        except Exception:
            chart = {}
    if rec_p.exists():
        try:
            rec = json.loads(rec_p.read_text(encoding="utf-8"))
        except Exception:
            rec = {}

    if dossier is None and not chart and not rec_p.exists():
        raise LookupError(f"No local dossier or report artifacts found for {sym}")

    blocks: List[Tuple[str, str, str, str]] = []  # (id, label, tab, body)

    def _add(label: str, tab: str, body_obj: Any, max_len: int = 3200) -> None:
        if len(blocks) >= 12 or not body_obj:
            return
        eid = f"E{len(blocks) + 1}"
        text = (
            body_obj if isinstance(body_obj, str) else json.dumps(body_obj, default=str)
        )
        text = _clip(text, max_len)
        if text:
            blocks.append((eid, label, tab, text))

    if dossier:
        _add(
            "Overview & Valuation Metrics",
            "overview",
            {
                "name": dossier.get("name"),
                "sector": dossier.get("sector"),
                "industry": dossier.get("industry"),
                "metrics": dossier.get("metrics"),
                "returns_compared": dossier.get("returns_compared"),
            },
        )
        if dossier.get("scoring"):
            _add("Quant Models & Forensics", "scoring", dossier["scoring"], 2600)
        if dossier.get("financials"):
            fin = dossier["financials"]
            _add(
                "Financial Statements",
                "income",
                {
                    "income": (fin.get("income") or [])[:5],
                    "cashflow": (fin.get("cashflow") or [])[:5],
                    "balance": (fin.get("balance") or [])[:5],
                },
                3200,
            )
        if dossier.get("earnings"):
            _add("Earnings & Surprises", "earnings", dossier["earnings"], 2200)
        if dossier.get("disclosures"):
            _add("Insiders & Institutions", "insiders", dossier["disclosures"], 2200)
        if dossier.get("peers") or dossier.get("etf_holdings"):
            _add(
                "Peers / ETF Holdings",
                "holdings" if dossier.get("etf_holdings") else "overview",
                {
                    "peers": (dossier.get("peers") or [])[:10],
                    "etf_holdings": (dossier.get("etf_holdings") or [])[:15],
                },
                2400,
            )
    elif chart:
        _add("Snapshot & Valuation Metrics", "overview", chart.get("key_stats"), 2800)

    if rec:
        _add("AI Recommendation", "filing_ai", rec, 2200)

    md_sources = [
        (
            "Comprehensive AI Report",
            "filing_ai",
            rep_dir / f"{sym}_comprehensive_report.md",
        ),
        ("Fundamental Analysis", "income", rep_dir / f"{sym}_fundamental_analysis.md"),
        ("Risk Assessment", "filing_ai", rep_dir / f"{sym}_risk_assessment.md"),
        ("Technical Analysis", "overview", rep_dir / f"{sym}_technical_analysis.md"),
    ]
    for label, tab, path in md_sources:
        if len(blocks) >= 12:
            break
        if path.exists():
            try:
                txt = path.read_text(encoding="utf-8")
                _add(label, tab, txt, 3000)
            except Exception:
                continue

    evidence_map: Dict[str, Dict[str, str]] = {}
    parts: List[str] = []
    total_len = 0
    for eid, label, tab, body in blocks:
        section = f"[{eid}] {label} (tab={tab})\n{body}"
        if total_len + len(section) > _MAX_EVIDENCE_CHARS and parts:
            break
        parts.append(section)
        total_len += len(section)
        evidence_map[eid] = {"evidence_id": eid, "label": label, "tab": tab}

    return "\n\n".join(parts), evidence_map


def ask_dossier(
    symbol: str,
    question: str,
    history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Answer a question about ``symbol`` grounded strictly in local evidence."""
    sym = safe_symbol(symbol)
    if not sym:
        raise ValueError(f"invalid symbol: {symbol!r}")
    q = (question or "").strip()
    if not q:
        raise ValueError("question must not be empty")
    if len(q) > 800:
        raise ValueError("question exceeds 800 character limit")

    evidence_bundle, evidence_map = pack_dossier_evidence(sym)
    if not _has_any_llm_key():
        raise ValueError(
            "No LLM API key configured. Set OPENAI_API_KEY, ANTHROPIC_API_KEY, "
            "or OPENROUTER_API_KEY before using Ask the Dossier."
        )

    prompts = _load_prompts()
    hist_lines: List[str] = []
    for turn in (history or [])[-4:]:
        role = str(turn.get("role") or "user").strip()
        content = _clip(str(turn.get("content") or ""), 400)
        if content:
            hist_lines.append(f"{role}: {content}")
    hist_text = "\n".join(hist_lines) if hist_lines else "(none)"

    user_prompt = prompts["user_template"].format(
        symbol=sym,
        evidence_bundle=evidence_bundle,
        history_text=hist_text,
        question=q,
    )

    # Sync cap with DOSSIER_QA_MAX_CALLS_PER_HOUR without mutating NL limiter
    dossier_qa_limiter._explicit_cap = max(
        1, int(settings.dossier_qa_max_calls_per_hour)
    )
    preferred = (settings.dossier_qa_model or "").strip() or None
    model_used = resolve_isolated_model(preferred_model=preferred)

    raw_text = isolated_json_completion(
        prompts["system_prompt"],
        user_prompt,
        limiter=dossier_qa_limiter,
        model=preferred,
        max_tokens=900,
    )
    parsed = _RawQAResponse.model_validate_json(raw_text)

    verified_citations: List[Dict[str, Any]] = []
    seen_ids = set()
    for c in parsed.citations:
        eid = c.evidence_id.strip().upper()
        meta = evidence_map.get(eid)
        if not meta or eid in seen_ids:
            continue
        seen_ids.add(eid)
        verified_citations.append(
            {
                "evidence_id": eid,
                "label": meta["label"],
                "tab": meta["tab"],
                "excerpt": _clip(c.excerpt, 200),
            }
        )

    try:
        from ..web import db

        db.append_dossier_qa(
            symbol=sym,
            question=q,
            answer=parsed.answer_markdown,
            model=model_used,
            citations=verified_citations,
        )
    except Exception:
        pass

    return {
        "symbol": sym,
        "answer_markdown": parsed.answer_markdown,
        "citations": verified_citations,
        "unsupported_points": parsed.unsupported_points,
        "insufficient_data": bool(parsed.insufficient_data),
        "model": model_used,
    }
