"""Point-in-time equal-weight backtest simulation engine."""

from __future__ import annotations

import bisect
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from ..prices import load_corp_actions, load_prices
from ..scoring.engine import score_universe
from ..scoring.schemas import ScoringModelSpec
from ..universe import load_security_master
from .metrics import compute_backtest_metrics
from .pit_store import load_benchmarks, load_pit_months
from .schemas import BacktestRequest, CoverageReport


class _PriceIndex:
    """Pre-indexed O(log D) per-security price/action lookup for fast replay."""

    def __init__(self, prices_df: pd.DataFrame) -> None:
        self.sec_dates: Dict[str, List[date]] = {}
        self.sec_open: Dict[str, np.ndarray] = {}
        self.sec_close: Dict[str, np.ndarray] = {}
        self.sec_adj: Dict[str, np.ndarray] = {}
        self.all_dates: List[date] = []

        if prices_df.empty:
            return

        df = prices_df.copy()
        df["date"] = pd.to_datetime(df["date"]).dt.date
        df = df.sort_values(["security_id", "date"])
        self.all_dates = sorted(df["date"].unique().tolist())

        for sid, grp in df.groupby("security_id", sort=False):
            key = str(sid)
            self.sec_dates[key] = grp["date"].tolist()
            self.sec_close[key] = grp["close"].to_numpy(dtype="float64")
            self.sec_adj[key] = (
                grp["adj_close"].to_numpy(dtype="float64")
                if "adj_close" in grp.columns
                else self.sec_close[key]
            )
            self.sec_open[key] = (
                grp["open"].to_numpy(dtype="float64")
                if "open" in grp.columns
                else self.sec_close[key]
            )

    def trade_date_for_month_end(self, month_end: date) -> Optional[date]:
        idx = bisect.bisect_right(self.all_dates, month_end) - 1
        return self.all_dates[idx] if idx >= 0 else None

    def next_open_after(self, month_end: date) -> Optional[date]:
        idx = bisect.bisect_right(self.all_dates, month_end)
        return self.all_dates[idx] if idx < len(self.all_dates) else None

    def price_on_or_before(
        self, sid: str, dt: date, *, col: str = "adj"
    ) -> Optional[Tuple[date, float]]:
        dates = self.sec_dates.get(sid)
        if not dates:
            return None
        idx = bisect.bisect_right(dates, dt) - 1
        if idx < 0:
            return None
        arr = (
            self.sec_adj[sid]
            if col == "adj"
            else (self.sec_open[sid] if col == "open" else self.sec_close[sid])
        )
        val = float(arr[idx])
        if not np.isfinite(val) or val <= 0:
            val = float(self.sec_close[sid][idx])
        return (dates[idx], val) if np.isfinite(val) and val > 0 else None

    def trailing_return_20d(self, sid: str, end_dt: date) -> Optional[float]:
        dates = self.sec_dates.get(sid)
        if not dates:
            return None
        idx = bisect.bisect_right(dates, end_dt) - 1
        if idx <= 0:
            return None
        prev_idx = max(0, idx - 20)
        p0 = float(self.sec_close[sid][prev_idx])
        p1 = float(self.sec_close[sid][idx])
        if p0 > 0 and np.isfinite(p0) and np.isfinite(p1):
            return (p1 / p0) - 1.0
        return None


def _month_end_from_key(m_key: str) -> date:
    y_s, m_s = m_key.split("-", 1)
    y, m = int(y_s), int(m_s)
    if m == 12:
        return date(y, 12, 31)
    return date(y, m + 1, 1) - timedelta(days=1)


