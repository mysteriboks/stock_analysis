"""Alert dispatcher and alert log/settings persistence (SQLite-backed).

Settings saved via ``POST /api/settings/alerts`` are persisted in the
``settings_kv`` table (see ``web/db.py``) so they survive a restart; ``.env``
/ environment variables remain the fallback for anything never overridden
through the UI.
"""

from __future__ import annotations

import html
import logging
import os
import smtplib
from datetime import datetime
from email.mime.text import MIMEText
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from ..config.settings import settings

_logger = logging.getLogger(__name__)

# settings_kv keys, mirroring the Settings/env fields they can override.
_SETTINGS_FIELDS = (
    "alert_email",
    "alert_smtp_host",
    "alert_smtp_port",
    "alert_smtp_user",
    "alert_smtp_password",
    "alert_webhook_url",
    "alert_slack_enabled",
    "alert_slack_webhook",
    "alert_discord_enabled",
    "alert_discord_webhook",
    "alert_telegram_enabled",
    "alert_telegram_bot_token",
    "alert_telegram_chat_id",
)

_ENV_FALLBACKS = {
    "alert_slack_webhook": "SLACK_WEBHOOK_URL",
    "alert_discord_webhook": "DISCORD_WEBHOOK_URL",
    "alert_telegram_bot_token": "TELEGRAM_BOT_TOKEN",
    "alert_telegram_chat_id": "TELEGRAM_CHAT_ID",
}

_SECRET_FIELDS = (
    "alert_smtp_password",
    "alert_slack_webhook",
    "alert_discord_webhook",
    "alert_telegram_bot_token",
)


def _resolved_setting(key: str) -> str:
    """Persisted UI override wins; otherwise fall back to Settings / env."""
    from . import db

    override = db.get_setting(key)
    if override is not None:
        return override
    val = str(getattr(settings, key, "") or "")
    if val:
        return val
    env_name = _ENV_FALLBACKS.get(key)
    return str(os.environ.get(env_name, "") or "") if env_name else ""


def _bool_setting(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def mask_secret(val: str) -> str:
    """Return a masked preview so secrets are never echoed back in full."""
    s = (val or "").strip()
    if not s:
        return ""
    if s.startswith(("http://", "https://")):
        parts = urlsplit(s)
        tail = s[-6:] if len(s) > 6 else "••••"
        return f"{parts.scheme}://{parts.netloc}/••••{tail}"
    if len(s) <= 6:
        return "••••"
    return f"••••{s[-6:]}"


def get_alert_settings() -> Dict[str, Any]:
    """Resolved alert settings (persisted override > .env default)."""
    raw: Dict[str, Any] = {k: _resolved_setting(k) for k in _SETTINGS_FIELDS}
    try:
        raw["alert_smtp_port"] = (
            int(raw["alert_smtp_port"]) if raw["alert_smtp_port"] else 587
        )
    except ValueError:
        raw["alert_smtp_port"] = 587
    raw["alert_slack_enabled"] = _bool_setting(raw["alert_slack_enabled"])
    raw["alert_discord_enabled"] = _bool_setting(raw["alert_discord_enabled"])
    raw["alert_telegram_enabled"] = _bool_setting(raw["alert_telegram_enabled"])
    return raw


def save_alert_settings(values: Dict[str, Any]) -> None:
    """Persist non-None fields to settings_kv while protecting stored secrets."""
    from . import db

    for key in _SETTINGS_FIELDS:
        if values.get(f"clear_{key}"):
            db.set_setting(key, "")
            continue
        val = values.get(key)
        if val is None:
            continue
        if isinstance(val, bool):
            db.set_setting(key, "true" if val else "false")
            continue
        sval = str(val)
        if key in _SECRET_FIELDS and (not sval or "••••" in sval):
            continue
        db.set_setting(key, sval)


def _deliver_email(subject: str, body: str, cfg: Dict[str, Any]) -> bool:
    if not cfg["alert_email"] or not cfg["alert_smtp_user"]:
        return False
    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = cfg["alert_smtp_user"]
    msg["To"] = cfg["alert_email"]
    with smtplib.SMTP(cfg["alert_smtp_host"], cfg["alert_smtp_port"], timeout=10) as s:
        s.ehlo()
        s.starttls()
        s.login(cfg["alert_smtp_user"], cfg["alert_smtp_password"])
        s.sendmail(cfg["alert_smtp_user"], [cfg["alert_email"]], msg.as_string())
    _logger.info("alert email sent to %s", cfg["alert_email"])
    return True


def _send_email(subject: str, body: str) -> bool:
    try:
        return _deliver_email(subject, body, get_alert_settings())
    except Exception as exc:
        _logger.warning("alert email failed: %s", exc)
        return False


def _deliver_webhook(payload: Dict[str, Any], cfg: Dict[str, Any]) -> bool:
    if not cfg["alert_webhook_url"]:
        return False
    from ..tools._http import SESSION

    resp = SESSION.post(cfg["alert_webhook_url"], json=payload, timeout=10)
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    _logger.info("alert webhook sent")
    return True


def _send_webhook(payload: Dict[str, Any]) -> bool:
    try:
        return _deliver_webhook(payload, get_alert_settings())
    except Exception as exc:
        _logger.warning("alert webhook failed: %s", exc)
        return False


def _send_slack(
    title: str,
    summary: str,
    fields: List[Tuple[str, str]],
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    cfg = cfg or get_alert_settings()
    if not cfg.get("alert_slack_enabled") or not cfg.get("alert_slack_webhook"):
        return False
    from ..tools._http import SESSION

    blocks: List[Dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
        {"type": "section", "text": {"type": "mrkdwn", "text": summary[:2900]}},
    ]
    if fields:
        blocks.append(
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*{k}*\n{v}"} for k, v in fields[:10]
                ],
            }
        )
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        "EquityLens Research Alert — informational only, "
                        "not investment advice."
                    ),
                }
            ],
        }
    )
    resp = SESSION.post(cfg["alert_slack_webhook"], json={"blocks": blocks}, timeout=10)
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    _logger.info("slack alert sent")
    return True


