"""Daily OHLCV price partitions and corporate actions store."""

from __future__ import annotations

import logging
import os
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yfinance as yf

from ..config.settings import settings

_logger = logging.getLogger(__name__)

PRICES_SCHEMA = pa.schema(
    [
        pa.field("security_id", pa.string(), nullable=False),
        pa.field("date", pa.date32(), nullable=False),
        pa.field("open", pa.float64(), nullable=True),
        pa.field("high", pa.float64(), nullable=True),
        pa.field("low", pa.float64(), nullable=True),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("adj_close", pa.float64(), nullable=False),
        pa.field("volume", pa.int64(), nullable=True),
    ]
)

CORP_ACTIONS_SCHEMA = pa.schema(
    [
        pa.field("security_id", pa.string(), nullable=False),
        pa.field("date", pa.date32(), nullable=False),
        pa.field("type", pa.string(), nullable=False),
        pa.field("value", pa.float64(), nullable=False),
    ]
)

_PRICES_COLUMNS = [f.name for f in PRICES_SCHEMA]
_CORP_COLUMNS = [f.name for f in CORP_ACTIONS_SCHEMA]


def _resolve_data_dir(data_dir: Optional[Path] = None) -> Path:
    return Path(settings.quant_data_dir) if data_dir is None else Path(data_dir)


def _atomic_write_parquet(
    df: pd.DataFrame, schema: pa.Schema, target: Path, prefix: str
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    cols = [f.name for f in schema]
    ordered = df[cols].copy()
    table = pa.Table.from_pandas(ordered, schema=schema, preserve_index=False)
    fd, tmp_name = tempfile.mkstemp(
        prefix=prefix, suffix=".parquet.tmp", dir=str(target.parent)
    )
    os.close(fd)
    try:
        pq.write_table(table, tmp_name, compression="snappy")
        os.replace(tmp_name, target)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _empty_prices_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "security_id": pd.Series(dtype="object"),
            "date": pd.Series(dtype="object"),
            "open": pd.Series(dtype="float64"),
            "high": pd.Series(dtype="float64"),
            "low": pd.Series(dtype="float64"),
            "close": pd.Series(dtype="float64"),
            "adj_close": pd.Series(dtype="float64"),
            "volume": pd.Series(dtype="Int64"),
        },
        columns=_PRICES_COLUMNS,
    )


def _empty_corp_actions_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "security_id": pd.Series(dtype="object"),
            "date": pd.Series(dtype="object"),
            "type": pd.Series(dtype="object"),
            "value": pd.Series(dtype="float64"),
        },
        columns=_CORP_COLUMNS,
    )


def _merge_yearly_prices(new_df: pd.DataFrame, data_dir: Optional[Path] = None) -> int:
    if new_df.empty:
        return 0
    base = _resolve_data_dir(data_dir) / "prices"
    df = new_df.copy()
    df["_year"] = df["date"].map(lambda d: d.year)

    years_written = 0
    for year, part in df.groupby("_year"):
        part_clean = part[_PRICES_COLUMNS].copy()
        target = base / f"year={int(year)}.parquet"
        if target.exists():
            existing = pq.read_table(target).to_pandas()
            combined = pd.concat([existing, part_clean], ignore_index=True)
        else:
            combined = part_clean

        combined = (
            combined.dropna(subset=["security_id", "date", "close"])
            .drop_duplicates(subset=["security_id", "date"], keep="last")
            .sort_values(["security_id", "date"])
            .reset_index(drop=True)
        )
        combined["volume"] = combined["volume"].astype("Int64")
        _atomic_write_parquet(
            combined, PRICES_SCHEMA, target, prefix=f".prices_{year}_"
        )
        years_written += 1
    return years_written


def _merge_corp_actions(new_df: pd.DataFrame, data_dir: Optional[Path] = None) -> int:
    if new_df.empty:
        return 0
    target = _resolve_data_dir(data_dir) / "corp_actions.parquet"
    if target.exists():
        existing = pq.read_table(target).to_pandas()
        combined = pd.concat([existing, new_df[_CORP_COLUMNS]], ignore_index=True)
    else:
        combined = new_df[_CORP_COLUMNS].copy()

    combined = (
        combined.drop_duplicates(subset=["security_id", "date", "type"], keep="last")
        .sort_values(["security_id", "date", "type"])
        .reset_index(drop=True)
    )
    _atomic_write_parquet(
        combined, CORP_ACTIONS_SCHEMA, target, prefix=".corp_actions_"
    )
    return len(combined)


