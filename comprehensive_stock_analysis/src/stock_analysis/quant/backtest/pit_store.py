"""Point-in-time month-end Parquet partition builder and benchmark store."""

from __future__ import annotations

import calendar
import io
import logging
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yfinance as yf

from ...config.settings import settings
from ...tools import _http
from ..metrics import compute_metrics
from ..prices import load_corp_actions, load_prices
from ..sec_facts import facts_as_of
from ..snapshot import _MIN_MARKET_CAP, _MIN_MEDIAN_DOLLAR_VOL_20D
from ..ttm import compute_ttm, load_xbrl_tag_aliases
from ..universe import load_security_master

_logger = logging.getLogger(__name__)

_FRED_DTB3_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3"
_DEFAULT_RF_PCT = 2.0


def _resolve_data_dir(data_dir: Optional[Path] = None) -> Path:
    return Path(settings.quant_data_dir) if data_dir is None else Path(data_dir)


def _atomic_write_parquet(df: pd.DataFrame, target: Path, prefix: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(df, preserve_index=False)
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


def _month_end_dates(start_date: date, end_date: date) -> List[date]:
    out: List[date] = []
    cur_y, cur_m = start_date.year, start_date.month
    while (cur_y, cur_m) <= (end_date.year, end_date.month):
        last_day = calendar.monthrange(cur_y, cur_m)[1]
        me = date(cur_y, cur_m, last_day)
        if me >= start_date and me <= end_date:
            out.append(me)
        if cur_m == 12:
            cur_y += 1
            cur_m = 1
        else:
            cur_m += 1
    return out


def _fetch_fred_dtb3() -> Optional[pd.Series]:
    try:
        resp = _http.get(_FRED_DTB3_CSV, timeout=10)
        if resp.status_code != 200 or not resp.text:
            return None
        df = pd.read_csv(io.StringIO(resp.text))
        if "DATE" not in df.columns or "DTB3" not in df.columns:
            return None
        df["DATE"] = pd.to_datetime(df["DATE"]).dt.date
        df["DTB3"] = pd.to_numeric(df["DTB3"], errors="coerce")
        s = df.dropna(subset=["DTB3"]).set_index("DATE")["DTB3"].sort_index()
        return s if not s.empty else None
    except Exception as exc:
        _logger.debug("FRED DTB3 fetch failed, falling back: %s", exc)
        return None


def build_benchmarks(
    *, data_dir: Optional[Path] = None, years: int = 20
) -> pd.DataFrame:
    """Download SPY daily adjusted closes & 3m T-bill yield to benchmarks.parquet."""
    resolved = _resolve_data_dir(data_dir)
    end_d = date.today() + timedelta(days=1)
    start_d = date(max(1995, date.today().year - int(years)), 1, 1)

    spy_df = yf.download(
        "SPY",
        start=start_d.isoformat(),
        end=end_d.isoformat(),
        auto_adjust=False,
        progress=False,
    )
    if spy_df is None or spy_df.empty:
        raise RuntimeError("Failed downloading SPY benchmark prices")

    if isinstance(spy_df.columns, pd.MultiIndex):
        spy_df.columns = spy_df.columns.get_level_values(0)
    spy_df = spy_df.reset_index()
    dt_col = "Date" if "Date" in spy_df.columns else spy_df.columns[0]
    dates = pd.to_datetime(spy_df[dt_col]).dt.date
    close_s = pd.to_numeric(spy_df["Close"], errors="coerce")
    adj_s = pd.to_numeric(
        spy_df["Adj Close"] if "Adj Close" in spy_df.columns else spy_df["Close"],
        errors="coerce",
    )

    out = pd.DataFrame(
        {
            "date": dates,
            "spy_close": close_s.astype("float64"),
            "spy_adj_close": adj_s.astype("float64"),
        }
    ).dropna(subset=["spy_adj_close"])
    out = out.sort_values("date").reset_index(drop=True)
    out["spy_daily_ret"] = out["spy_adj_close"].pct_change().fillna(0.0)

    rf_series = _fetch_fred_dtb3()
    if rf_series is not None:
        aligned = (
            rf_series.reindex(pd.Index(out["date"]))
            .ffill()
            .bfill()
            .fillna(_DEFAULT_RF_PCT)
        )
        out["tbill_annual_pct"] = aligned.to_numpy(dtype="float64")
    else:
        out["tbill_annual_pct"] = _DEFAULT_RF_PCT

    annual_dec = (out["tbill_annual_pct"] / 100.0).clip(lower=0.0)
    out["tbill_daily_ret"] = (1.0 + annual_dec) ** (1.0 / 252.0) - 1.0

    target = resolved / "benchmarks.parquet"
    _atomic_write_parquet(out, target, ".benchmarks_")
    return out


def load_benchmarks(data_dir: Optional[Path] = None) -> pd.DataFrame:
    """Load ``benchmarks.parquet`` if present, else empty DataFrame."""
    target = _resolve_data_dir(data_dir) / "benchmarks.parquet"
    if not target.exists():
        return pd.DataFrame(
            columns=[
                "date",
                "spy_close",
                "spy_adj_close",
                "spy_daily_ret",
                "tbill_annual_pct",
                "tbill_daily_ret",
            ]
        )
    df = pq.read_table(target).to_pandas()
    if not df.empty and "date" in df.columns:
        df["date"] = pd.to_datetime(df["date"]).dt.date
    return df


def build_pit_monthly_partitions(
    *,
    start_date: Optional[date] = None,
    end_date: Optional[date] = None,
    data_dir: Optional[Path] = None,
    apply_liquidity_gate: bool = True,
) -> Dict[str, Any]:
    """Build strict D+1 PIT month-end partitions under ``pit/monthly/``."""
    resolved = _resolve_data_dir(data_dir)
    uni_df = load_security_master(resolved)
    if uni_df.empty:
        raise ValueError("security_master.parquet is empty or missing")

    prices_df = load_prices(resolved)
    if prices_df.empty:
        raise ValueError("prices Parquet partitions are empty or missing")
    corp_df = load_corp_actions(resolved)
    tag_aliases = load_xbrl_tag_aliases()

    prices_df["date"] = pd.to_datetime(prices_df["date"]).dt.date
    min_px_date = prices_df["date"].min()
    max_px_date = prices_df["date"].max()

    s_date = start_date or max(min_px_date, date(2010, 1, 31))
    e_date = end_date or max_px_date
    month_ends = _month_end_dates(s_date, e_date)

    uni_df = uni_df.copy()
    uni_df["first_seen"] = pd.to_datetime(uni_df["first_seen"]).dt.date
    uni_df["last_seen"] = pd.to_datetime(uni_df["last_seen"]).dt.date

    # Earliest trading date per security from actual price history (since
    # security_master.first_seen reflects when the local universe was built,
    # not the issuer's IPO date).
    first_px_by_sid = prices_df.groupby("security_id")["date"].min().to_dict()
    uni_df["_effective_start"] = uni_df.apply(
        lambda r: min(
            r["first_seen"],
            first_px_by_sid.get(str(r["security_id"]), r["first_seen"]),
        ),
        axis=1,
    )

    # Pre-load each CIK's tag-filtered facts once into memory; D+1 visibility
    # and restatement isolation are still strictly enforced via `facts_as_of`.
    needed_tags = sorted(
        {
            t
            for section in tag_aliases.values()
            for tag_list in section.values()
            for t in tag_list
        }
    )
    raw_facts_cache: Dict[str, pd.DataFrame] = {}
    from ..sec_facts import facts_path_for_cik

    for cik in sorted(uni_df["cik"].astype(str).unique()):
        p = facts_path_for_cik(cik, data_dir=resolved)
        if p.exists():
            raw_facts_cache[cik] = pq.read_table(
                p, filters=[("tag", "in", needed_tags)]
            ).to_pandas()

    pit_dir = resolved / "pit" / "monthly"
    pit_dir.mkdir(parents=True, exist_ok=True)
    months_written = 0
    total_rows = 0
    # Companies file 10-Q/10-K ~4x/year: reuse TTM when a CIK has no new
    # filings with `filed < month_end` since the previous month_end.
    ttm_memo: Dict[str, tuple[Optional[date], Dict[str, Any]]] = {}

    for month_end in month_ends:
        # Securities alive at month_end (includes future-delisted names!)
        alive_mask = (uni_df["_effective_start"] <= month_end) & (
            uni_df["active"].astype(bool) | (uni_df["last_seen"] >= month_end)
        )
        alive_df = uni_df[alive_mask].drop(columns=["_effective_start"]).copy()
        if alive_df.empty:
            continue

        # Slice trailing ~400 days of prices up to month_end (no future prices)
        px_win_start = month_end - timedelta(days=420)
        sub_px = prices_df[
            (prices_df["date"] >= px_win_start) & (prices_df["date"] <= month_end)
        ]
        if sub_px.empty:
            continue

        fundamentals_by_cik: Dict[str, Dict[str, Any]] = {}
        for cik in sorted(alive_df["cik"].astype(str).unique()):
            cached_df = raw_facts_cache.get(cik)
            if cached_df is None or cached_df.empty:
                continue
            vis_filed = cached_df.loc[cached_df["filed"] < month_end, "filed"]
            if vis_filed.empty:
                continue
            max_f = vis_filed.max()
            prev = ttm_memo.get(cik)
            if prev is not None and prev[0] == max_f:
                fundamentals_by_cik[cik] = prev[1]
                continue
            facts_df = facts_as_of(cik, month_end, preloaded_df=cached_df)
            ttm_res = compute_ttm(facts_df, month_end, tag_aliases=tag_aliases)
            ttm_memo[cik] = (max_f, ttm_res)
            fundamentals_by_cik[cik] = ttm_res

        snap_df = compute_metrics(
            alive_df,
            sub_px,
            fundamentals_by_cik,
            corp_actions_df=corp_df,
            as_of_date=month_end,
        )
        if apply_liquidity_gate and not snap_df.empty:
            liq = (snap_df["market_cap"] >= _MIN_MARKET_CAP) & (
                snap_df["median_dollar_volume_20d"] >= _MIN_MEDIAN_DOLLAR_VOL_20D
            )
            snap_df = snap_df[liq].reset_index(drop=True)

        if snap_df.empty:
            continue
        snap_df["as_of_date"] = month_end.isoformat()
        target = pit_dir / f"{month_end.strftime('%Y-%m')}.parquet"
        _atomic_write_parquet(snap_df, target, ".pit_")
        months_written += 1
        total_rows += len(snap_df)

    return {
        "months_written": months_written,
        "total_rows": total_rows,
        "pit_dir": str(pit_dir),
    }


def load_pit_months(
    *,
    data_dir: Optional[Path] = None,
    start_month: Optional[str] = None,
    end_month: Optional[str] = None,
) -> Dict[str, pd.DataFrame]:
    """Load PIT monthly Parquet partitions keyed by ``YYYY-MM``."""
    pit_dir = _resolve_data_dir(data_dir) / "pit" / "monthly"
    if not pit_dir.exists():
        return {}
    out: Dict[str, pd.DataFrame] = {}
    for p in sorted(pit_dir.glob("*.parquet")):
        key = p.stem
        if start_month and key < start_month:
            continue
        if end_month and key > end_month:
            continue
        df = pq.read_table(p).to_pandas()
        if not df.empty:
            out[key] = df
    return out
