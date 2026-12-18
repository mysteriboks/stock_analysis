"""Alert log and settings endpoints."""

from typing import Any, Dict, List

from fastapi import APIRouter, HTTPException, Query

from ..schemas import (
    AlertItem,
    AlertSettingsRequest,
    AlertSettingsResponse,
    AlertTestRequest,
)

router = APIRouter(prefix="/api", tags=["alerts"])


def _log_entry_to_item(entry: dict) -> AlertItem:
    return AlertItem(
        symbol=entry.get("symbol", ""),
        timestamp=entry.get("fired_at", entry.get("timestamp", "")),
        reason=entry.get("reason", ""),
        old_rec=entry.get("old_recommendation") or entry.get("old_rec") or None,
        new_rec=entry.get("new_recommendation") or entry.get("new_rec") or None,
        old_confidence=entry.get("old_confidence"),
        new_confidence=entry.get("new_confidence"),
    )


@router.get("/alerts", response_model=List[AlertItem])
def list_alerts(limit: int = Query(200, ge=1, le=1000)) -> List[AlertItem]:
    from ..alerts import get_alert_log

    return [_log_entry_to_item(e) for e in get_alert_log(limit=limit)]


@router.post("/settings/alerts", response_model=dict)
def save_alert_settings(body: AlertSettingsRequest) -> dict:
    from ..alerts import save_alert_settings as _save

    values = body.model_dump()
    if body.alert_smtp_port is not None:
        values["alert_smtp_port"] = str(body.alert_smtp_port)
    _save(values)
    return {"status": "ok"}


@router.get("/settings/alerts", response_model=AlertSettingsResponse)
def get_alert_settings_route() -> AlertSettingsResponse:
    from ..alerts import get_alert_settings, mask_secret

    cfg = get_alert_settings()
    return AlertSettingsResponse(
        alert_email=cfg["alert_email"],
        alert_smtp_host=cfg["alert_smtp_host"],
        alert_smtp_port=cfg["alert_smtp_port"],
        alert_smtp_user=cfg["alert_smtp_user"],
        alert_smtp_password_set=bool(cfg["alert_smtp_password"]),
        alert_webhook_url=cfg["alert_webhook_url"],
        alert_slack_enabled=bool(cfg["alert_slack_enabled"]),
        alert_slack_webhook=mask_secret(cfg["alert_slack_webhook"]),
        alert_slack_configured=bool(cfg["alert_slack_webhook"]),
        alert_discord_enabled=bool(cfg["alert_discord_enabled"]),
        alert_discord_webhook=mask_secret(cfg["alert_discord_webhook"]),
        alert_discord_configured=bool(cfg["alert_discord_webhook"]),
        alert_telegram_enabled=bool(cfg["alert_telegram_enabled"]),
        alert_telegram_bot_token=mask_secret(cfg["alert_telegram_bot_token"]),
        alert_telegram_configured=bool(
            cfg["alert_telegram_bot_token"] and cfg["alert_telegram_chat_id"]
        ),
        alert_telegram_chat_id=cfg["alert_telegram_chat_id"],
    )


@router.post("/alerts/test")
def test_alert_channel_route(body: AlertTestRequest) -> Dict[str, Any]:
    from ..alerts import send_test_channel

    try:
        return send_test_channel(body.channel)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Delivery via {body.channel} failed ({type(exc).__name__})",
        )