def _compute_coverage(
    months_used: List[str],
    security_master_df: pd.DataFrame,
    px_index: _PriceIndex,
) -> CoverageReport:
    if security_master_df.empty:
        return CoverageReport(
            pit_start_date=months_used[0] if months_used else None,
            pit_end_date=months_used[-1] if months_used else None,
            months_evaluated=max(0, len(months_used) - 1),
            survivorship_biased=True,
            note="Security master unavailable — universe coverage unverified.",
        )

    delisted_df = security_master_df[~security_master_df["active"].astype(bool)]
    delisted_total = len(delisted_df)
    delisted_with_px = sum(
        1
        for sid in delisted_df["security_id"].astype(str)
        if sid in px_index.sec_dates and len(px_index.sec_dates[sid]) > 0
    )
    biased = (delisted_total == 0) or (delisted_with_px < delisted_total)
    note = (
        "Survivorship-biased: keyless yfinance omits delisted equities prior to exit."
        if delisted_total == 0
        else (
            f"Survivorship-biased: {delisted_total - delisted_with_px} of "
            f"{delisted_total} delisted equities lack full exit prices."
            if biased
            else "Delisted equities include full historical and exit prices."
        )
    )
    return CoverageReport(
        pit_start_date=months_used[0] if months_used else None,
        pit_end_date=months_used[-1] if months_used else None,
        months_evaluated=max(0, len(months_used) - 1),
        universe_securities=len(security_master_df),
        delisted_securities_total=delisted_total,
        delisted_with_prices=delisted_with_px,
        survivorship_biased=biased,
        note=note,
    )


