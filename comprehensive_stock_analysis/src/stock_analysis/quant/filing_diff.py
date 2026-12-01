"""10-K / 10-Q consecutive filing diff and red-flag sentence classifier."""

from __future__ import annotations

import difflib
import html
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from ..config.settings import settings
from ..symbols import safe_symbol
from ..tools.free_data_collection import _sec_extract_section
from .llm_isolated import HourlyCallLimiter, isolated_json_completion
from .sec_client import SecClient
from .universe import load_security_master

_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "red_flags.yaml"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_SENT_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")


@lru_cache(maxsize=1)
def load_red_flag_config() -> Dict[str, Any]:
    with _CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _strip_html(raw: str) -> str:
    txt = html.unescape(_TAG_RE.sub(" ", raw))
    return _WS_RE.sub(" ", txt).strip()


def segment_sentences(text: str, *, min_chars: int = 30) -> List[str]:
    """Normalize whitespace and split a filing section into substantive sentences."""
    clean = _WS_RE.sub(" ", (text or "").strip())
    if not clean:
        return []
    parts = _SENT_SPLIT_RE.split(clean)
    return [p.strip() for p in parts if len(p.strip()) >= min_chars]


def _norm_key(sentence: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", sentence.lower()).strip()


def diff_sections(
    old_text: str,
    new_text: str,
    *,
    similarity_threshold: float = 0.85,
) -> Dict[str, Any]:
    """Compare two filing sections with exact + fuzzy sentence matching."""
    old_sents = segment_sentences(old_text)
    new_sents = segment_sentences(new_text)

    old_keys = [_norm_key(s) for s in old_sents]
    new_keys = [_norm_key(s) for s in new_sents]
    old_key_set = set(old_keys)

    matched_old: set[int] = set()
    added: List[str] = []
    unchanged = 0

    for new_s, nk in zip(new_sents, new_keys):
        if nk in old_key_set:
            unchanged += 1
            for idx, ok in enumerate(old_keys):
                if ok == nk and idx not in matched_old:
                    matched_old.add(idx)
                    break
            continue

        best_ratio = 0.0
        best_idx = -1
        n_len = len(nk)
        for idx, ok in enumerate(old_keys):
            if idx in matched_old:
                continue
            # Fast length-ratio prefilter avoids expensive SequenceMatcher calls
            o_len = len(ok)
            if o_len == 0 or n_len == 0:
                continue
            if min(n_len, o_len) / max(n_len, o_len) < similarity_threshold - 0.05:
                continue
            ratio = difflib.SequenceMatcher(None, nk, ok).ratio()
            if ratio > best_ratio:
                best_ratio = ratio
                best_idx = idx
                if ratio >= 0.96:
                    break

        if best_ratio >= similarity_threshold and best_idx >= 0:
            unchanged += 1
            matched_old.add(best_idx)
        else:
            added.append(new_s)

    removed = [old_sents[i] for i in range(len(old_sents)) if i not in matched_old]
    total_new = len(new_sents)
    change_ratio = round(len(added) / total_new, 4) if total_new > 0 else 0.0

    return {
        "old_sentence_count": len(old_sents),
        "new_sentence_count": total_new,
        "unchanged_count": unchanged,
        "added_count": len(added),
        "removed_count": len(removed),
        "change_ratio": change_ratio,
        "added_sentences": added[:150],
        "removed_sentences": removed[:150],
    }


def classify_red_flags(
    added_sentences: Sequence[str],
    *,
    section_name: str = "item_1a",
) -> List[Dict[str, Any]]:
    """Tag added sentences against the 7-category red-flag lexicon."""
    cfg = load_red_flag_config()
    categories: Dict[str, Any] = cfg.get("categories") or {}
    hits: List[Dict[str, Any]] = []

    for sent in added_sentences:
        low = sent.lower()
        for cat_id, meta in categories.items():
            kws = meta.get("keywords") or []
            matched = [kw for kw in kws if str(kw).lower() in low]
            if matched:
                hits.append(
                    {
                        "category": cat_id,
                        "label": str(meta.get("label") or cat_id),
                        "severity": str(meta.get("severity") or "medium"),
                        "section": section_name,
                        "matched_keywords": matched,
                        "sentence": sent,
                    }
                )
    return hits


def _resolve_cik(symbol: str, data_dir: Optional[Path] = None) -> Optional[str]:
    sym = safe_symbol(symbol)
    if not sym:
        return None
    uni = load_security_master(data_dir)
    if not uni.empty and "ticker" in uni.columns and "cik" in uni.columns:
        hit = uni[uni["ticker"].astype(str).str.upper() == sym]
        if not hit.empty:
            raw = str(hit["cik"].iloc[0]).strip()
            if raw and raw.lower() != "nan":
                return raw.zfill(10)
    return None


def _extract_filing_sections(raw_doc: str, form_type: str) -> Tuple[str, str]:
    plain = _strip_html(raw_doc)
    item_1a = _sec_extract_section(
        plain,
        ["ITEM 1A. RISK FACTORS", "ITEM 1A RISK FACTORS", "ITEM 1A."],
        max_chars=40_000,
    )
    if form_type.upper() == "10-Q":
        item_7 = _sec_extract_section(
            plain,
            [
                "ITEM 2. MANAGEMENT'S DISCUSSION",
                "ITEM 2. MANAGEMENT\u2019S DISCUSSION",
                "ITEM 2 MANAGEMENT'S DISCUSSION",
            ],
            max_chars=40_000,
        )
    else:
        item_7 = _sec_extract_section(
            plain,
            [
                "ITEM 7. MANAGEMENT'S DISCUSSION",
                "ITEM 7. MANAGEMENT\u2019S DISCUSSION",
                "ITEM 7 MANAGEMENT'S DISCUSSION",
            ],
            max_chars=40_000,
        )
    return item_1a, item_7


def fetch_consecutive_filings(
    symbol: str,
    *,
    form_type: str = "10-K",
    sec_client: Optional[SecClient] = None,
    data_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fetch the 2 most recent filings of ``form_type`` from SEC EDGAR."""
    sym = safe_symbol(symbol)
    if not sym:
        raise ValueError(f"Invalid symbol: {symbol!r}")
    form_up = form_type.strip().upper()
    if form_up not in {"10-K", "10-Q"}:
        raise ValueError("form_type must be '10-K' or '10-Q'")

    client = sec_client or SecClient()
    cik = _resolve_cik(sym, data_dir=data_dir)
    if not cik:
        # Fallback to SEC company_tickers_exchange.json via SecClient
        raw = client.get_json("https://www.sec.gov/files/company_tickers_exchange.json")
        fields = raw.get("fields") or []
        rows = raw.get("data") or []
        if "ticker" in fields and "cik" in fields:
            t_i = fields.index("ticker")
            c_i = fields.index("cik")
            for r in rows:
                if str(r[t_i]).upper() == sym:
                    cik = str(r[c_i]).zfill(10)
                    break
    if not cik:
        raise LookupError(f"Could not resolve SEC CIK for {sym}")

    subs = client.get_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
    recent = (subs.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    accns = recent.get("accessionNumber") or []
    dates = recent.get("filingDate") or []
    docs = recent.get("primaryDocument") or []

    picked: List[Dict[str, str]] = []
    for f, a, d, doc in zip(forms, accns, dates, docs):
        if str(f).upper() == form_up and doc:
            accn_clean = str(a).replace("-", "")
            cik_num = str(int(cik))
            url = (
                f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{accn_clean}/{doc}"
            )
            picked.append(
                {
                    "form": form_up,
                    "accession": str(a),
                    "filing_date": str(d),
                    "url": url,
                }
            )
            if len(picked) == 2:
                break

    if len(picked) < 2:
        raise LookupError(
            f"Fewer than two {form_up} filings found on SEC EDGAR for {sym}."
        )

    latest_meta, prior_meta = picked[0], picked[1]
    latest_raw = client.get_text(latest_meta["url"])
    prior_raw = client.get_text(prior_meta["url"])

    lat_1a, lat_7 = _extract_filing_sections(latest_raw, form_up)
    pri_1a, pri_7 = _extract_filing_sections(prior_raw, form_up)

    return {
        "symbol": sym,
        "cik": cik,
        "form_type": form_up,
        "latest": {**latest_meta, "item_1a": lat_1a, "item_7": lat_7},
        "prior": {**prior_meta, "item_1a": pri_1a, "item_7": pri_7},
    }


def _risk_delta_level(hits: Sequence[Dict[str, Any]]) -> str:
    high_cnt = sum(1 for h in hits if h.get("severity") == "high")
    if high_cnt >= 3 or len(hits) >= 6:
        return "high"
    if high_cnt >= 1 or len(hits) >= 2:
        return "elevated"
    return "low"


def _summarize_red_flags(
    hits: Sequence[Dict[str, Any]],
    added_fallback: Sequence[str],
    *,
    limiter: Optional[HourlyCallLimiter] = None,
    completion_fn: Any = None,
) -> Optional[Dict[str, Any]]:
    cfg = load_red_flag_config()
    sys_prompt = str(cfg.get("summary_prompt") or "")
    lines = [f"[{h['category']}] {h['sentence']}" for h in hits[:25]] or list(
        added_fallback[:15]
    )
    if not lines:
        return {
            "summary": "No material new risk disclosures detected.",
            "top_themes": [],
        }
    excerpt = "\n".join(lines)[:6000]
    caller = completion_fn or isolated_json_completion
    raw = (
        caller(sys_prompt, excerpt)
        if completion_fn is not None
        else caller(sys_prompt, excerpt, limiter=limiter, max_tokens=400)
    )
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {
                "summary": str(parsed.get("summary") or ""),
                "top_themes": list(parsed.get("top_themes") or []),
            }
    except Exception:
        pass
    return {"summary": str(raw)[:600], "top_themes": []}


def compute_filing_diff(
    symbol: str,
    *,
    form_type: str = "10-K",
    summarize: bool = False,
    sec_client: Optional[SecClient] = None,
    data_dir: Optional[Path] = None,
    limiter: Optional[HourlyCallLimiter] = None,
    completion_fn: Any = None,
    filings_override: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute (or load cached) filing diff + red-flag classification."""
    sym = safe_symbol(symbol)
    if not sym:
        raise ValueError(f"Invalid symbol: {symbol!r}")
    form_up = form_type.strip().upper()
    base_dir = Path(data_dir) if data_dir is not None else Path(settings.quant_data_dir)
    cache_dir = base_dir / "filing_diffs"
    cache_file = cache_dir / f"{sym}_{form_up}.json"

    result: Optional[Dict[str, Any]] = None
    if filings_override is None and cache_file.exists():
        try:
            result = json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            result = None

    if result is None:
        bundle = filings_override or fetch_consecutive_filings(
            sym, form_type=form_up, sec_client=sec_client, data_dir=base_dir
        )
        lat = bundle["latest"]
        pri = bundle["prior"]

        diff_1a = diff_sections(pri.get("item_1a", ""), lat.get("item_1a", ""))
        diff_7 = diff_sections(pri.get("item_7", ""), lat.get("item_7", ""))

        hits = classify_red_flags(
            diff_1a["added_sentences"], section_name="item_1a"
        ) + classify_red_flags(diff_7["added_sentences"], section_name="item_7")

        by_cat: Dict[str, int] = {}
        for h in hits:
            by_cat[h["category"]] = by_cat.get(h["category"], 0) + 1

        result = {
            "symbol": sym,
            "cik": bundle.get("cik"),
            "form_type": form_up,
            "latest_filing": {
                "accession": lat.get("accession"),
                "filing_date": lat.get("filing_date"),
                "url": lat.get("url"),
            },
            "prior_filing": {
                "accession": pri.get("accession"),
                "filing_date": pri.get("filing_date"),
                "url": pri.get("url"),
            },
            "item_1a": diff_1a,
            "item_7": diff_7,
            "red_flags": hits,
            "red_flag_counts": by_cat,
            "risk_delta_level": _risk_delta_level(hits),
            "ai_summary": None,
        }
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(result, indent=2), encoding="utf-8")

    if summarize and not result.get("ai_summary"):
        added_all = (result.get("item_1a") or {}).get("added_sentences", []) + (
            result.get("item_7") or {}
        ).get("added_sentences", [])
        result["ai_summary"] = _summarize_red_flags(
            result.get("red_flags") or [],
            added_all,
            limiter=limiter,
            completion_fn=completion_fn,
        )
        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(result, indent=2), encoding="utf-8")

    return result
