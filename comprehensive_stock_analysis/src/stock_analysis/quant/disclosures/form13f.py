"""SEC EDGAR Form 13F-HR Super Investor parser, QoQ deltas, and sync pipeline."""

from __future__ import annotations

import logging
import re
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import yaml

from ...web import db
from ..sec_client import SecClient, normalize_cik
from .openfigi import resolve_cusips

_logger = logging.getLogger(__name__)

_DEFAULT_MANAGERS_PATH = (
    Path(__file__).resolve().parent.parent.parent / "config" / "super_investors.yaml"
)
_XML_HREF_RE = re.compile(r'href="([^"]+\.xml)"', re.IGNORECASE)


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _find_child(elem: ET.Element, name: str) -> Optional[ET.Element]:
    for child in elem:
        if _local_tag(child.tag) == name:
            return child
    return None


def _text_of(elem: Optional[ET.Element], *path: str) -> str:
    cur = elem
    for part in path:
        if cur is None:
            return ""
        cur = _find_child(cur, part)
    return (cur.text or "").strip() if cur is not None and cur.text else ""


def load_super_investors(path: Optional[Path] = None) -> List[Dict[str, str]]:
    """Load the curated institutional manager roster from YAML."""
    target = path or _DEFAULT_MANAGERS_PATH
    raw = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    out: List[Dict[str, str]] = []
    for item in raw.get("managers") or []:
        if not isinstance(item, dict) or not item.get("cik"):
            continue
        out.append(
            {
                "name": str(item.get("name") or item["cik"]).strip(),
                "cik": normalize_cik(item["cik"]),
                "style": str(item.get("style") or "").strip(),
            }
        )
    return out


def parse_13f_infotable_xml(
    xml_text: str,
    *,
    value_in_thousands: bool = True,
) -> List[Dict[str, Any]]:
    """Parse SEC Form 13F ``informationTable`` XML into aggregated equity rows.

    Options entries (rows carrying ``putCall``) are excluded so equity share
    counts and QoQ share deltas reflect common equity ownership cleanly.
    Duplicate CUSIP rows across investment-discretion managers are summed.
    """
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        _logger.warning("Invalid 13F infotable XML: %s", exc)
        return []

    by_cusip: Dict[str, Dict[str, Any]] = {}
    scale = 1000.0 if value_in_thousands else 1.0

    for node in root.iter():
        if _local_tag(node.tag) != "infoTable":
            continue
        if _text_of(node, "putCall"):
            continue

        cusip = _text_of(node, "cusip").upper()
        if not cusip:
            continue
        issuer = _text_of(node, "nameOfIssuer")
        raw_val = _text_of(node, "value").replace(",", "")
        raw_shrs = _text_of(node, "shrsOrPrnAmt", "sshPrnamt").replace(",", "")
        try:
            value_usd = float(raw_val) * scale
            shares = float(raw_shrs)
        except ValueError:
            continue

        if cusip not in by_cusip:
            by_cusip[cusip] = {
                "cusip": cusip,
                "issuer_name": issuer,
                "shares": shares,
                "value_usd": value_usd,
            }
        else:
            by_cusip[cusip]["shares"] += shares
            by_cusip[cusip]["value_usd"] += value_usd

    return sorted(by_cusip.values(), key=lambda r: -r["value_usd"])


def compute_qoq_holdings(
    current_rows: Sequence[Dict[str, Any]],
    prior_rows: Optional[Sequence[Dict[str, Any]]],
    *,
    manager_cik: str,
    manager_name: str,
    report_date: str,
    filed_date: str,
    cusip_map: Dict[str, Optional[str]],
    edgar_url: str = "",
) -> List[Dict[str, Any]]:
    """Compute portfolio weights and QoQ position deltas vs. *prior_rows*."""
    cik10 = normalize_cik(manager_cik)
    total_val = sum(float(r["value_usd"]) for r in current_rows if r.get("value_usd"))
    prior_by_cusip: Dict[str, Dict[str, Any]] = (
        {str(r["cusip"]).upper(): dict(r) for r in prior_rows}
        if prior_rows is not None
        else {}
    )
    has_prior = prior_rows is not None

    out: List[Dict[str, Any]] = []
    seen_cusips = set()

    for r in current_rows:
        cusip = str(r["cusip"]).upper()
        seen_cusips.add(cusip)
        shares = float(r["shares"])
        val_usd = float(r["value_usd"])
        weight_pct = round((val_usd / total_val) * 100.0, 4) if total_val > 0 else 0.0

        prev = prior_by_cusip.get(cusip)
        qoq_pct: Optional[float] = None
        if not has_prior:
            action = "unchanged"
        elif prev is None:
            action = "new"
        else:
            prev_shares = float(prev.get("shares") or 0.0)
            if prev_shares > 0:
                qoq_pct = round(((shares - prev_shares) / prev_shares) * 100.0, 2)
                if shares > prev_shares * 1.005:
                    action = "add"
                elif shares < prev_shares * 0.995:
                    action = "trim"
                else:
                    action = "unchanged"
            else:
                action = "new"

        out.append(
            {
                "id": uuid.uuid4().hex,
                "manager_cik": cik10,
                "manager_name": manager_name,
                "report_date": report_date[:10],
                "filed_date": filed_date[:10],
                "cusip": cusip,
                "symbol": cusip_map.get(cusip),
                "issuer_name": r.get("issuer_name", ""),
                "shares": shares,
                "value_usd": round(val_usd, 2),
                "weight_pct": weight_pct,
                "action": action,
                "qoq_share_change_pct": qoq_pct,
                "edgar_url": edgar_url,
            }
        )

    if has_prior:
        for cusip, prev in prior_by_cusip.items():
            if cusip in seen_cusips:
                continue
            out.append(
                {
                    "id": uuid.uuid4().hex,
                    "manager_cik": cik10,
                    "manager_name": manager_name,
                    "report_date": report_date[:10],
                    "filed_date": filed_date[:10],
                    "cusip": cusip,
                    "symbol": cusip_map.get(cusip) or prev.get("symbol"),
                    "issuer_name": prev.get("issuer_name", ""),
                    "shares": 0.0,
                    "value_usd": 0.0,
                    "weight_pct": 0.0,
                    "action": "exit",
                    "qoq_share_change_pct": -100.0,
                    "edgar_url": edgar_url,
                }
            )

    return out


