"""Daily snapshot builder, retention manager, DuckDB views, and readers."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..config.settings import settings
from .metrics import compute_metrics
from .prices import load_corp_actions, load_prices
from .quality import QualityReport, evaluate_quality
from .sec_facts import facts_as_of
from .ttm import compute_ttm, load_xbrl_tag_aliases
from .universe import load_security_master

_logger = logging.getLogger(__name__)

_MIN_MARKET_CAP = 50_000_000.0
_MIN_MEDIAN_DOLLAR_VOL_20D = 1_000_000.0
_SNAPSHOT_DF_CACHE: Optional[Tuple[str, float, pd.DataFrame, Dict[str, Any]]] = None


def _resolve_data_dir(data_dir: Optional[Path] = None) -> Path:
    return Path(settings.quant_data_dir) if data_dir is None else Path(data_dir)


def _snapshots_dir(data_dir: Optional[Path] = None) -> Path:
    return _resolve_data_dir(data_dir) / "snapshots"


def latest_pointer_path(data_dir: Optional[Path] = None) -> Path:
    """Return path to ``snapshots/latest.json``."""
    return _snapshots_dir(data_dir) / "latest.json"


def get_latest_snapshot_meta(
    data_dir: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Read ``snapshots/latest.json`` if it exists and is valid JSON."""
    path = latest_pointer_path(data_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as exc:
        _logger.warning("Failed to parse %s: %s", path, exc)
        return None


def _atomic_write_json(payload: Mapping[str, Any], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".latest_", suffix=".json.tmp", dir=str(target.parent)
    )
    os.close(fd)
    try:
        Path(tmp_name).write_text(
            json.dumps(payload, indent=2, default=str), encoding="utf-8"
        )
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _atomic_write_parquet(df: pd.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df, preserve_index=False)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".snapshot_", suffix=".parquet.tmp", dir=str(target.parent)
    )
    os.close(fd)
    try:
        pq.write_table(table, tmp_name, compression="snappy")
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _record_quality_failure_alert(run_date: date, report: QualityReport) -> None:
    try:
        from ..web import db

        db.append_alert(
            {
                "symbol": "__QUANT__",
                "fired_at": datetime.now(timezone.utc).isoformat(),
                "reason": (
                    f"Quant snapshot {run_date.isoformat()} failed quality gates: "
                    + "; ".join(report.failures)
                ),
            }
        )
    except Exception as exc:  # pragma: no cover - defensive
        _logger.warning("Failed to record quant alert in SQLite: %s", exc)