def _extract_yf_frame(
    raw: pd.DataFrame, ticker_to_id: Dict[str, str]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if raw is None or raw.empty:
        return _empty_prices_df(), _empty_corp_actions_df()

    price_rows: List[Dict[str, Any]] = []
    action_rows: List[Dict[str, Any]] = []

    is_multi = isinstance(raw.columns, pd.MultiIndex)
    tickers_present = (
        list(dict.fromkeys(raw.columns.get_level_values(0)))
        if is_multi
        else list(ticker_to_id.keys())[:1]
    )

    for sym in tickers_present:
        sec_id = ticker_to_id.get(str(sym).upper())
        if not sec_id:
            continue
        sub = raw[sym] if is_multi else raw
        if sub is None or sub.empty:
            continue

        for idx, row in sub.iterrows():
            dt = idx.date() if hasattr(idx, "date") else idx
            close = row.get("Close")
            if pd.notna(close):
                adj = row.get("Adj Close")
                adj_val = float(adj) if pd.notna(adj) else float(close)
                vol = row.get("Volume")
                vol_val = int(vol) if pd.notna(vol) else None
                price_rows.append(
                    {
                        "security_id": sec_id,
                        "date": dt,
                        "open": (
                            float(row["Open"]) if pd.notna(row.get("Open")) else None
                        ),
                        "high": (
                            float(row["High"]) if pd.notna(row.get("High")) else None
                        ),
                        "low": float(row["Low"]) if pd.notna(row.get("Low")) else None,
                        "close": float(close),
                        "adj_close": adj_val,
                        "volume": vol_val,
                    }
                )
            div = row.get("Dividends")
            if pd.notna(div) and float(div) > 0:
                action_rows.append(
                    {
                        "security_id": sec_id,
                        "date": dt,
                        "type": "dividend",
                        "value": float(div),
                    }
                )
            split = row.get("Stock Splits")
            if pd.notna(split) and float(split) not in (0.0, 1.0):
                action_rows.append(
                    {
                        "security_id": sec_id,
                        "date": dt,
                        "type": "split",
                        "value": float(split),
                    }
                )

    prices_df = (
        pd.DataFrame(price_rows, columns=_PRICES_COLUMNS)
        if price_rows
        else _empty_prices_df()
    )
    if not prices_df.empty:
        prices_df["volume"] = prices_df["volume"].astype("Int64")
    actions_df = (
        pd.DataFrame(action_rows, columns=_CORP_COLUMNS)
        if action_rows
        else _empty_corp_actions_df()
    )
    return prices_df, actions_df


def _fetch_polygon_range(
    universe_df: pd.DataFrame, start_date: date, end_date: date
) -> pd.DataFrame:
    from ..tools.providers.polygon import PolygonProvider

    assert settings.polygon_api_key
    provider = PolygonProvider(settings.polygon_api_key)
    ticker_to_id = {
        str(r["ticker"]).upper(): str(r["security_id"])
        for r in universe_df.to_dict(orient="records")
    }
    rows: List[Dict[str, Any]] = []
    cur = start_date
    while cur <= end_date:
        if cur.weekday() < 5:
            res = provider.get_grouped_daily(cur.isoformat())
            bars = res.get("bars") or {}
            for sym, bar in bars.items():
                sec_id = ticker_to_id.get(str(sym).upper())
                if not sec_id:
                    continue
                vol = bar.get("volume")
                rows.append(
                    {
                        "security_id": sec_id,
                        "date": cur,
                        "open": bar.get("open"),
                        "high": bar.get("high"),
                        "low": bar.get("low"),
                        "close": float(bar["close"]),
                        "adj_close": float(bar.get("adj_close", bar["close"])),
                        "volume": int(vol) if vol is not None else None,
                    }
                )
        cur += timedelta(days=1)

    if not rows:
        return _empty_prices_df()
    df = pd.DataFrame(rows, columns=_PRICES_COLUMNS)
    df["volume"] = df["volume"].astype("Int64")
    return df


def _fetch_yfinance_chunks(
    universe_df: pd.DataFrame,
    start_date: date,
    end_date: date,
    *,
    chunk_size: int = 200,
    max_retries: int = 2,
    sleep_fn: Any = time.sleep,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    active = universe_df[universe_df.get("active", True) == True]  # noqa: E712
    ticker_to_id = {
        str(r["ticker"]).upper(): str(r["security_id"])
        for r in active.to_dict(orient="records")
    }
    tickers = sorted(ticker_to_id.keys())
    if not tickers:
        return _empty_prices_df(), _empty_corp_actions_df()

    end_exclusive = (end_date + timedelta(days=1)).isoformat()
    start_iso = start_date.isoformat()

    price_parts: List[pd.DataFrame] = []
    action_parts: List[pd.DataFrame] = []

    for i in range(0, len(tickers), max(1, chunk_size)):
        chunk = tickers[i : i + max(1, chunk_size)]
        raw = None
        for attempt in range(max_retries + 1):
            try:
                raw = yf.download(
                    chunk if len(chunk) > 1 else chunk[0],
                    start=start_iso,
                    end=end_exclusive,
                    group_by="ticker",
                    auto_adjust=False,
                    actions=True,
                    progress=False,
                    threads=True,
                )
                break
            except Exception as exc:
                _logger.warning(
                    "yfinance chunk download failed (attempt %d): %s", attempt + 1, exc
                )
                if attempt < max_retries:
                    sleep_fn(0.5 * (2**attempt))

        if raw is not None and not raw.empty:
            chunk_map = {t: ticker_to_id[t] for t in chunk}
            p_df, a_df = _extract_yf_frame(raw, chunk_map)
            if not p_df.empty:
                price_parts.append(p_df)
            if not a_df.empty:
                action_parts.append(a_df)

    prices_df = (
        pd.concat(price_parts, ignore_index=True) if price_parts else _empty_prices_df()
    )
    actions_df = (
        pd.concat(action_parts, ignore_index=True)
        if action_parts
        else _empty_corp_actions_df()
    )
    return prices_df, actions_df


def update_prices(
    universe_df: pd.DataFrame,
    start_date: date,
    end_date: date,
    *,
    data_dir: Optional[Path] = None,
    chunk_size: int = 200,
) -> Dict[str, Any]:
    """Fetch daily OHLCV bars for [start_date, end_date] and merge partitions."""
    if universe_df.empty:
        return {"rows_written": 0, "years_written": 0, "corp_actions": 0}

    use_polygon = bool(settings.polygon_api_key) and (end_date - start_date).days <= 30
    actions_df = _empty_corp_actions_df()
    if use_polygon:
        prices_df = _fetch_polygon_range(universe_df, start_date, end_date)
    else:
        prices_df, actions_df = _fetch_yfinance_chunks(
            universe_df, start_date, end_date, chunk_size=chunk_size
        )

    years_written = _merge_yearly_prices(prices_df, data_dir=data_dir)
    actions_total = _merge_corp_actions(actions_df, data_dir=data_dir)
    return {
        "rows_written": len(prices_df),
        "years_written": years_written,
        "corp_actions": actions_total,
        "source": "polygon" if use_polygon else "yfinance",
    }


def backfill_prices(
    universe_df: pd.DataFrame,
    *,
    years: int = 20,
    as_of_date: Optional[date] = None,
    data_dir: Optional[Path] = None,
    chunk_size: int = 200,
) -> Dict[str, Any]:
    """Backfill *years* of daily prices for *universe_df*."""
    end_dt = as_of_date or date.today()
    start_dt = date(end_dt.year - years, end_dt.month, min(end_dt.day, 28))
    return update_prices(
        universe_df,
        start_dt,
        end_dt,
        data_dir=data_dir,
        chunk_size=chunk_size,
    )


def load_prices(
    data_dir: Optional[Path] = None,
    *,
    years: Optional[Sequence[int]] = None,
    security_ids: Optional[Sequence[str]] = None,
) -> pd.DataFrame:
    """Read yearly Parquet price partitions into a single DataFrame."""
    base = _resolve_data_dir(data_dir) / "prices"
    if not base.exists():
        return _empty_prices_df()

    files = sorted(base.glob("year=*.parquet"))
    if years is not None:
        year_set = {f"year={int(y)}.parquet" for y in years}
        files = [f for f in files if f.name in year_set]
    if not files:
        return _empty_prices_df()

    parts = [pq.read_table(f).to_pandas() for f in files]
    df = pd.concat(parts, ignore_index=True)
    if security_ids is not None:
        id_set = set(security_ids)
        df = df[df["security_id"].isin(id_set)].reset_index(drop=True)
    return df


def load_corp_actions(data_dir: Optional[Path] = None) -> pd.DataFrame:
    """Read ``corp_actions.parquet`` (empty if absent)."""
    path = _resolve_data_dir(data_dir) / "corp_actions.parquet"
    if not path.exists():
        return _empty_corp_actions_df()
    return pq.read_table(path).to_pandas()
