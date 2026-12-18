"""User-defined alert rules: price-based rules evaluated by periodic quote
polling (zero LLM calls, safe to run concurrently with an analysis), and
recommendation-based rules evaluated right after a run completes.

Dispatch reuses ``alerts``'s email/webhook/log machinery so a rule firing
looks identical to the built-in recommendation-flip/confidence-drop alerts —
same log, same settings, same channels.
"""

import json
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import db

_logger = logging.getLogger(__name__)

PRICE_RULE_TYPES = {"price_above", "price_below", "pct_move_day"}
POST_RUN_RULE_TYPES = {
    "target_price_hit",
    "stop_loss_hit",
    "recommendation_changed",
    "confidence_dropped",
}
# Calendar rules fire on a date approaching rather than on a price or a run
# outcome, so they are evaluated by the same periodic poll as price rules
# (time passes whether or not anyone runs an analysis) but need their own
# lookup — a quote carries no earnings date.
CALENDAR_RULE_TYPES = {"earnings_within_days"}
SCORE_RULE_TYPES = {"score_cross_above", "score_cross_below"}
DISCLOSURE_RULE_TYPES = {
    "insider_buy_above",
    "super_investor_new_position",
    "convergence_at_least",
}

# Once earnings are N days out they stay within the window every day until they
# happen, so a plain cooldown would re-alert daily. A day is the shortest
# interval at which "earnings are approaching" is new information.
_CALENDAR_MIN_COOLDOWN_MIN = 24 * 60


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def create_rule(
    symbol: str,
    rule_type: str,
    threshold: Optional[float] = None,
    cooldown_min: int = 60,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    row = {
        "id": uuid.uuid4().hex,
        "symbol": symbol,
        "rule_type": rule_type,
        "threshold": threshold,
        "params": params or {},
        "cooldown_min": cooldown_min,
        "enabled": True,
        "created_at": _now_iso(),
    }
    db.add_rule(row)
    return row


def _off_cooldown(rule: Dict[str, Any]) -> bool:
    last = rule.get("last_fired_at")
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - last_dt >= timedelta(
        minutes=rule["cooldown_min"]
    )


def _dispatch(symbol: str, rule: Dict[str, Any], reason: str) -> None:
    from . import alerts

    entry = {
        "symbol": symbol,
        "fired_at": _now_iso(),
        "reason": reason,
        "old_recommendation": None,
        "new_recommendation": None,
        "old_confidence": None,
        "new_confidence": None,
    }
    alerts._append_alert(entry)
    db.record_rule_fired(rule["id"])
    _logger.info("[rule] %s: %s", symbol, reason)
    subject = f"Equity Lens rule alert: {symbol} — {reason}"
    body = f"Symbol: {symbol}\nRule: {rule['rule_type']}\n{reason}\n"
    alerts.dispatch_notification(
        subject,
        body,
        entry,
        fields=[("Symbol", symbol), ("Rule", rule["rule_type"]), ("Trigger", reason)],
    )


# ── Price-based rules (quote-poll evaluator) ──────────────────────────────────
def evaluate_price_rules_for_symbol(
    symbol: str, quote: Optional[Dict[str, Any]] = None
) -> None:
    """Evaluate this symbol's enabled price-type rules against a live quote.
    Never touches token_meter/llm_budget — safe to call from anywhere,
    including while an analysis is running."""
    rules = [
        r
        for r in db.list_rules(symbol)
        if r["enabled"] and r["rule_type"] in PRICE_RULE_TYPES
    ]
    if not rules:
        return
    if quote is None:
        from ..tools.providers import ROUTER

        quote = ROUTER.get_quote(symbol)
    price = quote.get("price") if quote else None
    change_pct = quote.get("change_pct") if quote else None
    if price is None:
        return

    for rule in rules:
        if not _off_cooldown(rule):
            continue
        threshold = rule.get("threshold")
        if threshold is None:
            continue
        fired_reason = None
        if rule["rule_type"] == "price_above" and price > threshold:
            fired_reason = f"price {price:.2f} crossed above {threshold:.2f}"
        elif rule["rule_type"] == "price_below" and price < threshold:
            fired_reason = f"price {price:.2f} crossed below {threshold:.2f}"
        elif (
            rule["rule_type"] == "pct_move_day"
            and change_pct is not None
            and abs(change_pct) >= threshold
        ):
            fired_reason = (
                f"day move {change_pct:+.1f}% reached the {threshold:.1f}% threshold"
            )
        if fired_reason:
            _dispatch(symbol, rule, fired_reason)


def evaluate_calendar_rules_for_symbol(symbol: str) -> None:
    """Fire when this symbol's next earnings date falls inside the threshold.

    ``earnings_within_days`` was previously accepted by the API and listed in
    the UI as an active rule while having no evaluator at all — it could never
    fire, and nothing reported that. Zero LLM calls, so this is safe to run
    alongside an analysis.
    """
    rules = [
        r
        for r in db.list_rules(symbol)
        if r["enabled"] and r["rule_type"] in CALENDAR_RULE_TYPES
    ]
    if not rules:
        return

    from ..tools.providers import ROUTER

    calendar = ROUTER.get_calendar(symbol) or {}
    next_earnings = calendar.get("next_earnings") or {}
    date_str = next_earnings.get("date")
    if not date_str:
        # No scheduled date is a normal state (between cycles, or an ETF) —
        # not a failure, and not something to alert on.
        return
    try:
        earnings_date = datetime.fromisoformat(str(date_str)[:10]).date()
    except ValueError:
        _logger.debug("unparseable earnings date %r for %s", date_str, symbol)
        return

    days_away = (earnings_date - datetime.now(timezone.utc).date()).days
    if days_away < 0:
        return  # already reported

    for rule in rules:
        threshold = rule.get("threshold")
        if threshold is None:
            continue
        # Enforce a floor on the cooldown so an approaching date does not
        # re-alert on every poll cycle for days on end.
        effective = dict(rule)
        effective["cooldown_min"] = max(
            rule.get("cooldown_min") or 0, _CALENDAR_MIN_COOLDOWN_MIN
        )
        if not _off_cooldown(effective):
            continue
        if days_away <= threshold:
            when = "today" if days_away == 0 else f"in {days_away} day(s)"
            _dispatch(
                symbol,
                rule,
                f"earnings {when} on {earnings_date.isoformat()} "
                f"(within the {int(threshold)}-day threshold)",
            )


def evaluate_all_calendar_rules() -> int:
    """Batch entry point for the periodic poll. Returns symbols evaluated."""
    symbols = sorted(
        {
            r["symbol"]
            for r in db.list_rules()
            if r["enabled"] and r["rule_type"] in CALENDAR_RULE_TYPES
        }
    )
    for symbol in symbols:
        try:
            evaluate_calendar_rules_for_symbol(symbol)
        except Exception as exc:  # one bad symbol must not stop the rest
            _logger.warning("calendar rule evaluation failed for %s: %s", symbol, exc)
    return len(symbols)


def evaluate_all_price_rules() -> int:
    """Batch entry point for the periodic quote-poll job. Uses Polygon's
    batch-quote endpoint when configured (one call for every symbol with a
    price rule); otherwise falls back to a per-symbol yfinance quote via the
    router. Returns the number of symbols evaluated."""
    symbols = sorted(
        {
            r["symbol"]
            for r in db.list_rules()
            if r["enabled"] and r["rule_type"] in PRICE_RULE_TYPES
        }
    )
    if not symbols:
        return 0
    from ..tools.providers import ROUTER

    batch = ROUTER.get_batch_quotes(symbols)
    for sym in symbols:
        quote = batch.get(sym) or ROUTER.get_quote(sym)
        evaluate_price_rules_for_symbol(sym, quote=quote)
    return len(symbols)


# ── Post-run rules (recommendation-based) ─────────────────────────────────────
def evaluate_post_run_rules(
    symbol: str,
    new_rec: Optional[Dict[str, Any]],
    prev_rec: Optional[Dict[str, Any]],
) -> None:
    """User-configured recommendation/target/stop-loss rules for *symbol*,
    evaluated right after a run completes — additive to (not a replacement
    for) alerts.check_and_dispatch's built-in recommendation-flip and
    confidence-drop triggers, which fire unconditionally with zero setup."""
    rules = [
        r
        for r in db.list_rules(symbol)
        if r["enabled"] and r["rule_type"] in POST_RUN_RULE_TYPES
    ]
    if not rules or not new_rec:
        return

    price = None
    for rule in rules:
        if not _off_cooldown(rule):
            continue
        fired_reason = None
        if rule["rule_type"] == "recommendation_changed" and prev_rec:
            old_r, new_r = prev_rec.get("recommendation"), new_rec.get("recommendation")
            if old_r and new_r and old_r != new_r:
                fired_reason = f"recommendation changed: {old_r} -> {new_r}"
        elif rule["rule_type"] == "confidence_dropped" and prev_rec:
            old_c, new_c = prev_rec.get("confidence"), new_rec.get("confidence")
            threshold = rule.get("threshold") or 0.2
            both_numeric = isinstance(old_c, (int, float)) and isinstance(
                new_c, (int, float)
            )
            if both_numeric and (old_c - new_c) >= threshold:
                fired_reason = f"confidence dropped {old_c:.0%} -> {new_c:.0%}"
        elif rule["rule_type"] in ("target_price_hit", "stop_loss_hit"):
            level = new_rec.get(
                "target_price"
                if rule["rule_type"] == "target_price_hit"
                else "stop_loss"
            )
            if level is None:
                continue
            if price is None:
                from ..tools.providers import ROUTER

                quote = ROUTER.get_quote(symbol)
                price = quote.get("price")
            if price is None:
                continue
            if rule["rule_type"] == "target_price_hit" and price >= level:
                fired_reason = f"price {price:.2f} reached target {level:.2f}"
            elif rule["rule_type"] == "stop_loss_hit" and price <= level:
                fired_reason = f"price {price:.2f} hit stop-loss {level:.2f}"
        if fired_reason:
            _dispatch(symbol, rule, fired_reason)


# ── Factor & disclosure rules (Phase C, zero LLM calls) ──────────────────────
def _resolve_rule_model(model_key: str) -> Any:
    from ..quant.scoring.presets import get_preset, load_presets
    from ..quant.scoring.schemas import FactorWeight, ScoringModelSpec, UniverseFilter

    presets = load_presets()
    if model_key in presets:
        return presets[model_key]
    saved = db.get_scoring_model(model_key)
    if saved is not None:
        return ScoringModelSpec(
            id=str(saved["id"]),
            name=str(saved["name"]),
            description=str(saved.get("description") or ""),
            method=str(saved["method"]),  # type: ignore[arg-type]
            factors=[
                FactorWeight(**f) for f in json.loads(saved.get("factors_json") or "[]")
            ],
            filters=[
                UniverseFilter(**f)
                for f in json.loads(saved.get("filters_json") or "[]")
            ],
            missing_policy=str(
                saved.get("missing_policy") or "renormalize"
            ),  # type: ignore[arg-type]
            sector_neutral=bool(saved.get("sector_neutral")),
        )
    return get_preset("weighted_ranking")


def evaluate_score_rules(data_dir: Optional[Path] = None) -> int:
    """Evaluate enabled ``score_cross_above`` / ``score_cross_below`` rules."""
    rules = [
        r
        for r in db.list_rules()
        if r["enabled"] and r["rule_type"] in SCORE_RULE_TYPES
    ]
    if not rules:
        return 0

    from ..quant.scoring.engine import score_universe
    from ..quant.snapshot import load_latest_snapshot_df

    try:
        snap_df, _meta = load_latest_snapshot_df(data_dir=data_dir)
    except FileNotFoundError:
        return 0

    by_model: Dict[str, List[Dict[str, Any]]] = {}
    for r in rules:
        if not _off_cooldown(r):
            continue
        p = r.get("params") or {}
        mkey = str(p.get("model_id") or p.get("preset_id") or "weighted_ranking")
        by_model.setdefault(mkey, []).append(r)

    fired = 0
    for mkey, group_rules in by_model.items():
        try:
            spec = _resolve_rule_model(mkey)
            scored = score_universe(snap_df, spec).scored_df
        except Exception as exc:
            _logger.debug("Score rule evaluation skipped (%s): %s", mkey, exc)
            continue
        score_map = {
            str(row["ticker"]).upper(): float(row["composite_score"])
            for row in scored.to_dict(orient="records")
        }
        for rule in group_rules:
            sym = str(rule["symbol"]).upper()
            val = score_map.get(sym)
            thresh = rule.get("threshold")
            if val is None or thresh is None:
                continue
            if rule["rule_type"] == "score_cross_above" and val >= float(thresh):
                _dispatch(
                    sym,
                    rule,
                    f"{spec.name} score {val:.1f} >= {float(thresh):.1f}",
                )
                fired += 1
            elif rule["rule_type"] == "score_cross_below" and val <= float(thresh):
                _dispatch(
                    sym,
                    rule,
                    f"{spec.name} score {val:.1f} <= {float(thresh):.1f}",
                )
                fired += 1
    return fired


def evaluate_insider_rules(since_days: int = 7) -> int:
    """Evaluate enabled ``insider_buy_above`` rules against recent open-market buys."""
    rules = [
        r
        for r in db.list_rules()
        if r["enabled"] and r["rule_type"] == "insider_buy_above"
    ]
    if not rules:
        return 0

    since_iso = (date.today() - timedelta(days=int(since_days))).isoformat()
    fired = 0
    for rule in rules:
        if not _off_cooldown(rule):
            continue
        thresh = rule.get("threshold")
        if thresh is None:
            continue
        sym = str(rule["symbol"]).upper()
        p = rule.get("params") or {}
        csuite_only = bool(p.get("c_suite_only"))
        trades = db.list_insider_trades(
            symbol=sym,
            tx_code="P",
            open_market_only=True,
            min_usd=float(thresh),
            since_date=since_iso,
            limit=50,
        )
        match = None
        for t in trades:
            if csuite_only and t.get("role_bucket") not in {"CEO", "CFO"}:
                continue
            match = t
            break
        if match is not None:
            _dispatch(
                sym,
                rule,
                f"insider open-market buy ${float(match['usd_value']):,.0f} "
                f"by {match['insider_name']} ({match['role_bucket']})",
            )
            fired += 1
    return fired


def evaluate_super_investor_rules(since_days: int = 60) -> int:
    """Evaluate enabled ``super_investor_new_position`` rules."""
    rules = [
        r
        for r in db.list_rules()
        if r["enabled"] and r["rule_type"] == "super_investor_new_position"
    ]
    if not rules:
        return 0

    since_iso = (date.today() - timedelta(days=int(since_days))).isoformat()
    fired = 0
    for rule in rules:
        if not _off_cooldown(rule):
            continue
        sym = str(rule["symbol"]).upper()
        p = rule.get("params") or {}
        mgr_cik = p.get("manager_cik")
        rows = db.list_super_investor_holdings(
            manager_cik=mgr_cik,
            symbol=sym,
            actions=["new"],
            since_filed_date=since_iso,
            limit=20,
        )
        if rows:
            top = rows[0]
            _dispatch(
                sym,
                rule,
                f"{top['manager_name']} disclosed new 13F position "
                f"({top['weight_pct']:.2f}% weight)",
            )
            fired += 1
    return fired


def evaluate_convergence_rules() -> int:
    """Evaluate enabled ``convergence_at_least`` rules against latest signals."""
    rules = [
        r
        for r in db.list_rules()
        if r["enabled"] and r["rule_type"] == "convergence_at_least"
    ]
    if not rules:
        return 0

    signals = db.list_convergence_signals(min_score=1, limit=2000)
    by_sym = {str(s["symbol"]).upper(): s for s in signals}
    fired = 0
    for rule in rules:
        if not _off_cooldown(rule):
            continue
        thresh = rule.get("threshold")
        if thresh is None:
            continue
        sym = str(rule["symbol"]).upper()
        sig = by_sym.get(sym)
        if sig and int(sig["score"]) >= int(float(thresh)):
            _dispatch(
                sym,
                rule,
                f"convergence score reached {sig['score']}/4 "
                f"(>= {int(float(thresh))})",
            )
            fired += 1
    return fired