def prune_snapshots(data_dir: Optional[Path] = None, *, keep_daily: int = 30) -> int:
    """Keep the newest *keep_daily* daily snapshots plus all month-end files."""
    daily_dir = _snapshots_dir(data_dir) / "daily"
    if not daily_dir.exists():
        return 0

    dated: List[Tuple[date, Path]] = []
    for p in daily_dir.glob("*.parquet"):
        try:
            dt = date.fromisoformat(p.stem)
            dated.append((dt, p))
        except ValueError:
            continue

    dated.sort(key=lambda item: item[0], reverse=True)
    keep_paths: set[Path] = {p for _, p in dated[: max(0, keep_daily)]}

    # Preserve the last available snapshot of every calendar month.
    by_month: Dict[Tuple[int, int], Tuple[date, Path]] = {}
    for dt, p in dated:
        ym = (dt.year, dt.month)
        if ym not in by_month or dt > by_month[ym][0]:
            by_month[ym] = (dt, p)
    for _, p in by_month.values():
        keep_paths.add(p)

    removed = 0
    for _, p in dated:
        if p not in keep_paths:
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def rebuild_duckdb_views(data_dir: Optional[Path] = None) -> Path:
    """Rebuild convenience DuckDB views over Parquet files in ``quant.duckdb``."""
    base = _resolve_data_dir(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "quant.duckdb"
    conn = duckdb.connect(str(db_path))
    try:
        sm = base / "security_master.parquet"
        if sm.exists():
            conn.execute(
                f"CREATE OR REPLACE VIEW security_master AS "
                f"SELECT * FROM read_parquet('{sm.as_posix()}')"
            )
        ca = base / "corp_actions.parquet"
        if ca.exists():
            conn.execute(
                f"CREATE OR REPLACE VIEW corp_actions AS "
                f"SELECT * FROM read_parquet('{ca.as_posix()}')"
            )
        prices_glob = base / "prices" / "year=*.parquet"
        if list((base / "prices").glob("year=*.parquet")):
            conn.execute(
                f"CREATE OR REPLACE VIEW prices AS "
                f"SELECT * FROM read_parquet('{prices_glob.as_posix()}')"
            )
        meta = get_latest_snapshot_meta(base)
        if meta and meta.get("path") and Path(meta["path"]).exists():
            snap_path = Path(meta["path"]).as_posix()
            conn.execute(
                f"CREATE OR REPLACE VIEW latest_snapshot AS "
                f"SELECT * FROM read_parquet('{snap_path}')"
            )
    finally:
        conn.close()
    return db_path


def build_snapshot(
    as_of_date: Optional[date] = None,
    *,
    data_dir: Optional[Path] = None,
    min_rows: int = 480,
    max_row_delta_pct: float = 0.10,
    core_null_ceilings: Optional[Mapping[str, float]] = None,
    apply_liquidity_gate: bool = True,
    keep_daily: int = 30,
) -> Tuple[pd.DataFrame, QualityReport]:
    """Assemble metrics + forensics for *as_of_date*, validate, and publish."""
    run_date = as_of_date or date.today()
    resolved_dir = _resolve_data_dir(data_dir)
    universe_df = load_security_master(resolved_dir)
    if universe_df.empty:
        raise ValueError("security_master.parquet is empty or missing")

    active_df = universe_df[universe_df["active"] == True].copy()  # noqa: E712
    prices_df = load_prices(resolved_dir, years=[run_date.year - 1, run_date.year])
    corp_df = load_corp_actions(resolved_dir)
    tag_aliases = load_xbrl_tag_aliases()

    fundamentals_by_cik: Dict[str, Dict[str, Any]] = {}
    for cik in sorted(active_df["cik"].astype(str).unique()):
        facts_df = facts_as_of(cik, run_date, data_dir=resolved_dir)
        fundamentals_by_cik[cik] = compute_ttm(
            facts_df, run_date, tag_aliases=tag_aliases
        )

    snap_df = compute_metrics(
        active_df,
        prices_df,
        fundamentals_by_cik,
        corp_actions_df=corp_df,
        as_of_date=run_date,
    )

    if apply_liquidity_gate and not snap_df.empty:
        liq_mask = (snap_df["market_cap"] >= _MIN_MARKET_CAP) & (
            snap_df["median_dollar_volume_20d"] >= _MIN_MEDIAN_DOLLAR_VOL_20D
        )
        snap_df = snap_df[liq_mask].reset_index(drop=True)

    if not snap_df.empty and "ticker" in snap_df.columns:
        try:
            from .disclosures.form4 import compute_net_insider_buy_90d

            net_insider = compute_net_insider_buy_90d(run_date)
        except Exception as exc:
            _logger.debug("net_insider_buy_90d skipped: %s", exc)
            net_insider = {}
        snap_df["net_insider_buy_90d"] = (
            snap_df["ticker"].astype(str).str.upper().map(net_insider)
        )

    daily_path = (
        _snapshots_dir(resolved_dir) / "daily" / f"{run_date.isoformat()}.parquet"
    )
    _atomic_write_parquet(snap_df, daily_path)

    prev_latest = get_latest_snapshot_meta(resolved_dir)
    report = evaluate_quality(
        snap_df,
        prev_latest=prev_latest,
        min_rows=min_rows,
        max_row_delta_pct=max_row_delta_pct,
        core_null_ceilings=core_null_ceilings,
    )

    if report.passed:
        prune_snapshots(resolved_dir, keep_daily=keep_daily)
        pointer = {
            "date": run_date.isoformat(),
            "path": str(daily_path),
            "row_count": report.row_count,
            "quality_report": report.to_dict(),
            "built_at": datetime.now(timezone.utc).isoformat(),
        }
        _atomic_write_json(pointer, latest_pointer_path(resolved_dir))
        rebuild_duckdb_views(resolved_dir)
    else:
        _logger.warning(
            "Quant snapshot %s failed quality gates (%s); preserving latest.json",
            run_date.isoformat(),
            "; ".join(report.failures),
        )
        _record_quality_failure_alert(run_date, report)

    return snap_df, report


def get_symbol_snapshot(
    symbol: str, *, data_dir: Optional[Path] = None
) -> Optional[Dict[str, Any]]:
    """Return latest snapshot data (forensics + freshness) for *symbol*, or None."""
    meta = get_latest_snapshot_meta(data_dir)
    if not meta or not meta.get("path"):
        return None
    snap_path = Path(meta["path"])
    if not snap_path.exists():
        return None

    sym = symbol.strip().upper()
    if not sym:
        return None

    try:
        table = pq.read_table(
            snap_path,
            filters=[("ticker", "==", sym)],
        )
        if table.num_rows == 0:
            return None
        row = table.to_pylist()[0]
    except Exception as exc:
        _logger.debug("Snapshot lookup failed for %s: %s", sym, exc)
        return None

    forensics_raw = row.get("forensics_json")
    forensics: Dict[str, Any] = {}
    if isinstance(forensics_raw, str) and forensics_raw:
        try:
            forensics = json.loads(forensics_raw)
        except json.JSONDecodeError:
            forensics = {}

    price_as_of = row.get("price_as_of")
    latest_filing = row.get("latest_filing_date")

    return {
        "symbol": sym,
        "snapshot_date": meta.get("date"),
        "forensics": {
            "piotroski_f": row.get("piotroski_f"),
            "altman_z": row.get("altman_z"),
            "beneish_m": row.get("beneish_m"),
            "details": forensics,
        },
        "freshness": {
            "price_as_of": (
                price_as_of.isoformat()
                if hasattr(price_as_of, "isoformat")
                else price_as_of
            ),
            "latest_filing_date": (
                latest_filing.isoformat()
                if hasattr(latest_filing, "isoformat")
                else latest_filing
            ),
            "snapshot_date": meta.get("date"),
        },
    }


def load_latest_snapshot_df(
    data_dir: Optional[Path] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Load the latest validated daily snapshot Parquet + metadata (mtime-cached)."""
    global _SNAPSHOT_DF_CACHE
    meta = get_latest_snapshot_meta(data_dir)
    if not meta or not meta.get("path"):
        raise FileNotFoundError("No published quant snapshot (latest.json missing)")
    snap_path = Path(meta["path"])
    if not snap_path.exists():
        raise FileNotFoundError(f"Snapshot Parquet missing: {snap_path}")

    mtime = snap_path.stat().st_mtime
    cache_key = str(snap_path.resolve())
    if (
        _SNAPSHOT_DF_CACHE is not None
        and _SNAPSHOT_DF_CACHE[0] == cache_key
        and _SNAPSHOT_DF_CACHE[1] == mtime
    ):
        return _SNAPSHOT_DF_CACHE[2], _SNAPSHOT_DF_CACHE[3]

    df = pq.read_table(snap_path).to_pandas()
    _SNAPSHOT_DF_CACHE = (cache_key, mtime, df, meta)
    return df, meta
