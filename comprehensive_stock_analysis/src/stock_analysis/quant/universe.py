"""Security master builder and reader for the quant analytical store."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import uuid
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from bs4 import BeautifulSoup

from ..config.settings import settings
from ..tools import _http
from .sec_client import SecClient, normalize_cik

_logger = logging.getLogger(__name__)

_DEFAULT_SEED_PATH = (
    Path(__file__).resolve().parent.parent / "config" / "universe_seed.json"
)

_INDEX_WIKIPEDIA_URLS: Dict[str, str] = {
    "SP500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
    "NDX": "https://en.wikipedia.org/wiki/Nasdaq-100",
}

_CANONICAL_INDEX_ORDER = ("SP500", "NDX")

_EXCLUDED_TICKER_SUFFIX_RE = re.compile(
    r"(?:\.(?:WS|WT|RT|PR|U|W|R)|[-/](?:WT|WS|W|U|R|P)|[-.]PR[A-Z]?)$",
    re.IGNORECASE,
)
_WARRANT_UNIT_NAME_RE = re.compile(
    r"\b(?:warrant|warrants|rights?|units?|preferred|"
    r"depositary\s+shares?|blank\s+check)\b",
    re.IGNORECASE,
)

SECURITY_MASTER_SCHEMA = pa.schema(
    [
        pa.field("security_id", pa.string(), nullable=False),
        pa.field("ticker", pa.string(), nullable=False),
        pa.field("cik", pa.string(), nullable=False),
        pa.field("name", pa.string(), nullable=False),
        pa.field("exchange", pa.string(), nullable=False),
        pa.field("indices", pa.string(), nullable=True),
        pa.field("sic", pa.string(), nullable=True),
        pa.field("asset_type", pa.string(), nullable=False),
        pa.field("active", pa.bool_(), nullable=False),
        pa.field("first_seen", pa.date32(), nullable=False),
        pa.field("last_seen", pa.date32(), nullable=False),
        pa.field("delist_reason", pa.string(), nullable=True),
    ]
)

_SECURITY_MASTER_COLUMNS = [field.name for field in SECURITY_MASTER_SCHEMA]


def parse_csv_setting(value: Optional[str]) -> List[str]:
    """Split a comma-separated config string into trimmed, non-empty items."""
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def normalize_ticker(ticker: str) -> str:
    """Normalize a raw ticker string (uppercase, whitespace-trimmed)."""
    return ticker.strip().upper()


def ticker_match_key(ticker: str) -> str:
    """Canonical key for joining tickers across sources (e.g. BRK.B <-> BRK-B)."""
    return normalize_ticker(ticker).replace(".", "-")


def is_excluded_ticker(ticker: str, name: str = "", sic: Optional[str] = None) -> bool:
    """Return True if a security is a SPAC (SIC 6770) or non-common instrument."""
    if sic is not None and str(sic).strip() == "6770":
        return True

    norm = normalize_ticker(ticker)
    if not norm:
        return True

    if _EXCLUDED_TICKER_SUFFIX_RE.search(norm):
        return True

    clean_name = name.strip()
    if clean_name and _WARRANT_UNIT_NAME_RE.search(clean_name):
        return True

    # Nasdaq 5-letter W/U/R suffixes typically indicate warrants/units/rights.
    if len(norm) == 5 and norm[-1] in {"W", "U", "R"} and not clean_name:
        return True

    return False


def _load_seed_constituents(
    seed_path: Optional[Path] = None,
) -> Dict[str, Set[str]]:
    path = seed_path or _DEFAULT_SEED_PATH
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: Dict[str, Set[str]] = {}
    for key, symbols in raw.items():
        if isinstance(symbols, list):
            out[key.upper()] = {
                ticker_match_key(str(s)) for s in symbols if str(s).strip()
            }
    return out


def _extract_wikipedia_symbols(html_text: str) -> Set[str]:
    soup = BeautifulSoup(html_text, "lxml")
    tables = soup.find_all("table", {"id": "constituents"})
    if not tables:
        tables = soup.find_all("table", class_="wikitable")

    for table in tables:
        header_cells = [th.get_text(" ", strip=True) for th in table.find_all("th")]
        col_idx: Optional[int] = None
        for idx, text in enumerate(header_cells):
            lowered = text.lower()
            if lowered in {"symbol", "ticker", "ticker symbol"}:
                col_idx = idx
                break
        if col_idx is None:
            continue

        symbols: Set[str] = set()
        for row in table.find_all("tr")[1:]:
            cells = row.find_all(["td", "th"])
            if col_idx < len(cells):
                sym = cells[col_idx].get_text(" ", strip=True)
                sym = sym.split()[0] if sym else ""
                if sym and sym.lower() not in {"symbol", "ticker"}:
                    symbols.add(ticker_match_key(sym))
        if symbols:
            return symbols

    return set()


def fetch_index_constituents(
    indices: Sequence[str],
    *,
    allow_network: bool = True,
    seed_path: Optional[Path] = None,
) -> Dict[str, Set[str]]:
    """Resolve constituent ticker sets (normalized via :func:`ticker_match_key`).

    Tries Wikipedia constituent tables when ``allow_network=True`` and falls back
    per index to ``config/universe_seed.json`` on request or parse failure.
    """
    seed = _load_seed_constituents(seed_path)
    requested = [idx.strip().upper() for idx in indices if idx.strip()]
    result: Dict[str, Set[str]] = {}

    for idx_name in requested:
        symbols: Set[str] = set()
        url = _INDEX_WIKIPEDIA_URLS.get(idx_name)
        if allow_network and url:
            try:
                resp = _http.SESSION.get(
                    url,
                    headers={"User-Agent": f"EquityLens {settings.sec_edgar_email}"},
                    timeout=15,
                )
                resp.raise_for_status()
                symbols = _extract_wikipedia_symbols(resp.text)
            except Exception as exc:
                _logger.warning(
                    "Failed to fetch %s constituents from Wikipedia (%s); "
                    "falling back to seed.",
                    idx_name,
                    exc,
                )

        if not symbols:
            symbols = set(seed.get(idx_name, set()))
            if not symbols:
                raise ValueError(f"No constituents available for index {idx_name!r}")
        result[idx_name] = symbols

    return result


def parse_sec_tickers_exchange(payload: Dict[str, Any]) -> pd.DataFrame:
    """Parse SEC ``company_tickers_exchange.json`` into a normalized DataFrame."""
    fields = payload.get("fields")
    rows = payload.get("data")
    if not isinstance(fields, list) or not isinstance(rows, list):
        raise ValueError("Invalid SEC company_tickers_exchange payload")

    raw_df = pd.DataFrame(rows, columns=fields)
    if raw_df.empty:
        return pd.DataFrame(columns=["cik", "name", "ticker", "exchange"])

    df = pd.DataFrame(
        {
            "cik": raw_df["cik"].map(normalize_cik),
            "name": raw_df["name"].fillna("").astype(str).str.strip(),
            "ticker": raw_df["ticker"].fillna("").astype(str).map(normalize_ticker),
            "exchange": raw_df["exchange"].fillna("").astype(str).str.strip(),
        }
    )
    df = df[df["ticker"] != ""].copy()
    return df.reset_index(drop=True)


def _format_indices_tag(matched_indices: Iterable[str]) -> Optional[str]:
    ordered = [i for i in _CANONICAL_INDEX_ORDER if i in matched_indices]
    extras = sorted(i for i in matched_indices if i not in _CANONICAL_INDEX_ORDER)
    combined = ordered + extras
    return ",".join(combined) if combined else None


def _resolve_data_dir(data_dir: Optional[Path]) -> Path:
    return Path(settings.quant_data_dir) if data_dir is None else Path(data_dir)


def _empty_security_master() -> pd.DataFrame:
    empty_cols: Dict[str, pd.Series] = {}
    for field in SECURITY_MASTER_SCHEMA:
        if pa.types.is_boolean(field.type):
            empty_cols[field.name] = pd.Series(dtype="bool")
        else:
            empty_cols[field.name] = pd.Series(dtype="object")
    return pd.DataFrame(empty_cols, columns=_SECURITY_MASTER_COLUMNS)


def load_security_master(data_dir: Optional[Path] = None) -> pd.DataFrame:
    """Read ``security_master.parquet`` from ``quant_data_dir`` (empty if absent)."""
    path = _resolve_data_dir(data_dir) / "security_master.parquet"
    if not path.exists():
        return _empty_security_master()
    table = pq.read_table(path)
    return table.to_pandas()


def _write_security_master(df: pd.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    ordered = df[_SECURITY_MASTER_COLUMNS].copy()
    table = pa.Table.from_pandas(
        ordered, schema=SECURITY_MASTER_SCHEMA, preserve_index=False
    )
    fd, tmp_name = tempfile.mkstemp(
        prefix=".security_master_", suffix=".parquet.tmp", dir=str(target.parent)
    )
    os.close(fd)
    try:
        pq.write_table(table, tmp_name, compression="snappy")
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _reconcile_identities(
    active_df: pd.DataFrame,
    prior_df: pd.DataFrame,
    as_of: date,
) -> pd.DataFrame:
    """Preserve UUIDs across refreshes, renames, and delistings."""
    if prior_df.empty:
        out = active_df.copy()
        out["security_id"] = [str(uuid.uuid4()) for _ in range(len(out))]
        out["active"] = True
        out["first_seen"] = as_of
        out["last_seen"] = as_of
        out["delist_reason"] = None
        return out[_SECURITY_MASTER_COLUMNS].reset_index(drop=True)

    prior_rows = prior_df.to_dict(orient="records")
    exact_lookup: Dict[Tuple[str, str], int] = {}
    by_cik_active: Dict[str, List[int]] = {}
    for idx, prow in enumerate(prior_rows):
        cik = str(prow["cik"])
        key = (cik, ticker_match_key(str(prow["ticker"])))
        exact_lookup[key] = idx
        if bool(prow.get("active", True)):
            by_cik_active.setdefault(cik, []).append(idx)

    matched_prior: Set[int] = set()
    new_rows = active_df.to_dict(orient="records")
    assigned: List[Optional[int]] = [None] * len(new_rows)

    # Pass 1: exact (cik, ticker_match_key) match — preserves dual-class shares.
    for n_idx, nrow in enumerate(new_rows):
        key = (str(nrow["cik"]), ticker_match_key(str(nrow["ticker"])))
        p_idx = exact_lookup.get(key)
        if p_idx is not None and p_idx not in matched_prior:
            assigned[n_idx] = p_idx
            matched_prior.add(p_idx)

    # Pass 2: single unmatched active row for the same CIK -> ticker rename.
    unmatched_new_by_cik: Dict[str, List[int]] = {}
    for n_idx, p_idx in enumerate(assigned):
        if p_idx is None:
            unmatched_new_by_cik.setdefault(str(new_rows[n_idx]["cik"]), []).append(
                n_idx
            )

    for cik, n_indices in unmatched_new_by_cik.items():
        if len(n_indices) != 1:
            continue
        remaining_prior = [
            p_idx for p_idx in by_cik_active.get(cik, []) if p_idx not in matched_prior
        ]
        if len(remaining_prior) == 1:
            p_idx = remaining_prior[0]
            assigned[n_indices[0]] = p_idx
            matched_prior.add(p_idx)

    reconciled: List[Dict[str, Any]] = []
    for n_idx, nrow in enumerate(new_rows):
        p_idx = assigned[n_idx]
        if p_idx is not None:
            prow = prior_rows[p_idx]
            sec_id = str(prow["security_id"])
            first_seen = prow["first_seen"]
            sic = nrow.get("sic") or prow.get("sic")
        else:
            sec_id = str(uuid.uuid4())
            first_seen = as_of
            sic = nrow.get("sic")

        reconciled.append(
            {
                "security_id": sec_id,
                "ticker": nrow["ticker"],
                "cik": nrow["cik"],
                "name": nrow["name"],
                "exchange": nrow["exchange"],
                "indices": nrow.get("indices"),
                "sic": sic,
                "asset_type": nrow["asset_type"],
                "active": True,
                "first_seen": first_seen,
                "last_seen": as_of,
                "delist_reason": None,
            }
        )

    # Retain dropped/inactive rows with active=False and original last_seen.
    for p_idx, prow in enumerate(prior_rows):
        if p_idx not in matched_prior:
            reconciled.append(
                {
                    "security_id": str(prow["security_id"]),
                    "ticker": str(prow["ticker"]),
                    "cik": str(prow["cik"]),
                    "name": str(prow["name"]),
                    "exchange": str(prow["exchange"]),
                    "indices": prow.get("indices"),
                    "sic": prow.get("sic"),
                    "asset_type": str(prow.get("asset_type") or "equity"),
                    "active": False,
                    "first_seen": prow["first_seen"],
                    "last_seen": prow["last_seen"],
                    "delist_reason": prow.get("delist_reason"),
                }
            )

    return pd.DataFrame(reconciled, columns=_SECURITY_MASTER_COLUMNS)


def build_universe(
    sec_client: Optional[SecClient] = None,
    *,
    indices: Optional[Sequence[str]] = None,
    exchanges: Optional[Sequence[str]] = None,
    as_of: Optional[date] = None,
    data_dir: Optional[Path] = None,
    fetch_sic: bool = False,
    allow_network_indices: bool = True,
    seed_path: Optional[Path] = None,
) -> pd.DataFrame:
    """Build or refresh ``security_master.parquet`` under ``quant_data_dir``."""
    client = sec_client or SecClient()
    run_date = as_of or date.today()
    resolved_dir = _resolve_data_dir(data_dir)
    prior_df = load_security_master(resolved_dir)

    active_indices = (
        parse_csv_setting(settings.quant_universe_indices)
        if indices is None
        else [i.strip().upper() for i in indices if i.strip()]
    )
    active_exchanges = (
        parse_csv_setting(settings.quant_universe_exchanges)
        if exchanges is None
        else [e.strip() for e in exchanges if e.strip()]
    )

    sec_payload = client.fetch_company_tickers_exchange()
    sec_df = parse_sec_tickers_exchange(sec_payload)
    if sec_df.empty:
        raise ValueError("SEC company_tickers_exchange returned zero rows")

    sec_df["_match_key"] = sec_df["ticker"].map(ticker_match_key)

    if active_indices:
        constituents = fetch_index_constituents(
            active_indices,
            allow_network=allow_network_indices,
            seed_path=seed_path,
        )
        membership: Dict[str, Set[str]] = {}
        for idx_name, tickers in constituents.items():
            for key in tickers:
                membership.setdefault(key, set()).add(idx_name)

        sec_df = sec_df[sec_df["_match_key"].isin(membership)].copy()
        sec_df["indices"] = sec_df["_match_key"].map(
            lambda k: _format_indices_tag(membership.get(k, set()))
        )
    else:
        allowed_exchanges = {ex.lower() for ex in active_exchanges}
        if allowed_exchanges:
            sec_df = sec_df[
                sec_df["exchange"].str.lower().isin(allowed_exchanges)
            ].copy()
        sec_df["indices"] = None

    sec_df = sec_df.drop_duplicates(subset=["cik", "_match_key"], keep="first")

    # Seed SIC from existing security master before optional SEC submissions calls.
    prior_sic_by_cik: Dict[str, str] = {}
    if not prior_df.empty:
        for row in prior_df[["cik", "sic"]].dropna().to_dict(orient="records"):
            sic_val = str(row["sic"]).strip()
            if sic_val:
                prior_sic_by_cik[str(row["cik"])] = sic_val

    sics: List[Optional[str]] = []
    for cik in sec_df["cik"]:
        sic_val = prior_sic_by_cik.get(str(cik))
        if sic_val is None and fetch_sic:
            try:
                sub = client.fetch_submissions(str(cik))
                raw_sic = sub.get("sic")
                sic_val = str(raw_sic).strip().zfill(4) if raw_sic else None
            except Exception as exc:
                _logger.debug("SIC lookup failed for %s: %s", cik, exc)
                sic_val = None
        sics.append(sic_val)

    sec_df["sic"] = sics
    sec_df["asset_type"] = "equity"

    keep_mask = [
        not is_excluded_ticker(str(row["ticker"]), str(row["name"]), row.get("sic"))
        for row in sec_df.to_dict(orient="records")
    ]
    filtered = sec_df[keep_mask].drop(columns=["_match_key"]).reset_index(drop=True)

    result = _reconcile_identities(filtered, prior_df, run_date)
    _write_security_master(result, resolved_dir / "security_master.parquet")
    return result
