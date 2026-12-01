"""Point-in-time (PIT) SEC XBRL companyfacts ingestion and read helpers."""

from __future__ import annotations

import logging
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..config.settings import settings
from .sec_client import SecClient, normalize_cik

_logger = logging.getLogger(__name__)

_ALLOWED_FORMS = frozenset({"10-K", "10-K/A", "10-Q", "10-Q/A", "8-K", "8-K/A"})

FACTS_SCHEMA = pa.schema(
    [
        pa.field("cik", pa.string(), nullable=False),
        pa.field("tag", pa.string(), nullable=False),
        pa.field("unit", pa.string(), nullable=False),
        pa.field("fy", pa.int32(), nullable=True),
        pa.field("fp", pa.string(), nullable=True),
        pa.field("form", pa.string(), nullable=False),
        pa.field("period_start", pa.date32(), nullable=True),
        pa.field("period_end", pa.date32(), nullable=False),
        pa.field("value", pa.float64(), nullable=False),
        pa.field("filed", pa.date32(), nullable=False),
        pa.field("accn", pa.string(), nullable=False),
    ]
)

_FACTS_COLUMNS = [field.name for field in FACTS_SCHEMA]


def _resolve_facts_dir(data_dir: Optional[Path] = None) -> Path:
    base = Path(settings.quant_data_dir) if data_dir is None else Path(data_dir)
    return base / "facts"


def facts_path_for_cik(cik: Union[int, str], data_dir: Optional[Path] = None) -> Path:
    """Return the Parquet path ``facts/cik=<CIK10>.parquet`` for *cik*."""
    cik10 = normalize_cik(cik)
    return _resolve_facts_dir(data_dir) / f"cik={cik10}.parquet"


def _parse_iso_date(val: Any) -> Optional[date]:
    if not val:
        return None
    try:
        return datetime.strptime(str(val)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _empty_facts_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "cik": pd.Series(dtype="object"),
            "tag": pd.Series(dtype="object"),
            "unit": pd.Series(dtype="object"),
            "fy": pd.Series(dtype="Int32"),
            "fp": pd.Series(dtype="object"),
            "form": pd.Series(dtype="object"),
            "period_start": pd.Series(dtype="object"),
            "period_end": pd.Series(dtype="object"),
            "value": pd.Series(dtype="float64"),
            "filed": pd.Series(dtype="object"),
            "accn": pd.Series(dtype="object"),
        },
        columns=_FACTS_COLUMNS,
    )


def parse_company_facts(cik: Union[int, str], payload: Dict[str, Any]) -> pd.DataFrame:
    """Flatten SEC ``companyfacts`` JSON into the normalized long facts table."""
    cik10 = normalize_cik(cik)
    facts_root = payload.get("facts")
    if not isinstance(facts_root, dict):
        return _empty_facts_df()

    rows: List[Dict[str, Any]] = []
    for _taxonomy, concepts in facts_root.items():
        if not isinstance(concepts, dict):
            continue
        for tag, tag_obj in concepts.items():
            if not isinstance(tag_obj, dict):
                continue
            units = tag_obj.get("units")
            if not isinstance(units, dict):
                continue
            for unit, entries in units.items():
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    form = str(entry.get("form") or "").strip().upper()
                    if form not in _ALLOWED_FORMS:
                        continue
                    period_end = _parse_iso_date(entry.get("end"))
                    filed = _parse_iso_date(entry.get("filed"))
                    accn = str(entry.get("accn") or "").strip()
                    raw_val = entry.get("val")
                    if (
                        period_end is None
                        or filed is None
                        or not accn
                        or raw_val is None
                    ):
                        continue
                    try:
                        value = float(raw_val)
                    except (TypeError, ValueError):
                        continue

                    period_start = _parse_iso_date(entry.get("start"))
                    raw_fy = entry.get("fy")
                    try:
                        fy: Optional[int] = int(raw_fy) if raw_fy is not None else None
                    except (TypeError, ValueError):
                        fy = None
                    raw_fp = entry.get("fp")
                    fp = str(raw_fp).strip().upper() if raw_fp else None

                    rows.append(
                        {
                            "cik": cik10,
                            "tag": str(tag),
                            "unit": str(unit),
                            "fy": fy,
                            "fp": fp,
                            "form": form,
                            "period_start": period_start,
                            "period_end": period_end,
                            "value": value,
                            "filed": filed,
                            "accn": accn,
                        }
                    )

    if not rows:
        return _empty_facts_df()

    df = pd.DataFrame(rows, columns=_FACTS_COLUMNS)
    df["fy"] = df["fy"].astype("Int32")
    df["value"] = df["value"].astype("float64")
    return df


def write_cik_facts(
    cik: Union[int, str],
    df: pd.DataFrame,
    *,
    data_dir: Optional[Path] = None,
) -> Path:
    """Atomically write ``facts/cik=<CIK10>.parquet``."""
    target = facts_path_for_cik(cik, data_dir=data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    ordered = (df[_FACTS_COLUMNS] if not df.empty else _empty_facts_df()).copy()
    table = pa.Table.from_pandas(ordered, schema=FACTS_SCHEMA, preserve_index=False)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".cik_{normalize_cik(cik)}_",
        suffix=".parquet.tmp",
        dir=str(target.parent),
    )
    os.close(fd)
    try:
        pq.write_table(table, tmp_name, compression="snappy")
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return target