def _pick_13f_infotable_url(client: SecClient, cik10: str, accn: str) -> Optional[str]:
    cik_num = str(int(cik10))
    accn_nodash = accn.replace("-", "")
    index_url = (
        f"https://www.sec.gov/Archives/edgar/data/{cik_num}/"
        f"{accn_nodash}/{accn}-index.htm"
    )
    try:
        html = client.get_text(index_url)
    except Exception as exc:
        _logger.debug("Failed reading 13F index %s: %s", index_url, exc)
        return None

    xmls: List[str] = []
    for href in _XML_HREF_RE.findall(html):
        parts = [p for p in href.split("/") if p]
        if any(p.lower().startswith("xsl") for p in parts):
            continue
        if href.startswith("http"):
            full = href
        elif href.startswith("/"):
            full = f"https://www.sec.gov{href}"
        else:
            full = (
                f"https://www.sec.gov/Archives/edgar/data/{cik_num}/"
                f"{accn_nodash}/{href}"
            )
        xmls.append(full)

    # Prefer secondary infotable XML over primary_doc.xml (cover page)
    for url in xmls:
        name = url.rsplit("/", 1)[-1].lower()
        if "info" in name or "table" in name:
            return url
    for url in xmls:
        if not url.lower().endswith("primary_doc.xml"):
            return url
    return xmls[-1] if xmls else None


def sync_super_investors(
    *,
    client: Optional[SecClient] = None,
    quarters: int = 2,
    managers: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """Sync latest Form 13F-HR quarters for curated super investors into SQLite."""
    sec = client or SecClient()
    roster = managers if managers is not None else load_super_investors()
    managers_synced = 0
    rows_upserted = 0

    for mgr in roster:
        cik10 = normalize_cik(mgr["cik"])
        mgr_name = mgr["name"]
        try:
            subs = sec.fetch_submissions(cik10)
        except Exception as exc:
            _logger.warning("13F submissions fetch failed for %s: %s", mgr_name, exc)
            continue

        recent = ((subs.get("filings") or {}).get("recent")) or {}
        forms = recent.get("form") or []
        accns = recent.get("accessionNumber") or []
        filed_dates = recent.get("filingDate") or []
        report_dates = recent.get("reportDate") or []

        # Pick newest filing per distinct reportDate up to `quarters`
        selected: List[Dict[str, str]] = []
        seen_rpts = set()
        for form, accn, fdate, rdate in zip(forms, accns, filed_dates, report_dates):
            if str(form).strip().upper() not in {"13F-HR", "13F-HR/A"}:
                continue
            r_iso = str(rdate or fdate)[:10]
            if not r_iso or r_iso in seen_rpts:
                continue
            seen_rpts.add(r_iso)
            selected.append(
                {
                    "accession_no": str(accn),
                    "filed_date": str(fdate)[:10],
                    "report_date": r_iso,
                }
            )
            if len(selected) >= max(1, int(quarters)):
                break

        if not selected:
            continue

        # Sort oldest-to-newest so QoQ comparison chains properly
        selected.sort(key=lambda x: x["report_date"])
        parsed_quarters: List[tuple[Dict[str, str], List[Dict[str, Any]], str]] = []
        all_cusips: List[str] = []

        for q in selected:
            info_url = _pick_13f_infotable_url(sec, cik10, q["accession_no"])
            if not info_url:
                continue
            try:
                xml_text = sec.get_text(info_url)
            except Exception as exc:
                _logger.debug("Failed 13F XML %s: %s", info_url, exc)
                continue
            rows = parse_13f_infotable_xml(xml_text)
            if not rows:
                continue
            parsed_quarters.append((q, rows, info_url))
            all_cusips.extend(r["cusip"] for r in rows)

        if not parsed_quarters:
            continue

        cusip_map = resolve_cusips(all_cusips)
        prior_rows: Optional[List[Dict[str, Any]]] = None
        for q, cur_rows, info_url in parsed_quarters:
            enriched = compute_qoq_holdings(
                cur_rows,
                prior_rows,
                manager_cik=cik10,
                manager_name=mgr_name,
                report_date=q["report_date"],
                filed_date=q["filed_date"],
                cusip_map=cusip_map,
                edgar_url=info_url,
            )
            rows_upserted += db.upsert_super_investor_holdings(enriched)
            prior_rows = cur_rows

        managers_synced += 1

    return {"managers_synced": managers_synced, "rows_upserted": rows_upserted}
