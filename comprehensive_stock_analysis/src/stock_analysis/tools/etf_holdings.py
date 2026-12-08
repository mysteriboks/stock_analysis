"""SEC EDGAR Form N-PORT ETF holdings collector (keyless, full portfolio)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus

from .cache import get_cached, set_cached

_logger = logging.getLogger(__name__)

_MF_TICKERS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
_EFTS_URL = "https://efts.sec.gov/LATEST/search-index"
_CACHE_NS = "sec_etf_holdings"
_MF_CACHE_NS = "sec_mf_registry"

_ASSET_CAT_LABELS = {
    "EC": "Equity",
    "EP": "Preferred",
    "DBT": "Debt / Treasury",
    "STIV": "Cash / Short-Term",
    "DE": "Derivative / Swap",
    "LON": "Loan",
    "RE": "Real Estate",
    "ABS-MBS": "Asset/Mortgage-Backed",
    "OTHER": "Other",
}


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(str(val).strip())
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _norm_cusip(raw: Any) -> str:
    s = str(raw or "").strip().upper()
    if not s or s in {"N/A", "NA", "NONE", "000000000"}:
        return ""
    return s


def parse_nport_xml(xml_text: str) -> Dict[str, Any]:
    """Parse holdings and fund metadata from an SEC Form N-PORT primary_doc.xml."""
    root = ET.fromstring(xml_text)
    ns = root.tag.split("}")[0].lstrip("{") if "}" in root.tag else ""
    p = f"{{{ns}}}" if ns else ""

    series_name = (root.findtext(f".//{p}seriesName") or "").strip()
    series_id = (root.findtext(f".//{p}seriesId") or "").strip()
    rep_date = (root.findtext(f".//{p}repPdDate") or "").strip()[:10]

    rows: List[Dict[str, Any]] = []
    for sec in root.findall(f".//{p}invstOrSec"):
        raw_name = (sec.findtext(f"{p}name") or "").strip()
        raw_title = (sec.findtext(f"{p}title") or "").strip()
        # N-PORT often truncates <name> to 30 chars or sets it to "N/A" for swaps;
        # <title> carries the fuller instrument description.
        if not raw_name or raw_name.upper() == "N/A":
            display_name = raw_title
        elif raw_title and len(raw_title) > len(raw_name):
            display_name = raw_title
        else:
            display_name = raw_name
        if not display_name:
            continue

        pct = _safe_float(sec.findtext(f"{p}pctVal"))
        val_usd = _safe_float(sec.findtext(f"{p}valUSD"))
        cusip = _norm_cusip(sec.findtext(f"{p}cusip"))
        raw_cat = (sec.findtext(f"{p}assetCat") or "").strip().upper()
        cat_label = _ASSET_CAT_LABELS.get(raw_cat, raw_cat or "Other")

        rows.append(
            {
                "symbol": "",
                "name": display_name,
                "weight_pct": round(pct, 2) if pct is not None else None,
                "value_usd": round(val_usd, 2) if val_usd is not None else None,
                "cusip": cusip,
                "asset_category": cat_label,
            }
        )

    rows.sort(
        key=lambda r: (r["weight_pct"] is not None, r["weight_pct"] or 0.0),
        reverse=True,
    )
    return {
        "series_name": series_name,
        "series_id": series_id,
        "as_of": rep_date,
        "holdings": rows,
    }


def _load_mf_registry(client: Any) -> Dict[str, Dict[str, str]]:
    """Map uppercase fund ticker -> {cik, series_id} from SEC MF registry."""
    cached = get_cached(_MF_CACHE_NS, "index")
    if isinstance(cached, dict) and cached:
        return cached
    data = client.get_json(_MF_TICKERS_URL) or {}
    mapping: Dict[str, Dict[str, str]] = {}
    for row in data.get("data") or []:
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            continue
        sym = str(row[3] or "").strip().upper()
        if sym:
            mapping[sym] = {
                "cik": str(row[0] or "").strip(),
                "series_id": str(row[1] or "").strip(),
            }
    if mapping:
        set_cached(_MF_CACHE_NS, "index", mapping, ttl=86400)
    return mapping


def _efts_xml_candidates(client: Any, query_url: str) -> List[tuple]:
    data = client.get_json(query_url) or {}
    hits = (data.get("hits") or {}).get("hits") or []
    out: List[tuple] = []
    for h in hits:
        doc_id = str(h.get("_id") or "")
        if ":" not in doc_id:
            continue
        acc, doc = doc_id.split(":", 1)
        if not doc.lower().endswith(".xml"):
            continue
        ciks = (h.get("_source") or {}).get("ciks") or []
        if not ciks:
            continue
        try:
            cik_num = str(int(ciks[0]))
        except (TypeError, ValueError):
            continue
        xml_url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik_num}/"
            f"{acc.replace('-', '')}/{doc}"
        )
        out.append((xml_url, acc))
    return out


def _submissions_xml_candidates(client: Any, cik: str) -> List[tuple]:
    try:
        padded = f"{int(cik):010d}"
    except (TypeError, ValueError):
        return []
    sub = client.get_json(f"https://data.sec.gov/submissions/CIK{padded}.json") or {}
    rec = (sub.get("filings") or {}).get("recent") or {}
    forms = rec.get("form") or []
    accs = rec.get("accessionNumber") or []
    docs = rec.get("primaryDocument") or []
    out: List[tuple] = []
    for i, form in enumerate(forms):
        if form != "NPORT-P" or i >= len(accs) or i >= len(docs):
            continue
        doc = str(docs[i] or "").split("/")[-1]
        if not doc.lower().endswith(".xml"):
            continue
        acc = str(accs[i] or "")
        xml_url = (
            f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/"
            f"{acc.replace('-', '')}/{doc}"
        )
        out.append((xml_url, acc))
        if len(out) >= 12:
            break
    return out


def _enrich_symbols_from_cusip_cache(rows: List[Dict[str, Any]]) -> None:
    cusips = [r["cusip"] for r in rows if r.get("cusip") and not r.get("symbol")]
    if not cusips:
        return
    try:
        from ..web import db

        mapping = db.get_cusip_mappings(cusips)
        for r in rows:
            c = r.get("cusip")
            if c and not r.get("symbol") and mapping.get(c):
                r["symbol"] = mapping[c]
    except Exception:
        pass


def fetch_sec_etf_holdings(
    symbol: str,
    fund_name: Optional[str] = None,
    fund_family: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch full ETF portfolio holdings from the newest SEC Form N-PORT filing."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return {}
    cached = get_cached(_CACHE_NS, sym)
    if isinstance(cached, dict) and cached.get("holdings"):
        return cached

    try:
        from ..quant.sec_client import SecClient

        client = SecClient()
    except Exception as exc:
        _logger.debug("SecClient init failed for ETF holdings %s: %s", sym, exc)
        return {}

    matched: Optional[Dict[str, Any]] = None
    try:
        registry = _load_mf_registry(client)
        entry = registry.get(sym)
        if entry and entry.get("series_id"):
            sid = entry["series_id"]
            cands = _efts_xml_candidates(
                client,
                f"{_EFTS_URL}?q={quote_plus(chr(34) + sid + chr(34))}&forms=NPORT-P",
            )
            if not cands and entry.get("cik"):
                cands = _submissions_xml_candidates(client, entry["cik"])
            for xml_url, _acc in cands[:6]:
                try:
                    parsed = parse_nport_xml(client.get_text(xml_url))
                    if (
                        not parsed["series_id"] or parsed["series_id"] == sid
                    ) and parsed["holdings"]:
                        matched = parsed
                        break
                except Exception:
                    continue

        if matched is None and fund_name:
            fn_clean = str(fund_name).strip()
            q = quote_plus(f'"{fn_clean}"')
            urls: List[str] = []
            if fund_family:
                fam_word = quote_plus(str(fund_family).strip().split()[0])
                urls.append(f"{_EFTS_URL}?q={q}&forms=NPORT-P&entityName={fam_word}")
            urls.append(f"{_EFTS_URL}?q={q}&forms=NPORT-P")
            target_low = fn_clean.lower()
            for search_url in urls:
                cands = _efts_xml_candidates(client, search_url)
                for xml_url, _acc in cands[:6]:
                    try:
                        parsed = parse_nport_xml(client.get_text(xml_url))
                    except Exception:
                        continue
                    sn = parsed["series_name"].strip().lower()
                    if parsed["holdings"] and (
                        sn == target_low or target_low in sn or sn in target_low
                    ):
                        matched = parsed
                        break
                if matched is not None:
                    break
    except Exception as exc:
        _logger.debug("SEC ETF holdings lookup failed for %s: %s", sym, exc)
        return {}

    if not matched or not matched.get("holdings"):
        return {}

    rows = matched["holdings"]
    _enrich_symbols_from_cusip_cache(rows)
    payload = {
        "symbol": sym,
        "source": "sec_nport",
        "as_of": matched.get("as_of") or "",
        "series_name": matched.get("series_name") or "",
        "total_count": len(rows),
        "holdings": rows,
        "top_holdings": rows[:10],
    }
    set_cached(_CACHE_NS, sym, payload, ttl=86400)
    return payload


def merge_sec_into_etf_profile(
    etf_profile: Dict[str, Any],
    sec_payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Enrich an etf_profile dict with fuller SEC N-PORT holdings."""
    sec_rows = sec_payload.get("holdings") or []
    existing_top = etf_profile.get("top_holdings") or []
    if not sec_rows or len(sec_rows) <= len(existing_top):
        return etf_profile

    # Backfill ticker symbols known from yfinance top_holdings (e.g. foreign
    # listings like 005930.KQ) where SEC N-PORT only carries name/CUSIP.
    prefix_to_sym: Dict[str, str] = {}
    for h in existing_top:
        if not isinstance(h, dict):
            continue
        s = str(h.get("Symbol") or h.get("symbol") or "").strip()
        n = str(h.get("Name") or h.get("name") or "").strip().lower()
        if s and n:
            prefix_to_sym[n] = s
            words = n.split()
            if len(words) >= 2:
                prefix_to_sym[" ".join(words[:2])] = s

    enriched_rows: List[Dict[str, Any]] = []
    for r in sec_rows:
        row = dict(r)
        if not row.get("symbol") and row.get("name"):
            nm_low = row["name"].strip().lower()
            sym_hit = prefix_to_sym.get(nm_low)
            if not sym_hit:
                words = nm_low.split()
                if len(words) >= 2:
                    sym_hit = prefix_to_sym.get(" ".join(words[:2]))
            if sym_hit:
                row["symbol"] = sym_hit
        enriched_rows.append(row)

    etf_profile["holdings"] = enriched_rows
    etf_profile["top_holdings"] = enriched_rows[:10]
    if sec_payload.get("as_of"):
        etf_profile["holdings_as_of"] = sec_payload["as_of"]
    if sec_payload.get("source"):
        etf_profile["holdings_source"] = sec_payload["source"]
    etf_profile["holdings_count"] = len(enriched_rows)
    return etf_profile
