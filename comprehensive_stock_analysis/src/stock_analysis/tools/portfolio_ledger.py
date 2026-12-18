"""FIFO cost-basis engine for portfolio holdings — pure functions over a list
of transaction dicts, no I/O. Transactions are the source of truth; positions
(open quantity, average cost, realized P&L) are always derived fresh from
them rather than stored, so a corrected or re-imported transaction history
never leaves stale numbers behind.
"""

from collections import defaultdict, deque
from typing import Any, Dict, List, Optional

_EPS = 1e-9


VALID_ACCOUNT_TYPES = ("taxable", "ira", "roth_ira", "401k")
_TAX_ADVANTAGED_TYPES = {"ira", "roth_ira", "401k"}


def _tx_account(tx: Dict[str, Any]) -> str:
    val = str(tx.get("account") or "").strip()
    return val or "Taxable"


def _tx_account_type(tx: Dict[str, Any]) -> str:
    val = str(tx.get("account_type") or "").strip().lower()
    return val if val in VALID_ACCOUNT_TYPES else "taxable"


def compute_positions(
    transactions: List[Dict[str, Any]],
    *,
    account: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """Derive one position per symbol from its full transaction history.

    Each ``(symbol, account)`` stream is walked oldest-first; buys push a lot
    onto a FIFO queue (fees folded into that lot's per-share cost basis), sells
    consume the oldest lots first inside that same account and accumulate
    realized P&L (fees folded into the sale's per-share proceeds). When
    ``account`` is omitted, open lots across accounts are aggregated cleanly
    per symbol without cross-account FIFO contamination.
    """
    filtered = (
        [t for t in transactions if _tx_account(t) == account]
        if account
        else transactions
    )
    by_symbol_acct: Dict[tuple, List[Dict[str, Any]]] = {}
    for t in filtered:
        key = (t["symbol"], _tx_account(t))
        by_symbol_acct.setdefault(key, []).append(t)

    per_symbol_lots: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    realized_by_symbol: Dict[str, float] = defaultdict(float)
    seen_symbols: Dict[str, None] = {}

    for (symbol, acct), txs in by_symbol_acct.items():
        seen_symbols[symbol] = None
        ordered = sorted(txs, key=lambda t: (t["date"], t.get("id") or 0))
        lots: deque = deque()
        realized_pnl = 0.0

        for t in ordered:
            qty = float(t["qty"])
            price = float(t["price"])
            fees = float(t.get("fees") or 0)
            acct_type = _tx_account_type(t)
            if qty <= 0:
                continue
            if t["side"] == "buy":
                per_share_cost = price + (fees / qty)
                lots.append(
                    {
                        "qty": qty,
                        "cost_basis": per_share_cost,
                        "date": t["date"],
                        "account": acct,
                        "account_type": acct_type,
                    }
                )
            elif t["side"] == "sell":
                remaining = qty
                proceeds_per_share = price - (fees / qty)
                while remaining > _EPS and lots:
                    lot = lots[0]
                    consumed = min(lot["qty"], remaining)
                    realized_pnl += consumed * (proceeds_per_share - lot["cost_basis"])
                    lot["qty"] -= consumed
                    remaining -= consumed
                    if lot["qty"] <= _EPS:
                        lots.popleft()

        realized_by_symbol[symbol] += realized_pnl
        for lot in lots:
            per_symbol_lots[symbol].append(lot)

    positions: Dict[str, Dict[str, Any]] = {}
    for symbol in seen_symbols:
        sym_lots = sorted(per_symbol_lots[symbol], key=lambda lot: lot["date"])
        open_qty = sum(lot["qty"] for lot in sym_lots)
        cost_basis_total = sum(lot["qty"] * lot["cost_basis"] for lot in sym_lots)
        avg_cost = (cost_basis_total / open_qty) if open_qty > _EPS else 0.0

        positions[symbol] = {
            "symbol": symbol,
            "qty": round(open_qty, 6),
            "avg_cost": round(avg_cost, 4),
            "cost_basis_total": round(cost_basis_total, 2),
            "realized_pnl": round(realized_by_symbol[symbol], 2),
            "lots": [
                {
                    "qty": round(lot["qty"], 6),
                    "cost_basis": round(lot["cost_basis"], 4),
                    "date": lot["date"],
                    "account": lot["account"],
                    "account_type": lot["account_type"],
                }
                for lot in sym_lots
            ],
        }
    return positions


def parse_transactions_csv(text: str) -> List[Dict[str, Any]]:
    """Parse a generic broker-export CSV:
    date,symbol,side,qty,price[,fees][,note][,account][,account_type].
    Returns a list of transaction dicts ready for db.add_transaction, or raises
    ValueError with a line-numbered message on the first malformed row.
    """
    import csv
    import io

    from ..symbols import safe_symbol

    reader = csv.DictReader(io.StringIO(text.strip()))
    required = {"date", "symbol", "side", "qty", "price"}
    if reader.fieldnames is None or not required.issubset(
        {f.strip().lower() for f in reader.fieldnames}
    ):
        raise ValueError(f"CSV header must include: {', '.join(sorted(required))}")

    rows: List[Dict[str, Any]] = []
    for i, raw in enumerate(reader, start=2):  # header is line 1
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
        symbol = safe_symbol(row.get("symbol", ""))
        if not symbol:
            raise ValueError(f"line {i}: invalid symbol {row.get('symbol')!r}")
        side = row.get("side", "").lower()
        if side not in ("buy", "sell"):
            raise ValueError(
                f"line {i}: side must be 'buy' or 'sell', got {row.get('side')!r}"
            )
        try:
            qty = float(row["qty"])
            price = float(row["price"])
            fees = float(row["fees"]) if row.get("fees") else 0.0
        except ValueError as exc:
            raise ValueError(f"line {i}: non-numeric qty/price/fees ({exc})")
        if qty <= 0 or price < 0:
            raise ValueError(f"line {i}: qty must be positive and price non-negative")
        date = row.get("date", "")
        if not date:
            raise ValueError(f"line {i}: date is required")
        account = row.get("account") or "Taxable"
        account_type = (row.get("account_type") or "taxable").lower()
        if account_type not in VALID_ACCOUNT_TYPES:
            raise ValueError(
                f"line {i}: account_type must be one of "
                f"{', '.join(VALID_ACCOUNT_TYPES)}, got {account_type!r}"
            )
        rows.append(
            {
                "symbol": symbol,
                "side": side,
                "qty": qty,
                "price": price,
                "fees": fees,
                "date": date,
                "note": row.get("note", ""),
                "account": account,
                "account_type": account_type,
            }
        )
    return rows


def build_value_series(
    transactions: List[Dict[str, Any]],
    prices: "Any",
    *,
    account: Optional[str] = None,
) -> "Any":
    """Reconstruct historical portfolio value from transactions x daily closes.

    ``prices`` is a pandas DataFrame indexed by date with one column per held
    symbol (as returned by e.g. ``yf.download(symbols)["Close"]``). For each
    symbol, the quantity held is a step function that changes only on
    transaction dates (buys add, sells subtract) — that cumulative quantity is
    forward-filled across ``prices``' full date range and multiplied by that
    day's close, then summed across symbols. Symbols with a transaction but no
    matching price column are silently skipped (e.g. a delisted ticker).

    Returns a pandas Series of portfolio value indexed by date; empty if there
    are no transactions or no overlapping price data.
    """
    import pandas as pd

    filtered = (
        [t for t in transactions if _tx_account(t) == account]
        if account
        else transactions
    )
    if not filtered or prices is None or len(prices) == 0:
        return pd.Series(dtype=float)

    changes_by_symbol: Dict[str, Dict[str, float]] = defaultdict(dict)
    for t in filtered:
        signed = float(t["qty"]) if t["side"] == "buy" else -float(t["qty"])
        d = t["date"]
        changes_by_symbol[t["symbol"]][d] = (
            changes_by_symbol[t["symbol"]].get(d, 0.0) + signed
        )

    qty_columns: Dict[str, "Any"] = {}
    for symbol, changes in changes_by_symbol.items():
        if symbol not in prices.columns:
            continue
        s = pd.Series(changes)
        s.index = pd.to_datetime(s.index)
        s = s.sort_index().cumsum()
        qty_columns[symbol] = s.reindex(prices.index, method="ffill").fillna(0)

    if not qty_columns:
        return pd.Series(dtype=float)

    qty_df = pd.DataFrame(qty_columns).fillna(0)
    value = (qty_df * prices[qty_df.columns]).sum(axis=1)
    return value[
        value.index
        >= min(
            pd.to_datetime(d)
            for d in (c for changes in changes_by_symbol.values() for c in changes)
        )
    ]


def compute_benchmark_comparison(
    portfolio_value: "Any",
    benchmark_prices: "Any",
    risk_free_rate: float = 0.02,
) -> Dict[str, Any]:
    """Index both series to 100 at their common start date and compute
    alpha/beta/Sharpe for the portfolio vs the benchmark. Both inputs are
    pandas Series indexed by date. Returns {} when there's insufficient
    overlapping history (fewer than 5 common trading days) to mean anything.
    """
    import numpy as np

    common = portfolio_value.index.intersection(benchmark_prices.index)
    pv = portfolio_value.reindex(common).dropna()
    bp = benchmark_prices.reindex(common).dropna()
    common = pv.index.intersection(bp.index)
    pv, bp = pv.reindex(common), bp.reindex(common)
    if len(pv) < 5 or pv.iloc[0] <= 0 or bp.iloc[0] <= 0:
        return {}

    port_ret = pv.pct_change().dropna()
    bench_ret = bp.pct_change().dropna()
    ret_common = port_ret.index.intersection(bench_ret.index)
    port_ret, bench_ret = port_ret.reindex(ret_common), bench_ret.reindex(ret_common)
    if len(port_ret) < 2:
        return {}

    cov = np.cov(port_ret.values, bench_ret.values)
    bench_var = cov[1, 1]
    beta: Optional[float] = float(cov[0, 1] / bench_var) if bench_var > 0 else None

    ann_port_ret = float(port_ret.mean() * 252)
    ann_bench_ret = float(bench_ret.mean() * 252)
    alpha: Optional[float] = (
        ann_port_ret - (risk_free_rate + beta * (ann_bench_ret - risk_free_rate))
        if beta is not None
        else None
    )
    ann_vol = float(port_ret.std() * np.sqrt(252))
    sharpe: Optional[float] = (
        (ann_port_ret - risk_free_rate) / ann_vol if ann_vol > 0 else None
    )

    pv_indexed = (pv / pv.iloc[0] * 100).round(2)
    bp_indexed = (bp / bp.iloc[0] * 100).round(2)

    return {
        "portfolio_indexed": [
            {"date": d.strftime("%Y-%m-%d"), "value": float(v)}
            for d, v in pv_indexed.items()
        ],
        "benchmark_indexed": [
            {"date": d.strftime("%Y-%m-%d"), "value": float(v)}
            for d, v in bp_indexed.items()
        ],
        "alpha_annualized_pct": round(alpha * 100, 2) if alpha is not None else None,
        "beta": round(beta, 3) if beta is not None else None,
        "sharpe_ratio": round(sharpe, 3) if sharpe is not None else None,
    }


def find_tlh_candidates(
    transactions: List[Dict[str, Any]],
    prices: Dict[str, float],
    *,
    min_loss_usd: float = 250.0,
    min_loss_pct: float = 5.0,
    as_of_date: Optional[str] = None,
    account: Optional[str] = None,
) -> Dict[str, Any]:
    """Identify open taxable FIFO tax-loss harvesting lots & ±30d wash-sale risks.

    Pure function (no I/O). Only lots held in ``taxable`` accounts are eligible
    for TLH, while ±30-day replacement buys are scanned across **all** accounts
    so cross-account purchases (including permanent IRS disallowance from IRA /
    Roth IRA / 401k buys per Rev. Rul. 2008-5) are flagged accurately.
    """
    from datetime import date

    ref_date = date.fromisoformat(as_of_date) if as_of_date else date.today()
    positions = compute_positions(transactions, account=account)

    # Index ALL buys per symbol across every account for ±30-day wash-sale checks
    buy_events_by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for t in transactions:
        if str(t.get("side", "")).lower() == "buy" and t.get("date"):
            try:
                bd = date.fromisoformat(str(t["date"])[:10])
            except ValueError:
                continue
            buy_events_by_sym[str(t["symbol"]).upper()].append(
                {
                    "date": bd,
                    "account": _tx_account(t),
                    "account_type": _tx_account_type(t),
                    "qty": float(t.get("qty") or 0.0),
                }
            )

    candidates: List[Dict[str, Any]] = []
    total_loss = 0.0
    wash_count = 0
    ira_permanent_count = 0

    for sym, pos in sorted(positions.items()):
        if pos["qty"] <= _EPS:
            continue
        cur_px = prices.get(sym)
        if cur_px is None or cur_px <= 0:
            continue

        sym_buys = buy_events_by_sym.get(sym.upper(), [])
        for lot in pos.get("lots") or []:
            lot_acct = str(lot.get("account") or "Taxable")
            lot_acct_type = str(lot.get("account_type") or "taxable").lower()
            if lot_acct_type in _TAX_ADVANTAGED_TYPES:
                continue  # Tax-advantaged accounts cannot harvest tax losses

            qty = float(lot["qty"])
            cost = float(lot["cost_basis"])
            if qty <= _EPS or cost <= _EPS:
                continue
            cost_total = qty * cost
            mkt_val = qty * float(cur_px)
            unrealized = mkt_val - cost_total
            unrealized_pct = (unrealized / cost_total) * 100.0
            if unrealized > -abs(min_loss_usd) or unrealized_pct > -abs(min_loss_pct):
                continue

            lot_date_str = str(lot["date"])[:10]
            try:
                lot_dt = date.fromisoformat(lot_date_str)
                days_held = max(0, (ref_date - lot_dt).days)
            except ValueError:
                lot_dt = None
                days_held = 0
            term = "long_term" if days_held > 365 else "short_term"

            # Wash-sale risk: any buy across ANY account within ±30 days of ref_date
            triggers = [
                {
                    "date": ev["date"].isoformat(),
                    "account": ev["account"],
                    "account_type": ev["account_type"],
                    "qty": round(ev["qty"], 6),
                }
                for ev in sym_buys
                if abs((ref_date - ev["date"]).days) <= 30
            ]
            wash_risk = len(triggers) > 0
            if not wash_risk:
                wash_scope = "none"
                wash_reason = None
            elif any(tr["account_type"] in _TAX_ADVANTAGED_TYPES for tr in triggers):
                wash_scope = "cross_account_ira_permanent"
                ira_permanent_count += 1
                ira_accts = ", ".join(
                    sorted(
                        {
                            tr["account"]
                            for tr in triggers
                            if tr["account_type"] in _TAX_ADVANTAGED_TYPES
                        }
                    )
                )
                dates_txt = ", ".join(tr["date"] for tr in triggers[:3])
                wash_reason = (
                    f"Permanent disallowance risk: ±30d buy in {ira_accts} "
                    f"({dates_txt})"
                )
            elif any(tr["account"] != lot_acct for tr in triggers):
                wash_scope = "cross_account_taxable"
                dates_txt = ", ".join(tr["date"] for tr in triggers[:3])
                wash_reason = f"Cross-account buy within ±30 days ({dates_txt})"
            else:
                wash_scope = "same_account"
                dates_txt = ", ".join(tr["date"] for tr in triggers[:3])
                wash_reason = f"Purchase within ±30 days ({dates_txt})"

            if wash_risk:
                wash_count += 1
            total_loss += abs(unrealized)

            candidates.append(
                {
                    "symbol": sym,
                    "account": lot_acct,
                    "account_type": lot_acct_type,
                    "lot_date": lot_date_str,
                    "qty": round(qty, 6),
                    "cost_basis": round(cost, 4),
                    "current_price": round(float(cur_px), 4),
                    "cost_total": round(cost_total, 2),
                    "market_value": round(mkt_val, 2),
                    "unrealized_loss": round(unrealized, 2),
                    "unrealized_loss_pct": round(unrealized_pct, 2),
                    "days_held": days_held,
                    "term": term,
                    "wash_sale_risk": wash_risk,
                    "wash_sale_scope": wash_scope,
                    "wash_sale_triggers": triggers,
                    "wash_sale_reason": wash_reason,
                }
            )

    candidates.sort(key=lambda c: c["unrealized_loss"])
    return {
        "as_of_date": ref_date.isoformat(),
        "account": account,
        "min_loss_usd": float(min_loss_usd),
        "min_loss_pct": float(min_loss_pct),
        "count": len(candidates),
        "total_harvestable_loss": round(total_loss, 2),
        "wash_sale_flagged_count": wash_count,
        "ira_permanent_risk_count": ira_permanent_count,
        "candidates": candidates,
    }