def _send_discord(
    title: str,
    summary: str,
    fields: List[Tuple[str, str]],
    *,
    level: str = "info",
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    cfg = cfg or get_alert_settings()
    if not cfg.get("alert_discord_enabled") or not cfg.get("alert_discord_webhook"):
        return False
    from ..tools._http import SESSION

    color_map = {"pos": 0x16A34A, "neg": 0xDC2626, "info": 0x2563EB}
    embed = {
        "title": title[:256],
        "description": summary[:4000],
        "color": color_map.get(level, 0x2563EB),
        "fields": [
            {"name": k[:256], "value": v[:1024] or "—", "inline": True}
            for k, v in fields[:12]
        ],
        "footer": {"text": "EquityLens — research only, not investment advice."},
    }
    resp = SESSION.post(
        cfg["alert_discord_webhook"], json={"embeds": [embed]}, timeout=10
    )
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    _logger.info("discord alert sent")
    return True


def _send_telegram(
    title: str,
    summary: str,
    fields: List[Tuple[str, str]],
    cfg: Optional[Dict[str, Any]] = None,
) -> bool:
    cfg = cfg or get_alert_settings()
    token = (cfg.get("alert_telegram_bot_token") or "").strip()
    chat_id = (cfg.get("alert_telegram_chat_id") or "").strip()
    if not cfg.get("alert_telegram_enabled") or not token or not chat_id:
        return False
    from ..tools._http import SESSION

    lines = [f"<b>{html.escape(title)}</b>", html.escape(summary)]
    for k, v in fields:
        lines.append(f"• <b>{html.escape(k)}:</b> {html.escape(v)}")
    lines.append("<i>EquityLens — informational only, not investment advice.</i>")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = SESSION.post(
        url,
        json={
            "chat_id": chat_id,
            "text": "\n".join(lines)[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=10,
    )
    if hasattr(resp, "raise_for_status"):
        resp.raise_for_status()
    _logger.info("telegram alert sent to chat %s", chat_id)
    return True


def dispatch_notification(
    subject: str,
    body: str,
    payload: Dict[str, Any],
    *,
    fields: Optional[List[Tuple[str, str]]] = None,
    level: str = "info",
) -> Dict[str, List[str]]:
    """Send an alert across every configured & enabled channel with isolation."""
    cfg = get_alert_settings()
    fld = fields or []
    sent: List[str] = []
    errors: List[str] = []

    def _run_channel(name: str, fn: Any) -> None:
        try:
            res = fn()
            if res is True:
                sent.append(name)
        except Exception as exc:
            _logger.warning("alert %s failed: %s", name, type(exc).__name__)
            errors.append(f"{name}: {type(exc).__name__}")

    _run_channel("email", lambda: _send_email(subject, body))
    _run_channel("webhook", lambda: _send_webhook(payload))
    _run_channel("slack", lambda: _send_slack(subject, body, fld, cfg=cfg))
    _run_channel(
        "discord", lambda: _send_discord(subject, body, fld, level=level, cfg=cfg)
    )
    _run_channel("telegram", lambda: _send_telegram(subject, body, fld, cfg=cfg))
    return {"sent": sent, "errors": errors}


def send_test_channel(channel: str) -> Dict[str, Any]:
    """Send a synthetic test alert to one channel for user verification."""
    cfg = get_alert_settings()
    title = "EquityLens Test Notification"
    summary = "Your EquityLens alert channel is configured and reachable."
    fields = [("Status", "OK"), ("Source", "Manual Test")]
    sample_payload = {
        "symbol": "TEST",
        "reason": summary,
        "fired_at": datetime.now().isoformat(timespec="seconds"),
    }

    if channel == "email":
        if not cfg["alert_email"] or not cfg["alert_smtp_user"]:
            raise ValueError("Alert email and SMTP user must be configured first.")
        _deliver_email(title, summary, cfg)
    elif channel == "webhook":
        if not cfg["alert_webhook_url"]:
            raise ValueError("Webhook URL must be configured first.")
        _deliver_webhook(sample_payload, cfg)
    elif channel == "slack":
        if not cfg["alert_slack_webhook"]:
            raise ValueError("Slack webhook URL must be configured first.")
        _send_slack(title, summary, fields, cfg={**cfg, "alert_slack_enabled": True})
    elif channel == "discord":
        if not cfg["alert_discord_webhook"]:
            raise ValueError("Discord webhook URL must be configured first.")
        _send_discord(
            title, summary, fields, cfg={**cfg, "alert_discord_enabled": True}
        )
    elif channel == "telegram":
        if not cfg["alert_telegram_bot_token"] or not cfg["alert_telegram_chat_id"]:
            raise ValueError("Telegram bot token and chat ID must be configured first.")
        _send_telegram(
            title, summary, fields, cfg={**cfg, "alert_telegram_enabled": True}
        )
    else:
        raise ValueError(f"Unsupported channel: {channel!r}")

    return {"ok": True, "channel": channel, "detail": f"Test sent via {channel}"}


def check_and_dispatch(
    symbol: str,
    new_rec: Optional[Dict[str, Any]],
    prev_rec: Optional[Dict[str, Any]],
) -> None:
    """Compare new vs previous recommendation and fire an alert if warranted."""
    try:
        from . import rules as rules_mod

        rules_mod.evaluate_post_run_rules(symbol, new_rec, prev_rec)
    except Exception as exc:
        _logger.debug("rule evaluation failed for %s: %s", symbol, exc)

    if not new_rec or not prev_rec:
        return

    new_r = new_rec.get("recommendation") or ""
    old_r = prev_rec.get("recommendation") or ""
    new_c = _to_float(new_rec.get("confidence"))
    old_c = _to_float(prev_rec.get("confidence"))

    reasons = []
    if new_r and old_r and new_r != old_r:
        reasons.append(f"recommendation changed: {old_r} -> {new_r}")
    if new_c is not None and old_c is not None and (old_c - new_c) > 0.2:
        reasons.append(f"confidence dropped: {old_c:.0%} -> {new_c:.0%}")

    if not reasons:
        return

    reason_str = "; ".join(reasons)
    entry = {
        "symbol": symbol,
        "fired_at": datetime.now().isoformat(timespec="seconds"),
        "reason": reason_str,
        "old_recommendation": old_r,
        "new_recommendation": new_r,
        "old_confidence": old_c,
        "new_confidence": new_c,
    }
    _append_alert(entry)
    _logger.info("[alert] %s: %s", symbol, reason_str)

    subject = f"Equity Lens alert: {symbol} -- {reason_str}"
    body = (
        f"Symbol: {symbol}\n"
        f"Change: {reason_str}\n"
        f"Previous: {old_r} (confidence {_format_confidence(old_c)})\n"
        f"Current:  {new_r} (confidence {_format_confidence(new_c)})\n"
    )
    fields = [
        ("Symbol", symbol),
        ("Previous", f"{old_r} ({_format_confidence(old_c)})"),
        ("Current", f"{new_r} ({_format_confidence(new_c)})"),
    ]
    level = (
        "pos"
        if "buy" in new_r.lower()
        else ("neg" if "sell" in new_r.lower() else "info")
    )
    dispatch_notification(subject, body, entry, fields=fields, level=level)


def _append_alert(entry: Dict[str, Any]) -> None:
    try:
        from . import db

        db.append_alert(entry)
    except Exception as exc:
        _logger.debug("alert log write failed: %s", exc)


def _to_float(v: Any) -> Optional[float]:
    try:
        f = float(v)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _format_confidence(value: Optional[float]) -> str:
    """Format an optional recommendation confidence for a notification."""
    return f"{value:.0%}" if value is not None else "N/A"


def get_alert_log(limit: int = 200) -> List[Dict[str, Any]]:
    from . import db

    rows = db.list_alerts(limit=limit)
    return [
        {
            "symbol": r["symbol"],
            "fired_at": r["fired_at"],
            "reason": r["reason"],
            "old_recommendation": r["old_recommendation"],
            "new_recommendation": r["new_recommendation"],
            "old_confidence": r["old_confidence"],
            "new_confidence": r["new_confidence"],
        }
        for r in rows
    ]