def run_backtest(
    model: ScoringModelSpec,
    *,
    req: Optional[BacktestRequest] = None,
    pit_months: Optional[Dict[str, pd.DataFrame]] = None,
    prices_df: Optional[pd.DataFrame] = None,
    corp_actions_df: Optional[pd.DataFrame] = None,
    benchmarks_df: Optional[pd.DataFrame] = None,
    security_master_df: Optional[pd.DataFrame] = None,
    data_dir: Optional[Path] = None,
    progress_cb: Optional[Callable[[float], None]] = None,
) -> Dict[str, Any]:
    """Simulate an equal-weight, monthly-rebalanced PIT backtest."""
    cfg = req or BacktestRequest()
    loaded_pit = (
        pit_months if pit_months is not None else load_pit_months(data_dir=data_dir)
    )
    month_keys = sorted(loaded_pit.keys())
    if len(month_keys) < 2:
        raise ValueError(
            "Need at least 2 monthly PIT partitions to run a backtest "
            "(run `python -m stock_analysis.quant build-pit-store` first)."
        )

    max_partitions = int(cfg.lookback_years) * 12 + 1
    if len(month_keys) > max_partitions:
        month_keys = month_keys[-max_partitions:]

    px_df = prices_df if prices_df is not None else load_prices(data_dir)
    ca_df = (
        corp_actions_df if corp_actions_df is not None else load_corp_actions(data_dir)
    )
    bm_df = benchmarks_df if benchmarks_df is not None else load_benchmarks(data_dir)
    sm_df = (
        security_master_df
        if security_master_df is not None
        else load_security_master(data_dir)
    )

    px_index = _PriceIndex(px_df)

    # Index corporate actions by security_id
    delist_map: Dict[str, List[Tuple[date, str, float]]] = {}
    div_map: Dict[str, List[Tuple[date, float]]] = {}
    if not ca_df.empty:
        ca_work = ca_df.copy()
        ca_work["date"] = pd.to_datetime(ca_work["date"]).dt.date
        for r in ca_work.to_dict(orient="records"):
            sid = str(r["security_id"])
            typ = str(r["type"]).lower()
            dt = r["date"]
            val = float(r.get("value") or 0.0)
            if typ.startswith("delist"):
                delist_map.setdefault(sid, []).append((dt, typ, val))
            elif typ == "dividend" and val > 0:
                div_map.setdefault(sid, []).append((dt, val))

    # Index benchmark series by date
    bm_dates: List[date] = []
    bm_spy_adj: List[float] = []
    bm_rf_cum: List[float] = []
    if not bm_df.empty:
        bm_work = bm_df.sort_values("date").copy()
        bm_work["date"] = pd.to_datetime(bm_work["date"]).dt.date
        bm_dates = bm_work["date"].tolist()
        bm_spy_adj = bm_work["spy_adj_close"].to_numpy(dtype="float64").tolist()
        rf_daily = (
            bm_work["tbill_daily_ret"].to_numpy(dtype="float64")
            if "tbill_daily_ret" in bm_work.columns
            else np.zeros(len(bm_dates))
        )
        bm_rf_cum = np.cumprod(1.0 + rf_daily).tolist()

    def _bm_period_returns(t0: date, t1: date) -> Tuple[float, float]:
        if not bm_dates:
            days = max(1, (t1 - t0).days)
            rf_approx = (1.02 ** (days / 365.0)) - 1.0
            return 0.0, rf_approx
        i0 = max(0, bisect.bisect_right(bm_dates, t0) - 1)
        i1 = max(0, bisect.bisect_right(bm_dates, t1) - 1)
        spy_r = (
            (bm_spy_adj[i1] / bm_spy_adj[i0] - 1.0)
            if bm_spy_adj[i0] > 0 and i1 >= i0
            else 0.0
        )
        rf_r = (
            (bm_rf_cum[i1] / bm_rf_cum[i0] - 1.0)
            if bm_rf_cum[i0] > 0 and i1 >= i0
            else 0.0
        )
        return spy_r, rf_r

    col_mode = "adj" if cfg.reinvest_dividends else "close"
    entry_col = "open" if cfg.rebalance_timing == "next_open" else col_mode

    prev_weights: Dict[str, float] = {}
    monthly_returns: List[Tuple[str, float]] = []
    spy_monthly: List[Tuple[str, float]] = []
    rf_monthly: List[Tuple[str, float]] = []
    turnovers: List[float] = []
    trades: List[Dict[str, Any]] = []
    total_tx_cost = 0.0

    n_steps = len(month_keys) - 1
    for step_idx in range(n_steps):
        m_cur = month_keys[step_idx]
        m_nxt = month_keys[step_idx + 1]
        me_cur = _month_end_from_key(m_cur)
        me_nxt = _month_end_from_key(m_nxt)

        if cfg.rebalance_timing == "next_open":
            t_entry = (
                px_index.next_open_after(me_cur)
                or px_index.trade_date_for_month_end(me_cur)
                or me_cur
            )
            t_exit = (
                px_index.next_open_after(me_nxt)
                or px_index.trade_date_for_month_end(me_nxt)
                or me_nxt
            )
        else:
            t_entry = px_index.trade_date_for_month_end(me_cur) or me_cur
            t_exit = px_index.trade_date_for_month_end(me_nxt) or me_nxt

        pit_df = loaded_pit[m_cur]
        custom_ids = [
            fid
            for fid in (
                [f.metric_id for f in model.factors]
                + [flt.field for flt in cfg.filters]
            )
            if fid.startswith("custom:")
        ]
        if custom_ids:
            from ...web import db as web_db
            from ..formula import materialize_custom_formulas

            pit_df = materialize_custom_formulas(
                pit_df, web_db.list_custom_formulas(), only_ids=custom_ids
            )
        scored_df = score_universe(pit_df, model, filters=cfg.filters).scored_df

        picks = scored_df.head(int(cfg.top_n))
        slot_w = 1.0 / float(cfg.top_n)
        target_weights: Dict[str, float] = {}
        pick_meta: Dict[str, Dict[str, Any]] = {}

        for row in picks.to_dict(orient="records"):
            sid = str(row["security_id"])
            entry_hit = px_index.price_on_or_before(sid, t_entry, col=entry_col)
            if entry_hit is None:
                continue
            target_weights[sid] = slot_w
            pick_meta[sid] = {
                "ticker": str(row["ticker"]),
                "rank": int(row["rank"]),
                "composite_score": float(row["composite_score"]),
                "entry_px": entry_hit[1],
            }

        # Transaction cost & turnover vs previous drifted weights
        all_sids = set(prev_weights) | set(target_weights)
        traded_notional = sum(
            abs(target_weights.get(s, 0.0) - prev_weights.get(s, 0.0)) for s in all_sids
        )
        one_way_turnover = 0.5 * traded_notional
        tx_cost = traded_notional * (float(cfg.tx_cost_bps) / 10_000.0)
        turnovers.append(one_way_turnover)
        total_tx_cost += tx_cost

        spy_r, rf_r = _bm_period_returns(t_entry, t_exit)

        eq_weight_sum = sum(target_weights.values())
        cash_w = max(0.0, 1.0 - eq_weight_sum)
        gross_ret = cash_w * rf_r
        end_weights: Dict[str, float] = {}

        for sid, w_i in target_weights.items():
            meta = pick_meta[sid]
            entry_px = meta["entry_px"]
            exit_reason = "rebalance"
            period_ret: Optional[float] = None

            # Check delisting events within (t_entry, t_exit]
            for d_dt, d_type, _d_val in delist_map.get(sid, []):
                if t_entry < d_dt <= t_exit:
                    exit_reason = d_type
                    if d_type == "delist_bankrupt":
                        period_ret = -1.0
                    elif d_type == "delist_acquired":
                        last_hit = px_index.price_on_or_before(sid, d_dt, col=col_mode)
                        period_ret = (
                            (last_hit[1] / entry_px - 1.0) if last_hit else -1.0
                        )
                    else:
                        t20 = px_index.trailing_return_20d(sid, d_dt)
                        if t20 is not None and t20 > -0.50:
                            last_hit = px_index.price_on_or_before(
                                sid, d_dt, col=col_mode
                            )
                            period_ret = (
                                (last_hit[1] / entry_px - 1.0) if last_hit else -1.0
                            )
                        else:
                            period_ret = -1.0
                    break

            if period_ret is None:
                exit_hit = px_index.price_on_or_before(sid, t_exit, col=col_mode)
                if exit_hit is None:
                    period_ret = 0.0
                else:
                    period_ret = exit_hit[1] / entry_px - 1.0
                    if not cfg.reinvest_dividends:
                        cash_divs = sum(
                            dv
                            for d_dt, dv in div_map.get(sid, [])
                            if t_entry < d_dt <= t_exit
                        )
                        period_ret += cash_divs / entry_px

            gross_ret += w_i * period_ret
            end_weights[sid] = w_i * (1.0 + period_ret)

            trades.append(
                {
                    "month": m_cur,
                    "exit_month": m_nxt,
                    "ticker": meta["ticker"],
                    "security_id": sid,
                    "rank": meta["rank"],
                    "composite_score": round(meta["composite_score"], 2),
                    "weight": round(w_i, 4),
                    "return_pct": round(period_ret * 100.0, 2),
                    "exit_reason": exit_reason,
                }
            )

        denom = 1.0 + gross_ret
        prev_weights = {
            sid: max(0.0, ew / denom) for sid, ew in end_weights.items() if denom > 0
        }
        net_ret = gross_ret - tx_cost
        monthly_returns.append((m_nxt, net_ret))
        spy_monthly.append((m_nxt, spy_r))
        rf_monthly.append((m_nxt, rf_r))

        if progress_cb is not None:
            progress_cb((step_idx + 1) / float(n_steps))

    metrics = compute_backtest_metrics(
        monthly_returns,
        spy_monthly,
        rf_monthly,
        turnovers,
        total_tx_cost,
        start_label=month_keys[0],
    )
    coverage = _compute_coverage(month_keys, sm_df, px_index)

    return {
        "model_name": model.name,
        "config": cfg.model_dump(),
        "coverage": coverage.model_dump(),
        "metrics": metrics,
        "trades": trades,
        "period_returns": [
            {"month": m, "portfolio_ret": r, "spy_ret": sr}
            for (m, r), (_, sr) in zip(monthly_returns, spy_monthly)
        ],
    }
