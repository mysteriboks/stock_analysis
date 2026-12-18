"""Deterministic citation manifest and inline [SRC:KEY] linker."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config.settings import settings
from ..symbols import safe_symbol

_SRC_TAG_RE = re.compile(r"\[SRC:([A-Za-z0-9_-]+)\]")


def build_citations_manifest(
    symbol: str,
    *,
    sec_urls: Optional[Dict[str, str]] = None,
    has_nport: bool = False,
) -> Dict[str, Dict[str, str]]:
    """Build the verified canonical source-tag registry for ``symbol``."""
    sym = safe_symbol(symbol) or symbol.upper()
    urls = sec_urls or {}
    manifest: Dict[str, Dict[str, str]] = {
        "YF": {
            "key": "YF",
            "label": f"{sym} Market & Fundamental Snapshot (Yahoo Finance)",
            "url": f"https://finance.yahoo.com/quote/{sym}",
        },
        "FRED": {
            "key": "FRED",
            "label": "Federal Reserve Economic Data (FRED)",
            "url": "https://fred.stlouisfed.org/",
        },
        "FORM4": {
            "key": "FORM4",
            "label": f"SEC Form 4 Insider Filings ({sym})",
            "url": f"#/report/{sym}",
        },
        "10-K": {
            "key": "10-K",
            "label": f"SEC Form 10-K Annual Report ({sym})",
            "url": urls.get("10-K") or f"https://www.sec.gov/edgar/browse/?CIK={sym}",
        },
        "10-Q": {
            "key": "10-Q",
            "label": f"SEC Form 10-Q Quarterly Report ({sym})",
            "url": urls.get("10-Q") or f"https://www.sec.gov/edgar/browse/?CIK={sym}",
        },
    }
    if has_nport or urls.get("NPORT"):
        manifest["NPORT"] = {
            "key": "NPORT",
            "label": f"SEC Form N-PORT Portfolio Holdings ({sym})",
            "url": urls.get("NPORT") or f"#/report/{sym}",
        }
    return manifest


def citations_path(symbol: str) -> Path:
    sym = safe_symbol(symbol) or symbol.upper()
    return Path(settings.report_output_dir) / sym / f"{sym}_citations.json"


def save_citations_manifest(symbol: str, manifest: Dict[str, Dict[str, str]]) -> Path:
    p = citations_path(symbol)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return p


def load_citations_manifest(symbol: str) -> Dict[str, Dict[str, str]]:
    p = citations_path(symbol)
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return build_citations_manifest(symbol)


def find_unknown_citation_tags(
    text: str, manifest: Dict[str, Dict[str, str]]
) -> List[str]:
    """Return sorted unique [SRC:KEY] keys not present in ``manifest``."""
    allowed = {k.upper() for k in manifest}
    unknown = {
        m.group(1).upper()
        for m in _SRC_TAG_RE.finditer(text or "")
        if m.group(1).upper() not in allowed
    }
    return sorted(unknown)


def link_report_citations(
    markdown: str,
    manifest: Dict[str, Dict[str, str]],
    *,
    html_links: bool = True,
) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """Replace verified ``[SRC:KEY]`` tags with numbered clickable citations."""
    allowed = {k.upper(): v for k, v in manifest.items()}
    order: Dict[str, int] = {}
    used_sources: List[Dict[str, Any]] = []
    unknown: List[str] = []

    def _replace(match: re.Match[str]) -> str:
        raw_key = match.group(1).upper()
        info = allowed.get(raw_key)
        if not info:
            if raw_key not in unknown:
                unknown.append(raw_key)
            return ""
        if raw_key not in order:
            idx = len(used_sources) + 1
            order[raw_key] = idx
            used_sources.append(
                {
                    "num": idx,
                    "key": raw_key,
                    "label": info.get("label") or raw_key,
                    "url": info.get("url") or "",
                }
            )
        num = order[raw_key]
        if html_links:
            return f'<sup><a href="#src-{num}">[{num}]</a></sup>'
        return f"[{num}]"

    linked = _SRC_TAG_RE.sub(_replace, markdown or "")
    if used_sources:
        lines = ["", "---", "", "## Sources & Filings"]
        for src in used_sources:
            idx = src["num"]
            lbl = src["label"]
            url = src["url"]
            if html_links:
                lines.append(f'- <a id="src-{idx}"></a>**[{idx}]** [{lbl}]({url})')
            else:
                lines.append(f"- **[{idx}]** {lbl} ({url})")
        linked = linked.rstrip() + "\n" + "\n".join(lines) + "\n"
    return linked, used_sources, sorted(unknown)
