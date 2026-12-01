"""SEC EDGAR Form 4 / Form 5 XML parser, Atom poller, and submissions backfill."""

from __future__ import annotations

import logging
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Set

from ...web import db
from ..sec_client import SecClient, normalize_cik

_logger = logging.getLogger(__name__)

_ATOM_URL_TMPL = (
    "https://www.sec.gov/cgi-bin/browse-edgar"
    "?action=getcurrent&type=4&owner=only&count={count}&output=atom"
)
_ACCN_RE = re.compile(r"(\d{10}-\d{2}-\d{6})")
_XML_HREF_RE = re.compile(r'href="([^"]+\.xml)"', re.IGNORECASE)
_OPEN_MARKET_CODES = frozenset({"P", "S"})
_FORM4_TYPES = frozenset({"4", "4/A", "5", "5/A"})


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _find_child(elem: ET.Element, name: str) -> Optional[ET.Element]:
    for child in elem:
        if _local_tag(child.tag) == name:
            return child
    return None


def _iter_descendants(elem: ET.Element, name: str) -> List[ET.Element]:
    return [node for node in elem.iter() if _local_tag(node.tag) == name]


def _text_of(elem: Optional[ET.Element], *path: str) -> str:
    cur = elem
    for part in path:
        if cur is None:
            return ""
        cur = _find_child(cur, part)
    return (cur.text or "").strip() if cur is not None and cur.text else ""


def _bool_flag(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "y", "yes"}


def _opt_float(raw: str) -> Optional[float]:
    if not raw:
        return None
    try:
        return float(raw.replace(",", "").strip())
    except ValueError:
        return None


def normalize_role_bucket(
    officer_title: str,
    *,
    is_director: bool = False,
    is_officer: bool = False,
    is_ten_pct_owner: bool = False,
) -> str:
    """Normalize Form 4 relationship flags and title into a compact role bucket."""
    title_l = (officer_title or "").strip().lower()
    if re.search(r"\b(ceo|chief executive)\b", title_l):
        return "CEO"
    if re.search(r"\b(cfo|chief financial)\b", title_l):
        return "CFO"
    if is_officer or title_l:
        return "Officer"
    if is_director:
        return "Director"
    if is_ten_pct_owner:
        return "10% Owner"
    return "Other"