def facts_as_of(
    cik: Union[int, str],
    as_of_date: date,
    *,
    data_dir: Optional[Path] = None,
    tags: Optional[Sequence[str]] = None,
    preloaded_df: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """Sole PIT read path for SEC facts.

    Enforces conservative D+1 visibility (``filed < as_of_date``) and
    deduplicates per ``(tag, unit, period_start, period_end)`` keeping the
    latest-filed value (breaking same-day ties by accession number), so
    restatements filed on or after ``as_of_date`` never leak backward.
    """
    if preloaded_df is not None:
        df = preloaded_df
    else:
        path = facts_path_for_cik(cik, data_dir=data_dir)
        if not path.exists():
            return _empty_facts_df()
        pq_filters = [("tag", "in", list(tags))] if tags else None
        df = pq.read_table(path, filters=pq_filters).to_pandas()

    if df.empty:
        return _empty_facts_df()
    if tags and preloaded_df is not None:
        df = df[df["tag"].isin(tags)]
        if df.empty:
            return _empty_facts_df()

    # Conservative D+1 rule: facts filed on D become visible on D+1.
    visible = df[df["filed"] < as_of_date]
    if visible.empty:
        return _empty_facts_df()

    visible = visible.sort_values(
        by=["filed", "accn"], ascending=[True, True], kind="mergesort"
    )
    dedup = visible.drop_duplicates(
        subset=["tag", "unit", "period_start", "period_end"], keep="last"
    )
    return dedup.reset_index(drop=True)


def backfill_facts(
    ciks: Sequence[Union[int, str]],
    sec_client: Optional[SecClient] = None,
    *,
    data_dir: Optional[Path] = None,
    max_workers: int = 4,
) -> Dict[str, Any]:
    """Fetch and write companyfacts Parquet partitions for *ciks*."""
    client = sec_client or SecClient()
    unique_ciks = sorted({normalize_cik(c) for c in ciks})
    written = 0
    errors: List[str] = []

    def _fetch_one(cik10: str) -> int:
        payload = client.fetch_company_facts(cik10)
        df = parse_company_facts(cik10, payload)
        write_cik_facts(cik10, df, data_dir=data_dir)
        return len(df)

    total_rows = 0
    workers = max(1, min(max_workers, len(unique_ciks) or 1))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        future_map = {pool.submit(_fetch_one, cik): cik for cik in unique_ciks}
        for fut in as_completed(future_map):
            cik10 = future_map[fut]
            try:
                total_rows += fut.result()
                written += 1
            except Exception as exc:
                _logger.warning("Failed companyfacts for %s: %s", cik10, exc)
                errors.append(f"{cik10}: {exc}")

    return {
        "ciks_requested": len(unique_ciks),
        "ciks_written": written,
        "rows_written": total_rows,
        "errors": errors,
    }


def _has_recent_filing(submissions: Dict[str, Any], since_date: date) -> bool:
    recent = ((submissions.get("filings") or {}).get("recent")) or {}
    forms = recent.get("form") or []
    filing_dates = recent.get("filingDate") or []
    for form, fdate_raw in zip(forms, filing_dates):
        if str(form).strip().upper() not in _ALLOWED_FORMS:
            continue
        fdate = _parse_iso_date(fdate_raw)
        if fdate is not None and fdate >= since_date:
            return True
    return False


def update_facts_incremental(
    ciks: Sequence[Union[int, str]],
    since_date: date,
    sec_client: Optional[SecClient] = None,
    *,
    data_dir: Optional[Path] = None,
    max_workers: int = 4,
) -> Dict[str, Any]:
    """Refresh facts only for CIKs missing files or with filings >= *since_date*."""
    client = sec_client or SecClient()
    unique_ciks = sorted({normalize_cik(c) for c in ciks})
    to_refresh: List[str] = []
    errors: List[str] = []

    for cik10 in unique_ciks:
        if not facts_path_for_cik(cik10, data_dir=data_dir).exists():
            to_refresh.append(cik10)
            continue
        try:
            sub = client.fetch_submissions(cik10)
            if _has_recent_filing(sub, since_date):
                to_refresh.append(cik10)
        except Exception as exc:
            _logger.warning("Submissions check failed for %s: %s", cik10, exc)
            errors.append(f"{cik10}: {exc}")

    summary = (
        backfill_facts(
            to_refresh,
            client,
            data_dir=data_dir,
            max_workers=max_workers,
        )
        if to_refresh
        else {"ciks_requested": 0, "ciks_written": 0, "rows_written": 0, "errors": []}
    )
    summary["checked"] = len(unique_ciks)
    summary["refreshed"] = len(to_refresh)
    summary["errors"] = errors + list(summary.get("errors", []))
    return summary