def parse_form4_xml(
    xml_text: str,
    *,
    accession_no: str,
    filed_date: str,
    edgar_url: str = "",
    symbol_override: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Parse an SEC Form 4/5 ``ownershipDocument`` XML string into trade dicts.

    Only non-derivative transactions with codes ``P`` (open-market purchase) and
    ``S`` (open-market sale) are marked ``is_open_market=True``. Compensation
    mechanics (``M``, ``F``, ``G``, ``A``, ``D``, etc.) are stored with
    ``is_open_market=False`` for audit transparency and excluded from signals.
    """
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        _logger.warning("Invalid Form 4 XML (%s): %s", accession_no, exc)
        return []

    issuer = _find_child(root, "issuer")
    raw_cik = _text_of(issuer, "issuerCik")
    try:
        issuer_cik = normalize_cik(raw_cik) if raw_cik else "0000000000"
    except ValueError:
        issuer_cik = "0000000000"

    sym = (symbol_override or _text_of(issuer, "issuerTradingSymbol")).strip().upper()
    if not sym:
        return []

    # Collect reporting owner(s) metadata (prefer primary owner with highest privilege)
    owners = [c for c in root if _local_tag(c.tag) == "reportingOwner"]
    insider_names: List[str] = []
    officer_title = ""
    is_director = False
    is_officer = False
    is_ten_pct = False
    for ow in owners:
        name = _text_of(ow, "reportingOwnerId", "rptOwnerName")
        if name:
            insider_names.append(name)
        rel = _find_child(ow, "reportingOwnerRelationship")
        is_director = is_director or _bool_flag(_text_of(rel, "isDirector"))
        is_officer = is_officer or _bool_flag(_text_of(rel, "isOfficer"))
        is_ten_pct = is_ten_pct or _bool_flag(_text_of(rel, "isTenPercentOwner"))
        ot = _text_of(rel, "officerTitle")
        if ot and not officer_title:
            officer_title = ot

    insider_name = "; ".join(insider_names) if insider_names else "Unknown"
    role_bucket = normalize_role_bucket(
        officer_title,
        is_director=is_director,
        is_officer=is_officer,
        is_ten_pct_owner=is_ten_pct,
    )

    tx_nodes = _iter_descendants(root, "nonDerivativeTransaction")
    out: List[Dict[str, Any]] = []
    for idx, tx in enumerate(tx_nodes, start=1):
        tx_code = _text_of(tx, "transactionCoding", "transactionCode").upper()
        if not tx_code:
            continue
        tx_date = _text_of(tx, "transactionDate", "value") or filed_date
        shares = _opt_float(
            _text_of(tx, "transactionAmounts", "transactionShares", "value")
        )
        if shares is None:
            continue
        price = _opt_float(
            _text_of(tx, "transactionAmounts", "transactionPricePerShare", "value")
        )
        acq_disp = _text_of(
            tx, "transactionAmounts", "transactionAcquiredDisposedCode", "value"
        ).upper()
        usd_value = round(shares * price, 2) if price is not None else None
        out.append(
            {
                "id": uuid.uuid4().hex,
                "accession_no": accession_no,
                "line_no": idx,
                "symbol": sym,
                "issuer_cik": issuer_cik,
                "insider_name": insider_name,
                "role_bucket": role_bucket,
                "officer_title": officer_title,
                "is_director": is_director,
                "is_ten_pct_owner": is_ten_pct,
                "tx_code": tx_code,
                "is_open_market": tx_code in _OPEN_MARKET_CODES,
                "acq_disp": acq_disp,
                "shares": shares,
                "price": price,
                "usd_value": usd_value,
                "tx_date": tx_date[:10],
                "filed_date": filed_date[:10],
                "edgar_url": edgar_url,
            }
        )
    return out


def _resolve_raw_xml_url(client: SecClient, index_url: str) -> Optional[str]:
    """Resolve the raw ownershipDocument XML URL from a Form 4 filing index URL."""
    if index_url.lower().endswith(".xml"):
        return index_url
    try:
        html = client.get_text(index_url)
    except Exception as exc:
        _logger.debug("Failed reading Form 4 index %s: %s", index_url, exc)
        return None

    for href in _XML_HREF_RE.findall(html):
        # Skip XSLT-rendered paths (/xslF345X05/file.xml) — fetch the raw XML
        parts = [p for p in href.split("/") if p]
        if any(p.lower().startswith("xsl") for p in parts):
            continue
        if href.startswith("http"):
            return href
        if href.startswith("/"):
            return f"https://www.sec.gov{href}"
        base = index_url.rsplit("/", 1)[0]
        return f"{base}/{href}"
    return None


def poll_recent_form4(
    *,
    client: Optional[SecClient] = None,
    limit: int = 100,
    allowed_symbols: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Poll EDGAR's live Form 4 Atom feed and store unseen insider trades."""
    sec = client or SecClient()
    feed_url = _ATOM_URL_TMPL.format(count=max(1, min(int(limit), 100)))
    atom_xml = sec.get_text(feed_url)
    try:
        root = ET.fromstring(atom_xml)
    except ET.ParseError as exc:
        raise ValueError(f"Failed parsing Form 4 Atom feed: {exc}") from exc

    allowed_upper = {s.upper() for s in allowed_symbols} if allowed_symbols else None
    filings_seen = 0
    filings_ingested = 0
    rows_inserted = 0

    for entry in [c for c in root if _local_tag(c.tag) == "entry"]:
        filings_seen += 1
        href = ""
        for link in [c for c in entry if _local_tag(c.tag) == "link"]:
            href = link.attrib.get("href", "")
            if href:
                break
        if not href:
            continue
        accn_m = _ACCN_RE.search(href) or _ACCN_RE.search(_text_of(entry, "id"))
        if not accn_m:
            continue
        accn = accn_m.group(1)
        if db.has_insider_accession(accn):
            continue

        updated = _text_of(entry, "updated")[:10] or date.today().isoformat()
        xml_url = _resolve_raw_xml_url(sec, href)
        if not xml_url:
            continue
        try:
            doc_xml = sec.get_text(xml_url)
        except Exception as exc:
            _logger.debug("Failed fetching Form 4 XML %s: %s", xml_url, exc)
            continue

        parsed = parse_form4_xml(
            doc_xml,
            accession_no=accn,
            filed_date=updated,
            edgar_url=xml_url,
        )
        if allowed_upper is not None:
            parsed = [r for r in parsed if r["symbol"] in allowed_upper]
        if parsed:
            rows_inserted += db.insert_insider_trades(parsed)
            filings_ingested += 1

    return {
        "filings_seen": filings_seen,
        "filings_ingested": filings_ingested,
        "rows_inserted": rows_inserted,
    }


def backfill_form4_for_symbol(
    symbol: str,
    *,
    cik: str,
    days: int = 365,
    client: Optional[SecClient] = None,
    max_filings: int = 40,
) -> Dict[str, Any]:
    """Backfill recent Form 4/5 filings for *symbol* from SEC submissions JSON."""
    sec = client or SecClient()
    cik10 = normalize_cik(cik)
    cik_num = str(int(cik10))
    cutoff = (date.today() - timedelta(days=int(days))).isoformat()

    payload = sec.fetch_submissions(cik10)
    recent = ((payload.get("filings") or {}).get("recent")) or {}
    forms = recent.get("form") or []
    accns = recent.get("accessionNumber") or []
    filed_dates = recent.get("filingDate") or []
    prim_docs = recent.get("primaryDocument") or []

    filings_checked = 0
    rows_inserted = 0

    for form, accn, fdate, pdoc in zip(forms, accns, filed_dates, prim_docs):
        if filings_checked >= max_filings:
            break
        if str(form).strip().upper() not in _FORM4_TYPES:
            continue
        if not fdate or str(fdate) < cutoff:
            continue
        if not accn or not pdoc:
            continue
        filings_checked += 1
        if db.has_insider_accession(accn):
            continue

        raw_doc = str(pdoc).split("/")[-1]
        if not raw_doc.lower().endswith(".xml"):
            continue
        accn_nodash = str(accn).replace("-", "")
        xml_url = (
            f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{accn_nodash}/{raw_doc}"
        )
        try:
            xml_text = sec.get_text(xml_url)
        except Exception as exc:
            _logger.debug("Form 4 backfill fetch failed (%s): %s", xml_url, exc)
            continue

        parsed = parse_form4_xml(
            xml_text,
            accession_no=str(accn),
            filed_date=str(fdate),
            edgar_url=xml_url,
            symbol_override=symbol.upper(),
        )
        rows_inserted += db.insert_insider_trades(parsed)

    return {
        "symbol": symbol.upper(),
        "filings_checked": filings_checked,
        "rows_inserted": rows_inserted,
    }


def compute_net_insider_buy_90d(
    as_of_date: Optional[date] = None,
) -> Dict[str, float]:
    """Return 90-day open-market net USD insider flow (P minus S) per symbol."""
    ref = as_of_date or date.today()
    ref_iso = ref.isoformat()
    since_iso = (ref - timedelta(days=90)).isoformat()
    rows = db.list_insider_trades(
        open_market_only=True,
        since_date=since_iso,
        limit=50000,
    )
    totals: Dict[str, float] = {}
    for r in rows:
        if r["tx_date"] > ref_iso or r.get("filed_date", "") > ref_iso:
            continue
        usd = r.get("usd_value")
        if usd is None:
            continue
        sym = str(r["symbol"]).upper()
        sign = 1.0 if r["tx_code"] == "P" else (-1.0 if r["tx_code"] == "S" else 0.0)
        if sign != 0.0:
            totals[sym] = round(totals.get(sym, 0.0) + sign * float(usd), 2)
    return totals
