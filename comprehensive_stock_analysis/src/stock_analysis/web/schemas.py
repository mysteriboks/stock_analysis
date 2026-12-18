"""Pydantic request/response models for the web API."""

import math
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from ..symbols import safe_symbol

# Ticker / fund symbol: 1–10 chars, uppercase letters, digits, dot, hyphen.
_SYMBOL_RE = r"^[A-Z][A-Z0-9.\-]{0,9}$"
_CATEGORY_KEYS = Literal["extraction", "quantitative", "narrative", "synthesis"]


class CategoryModelOverride(BaseModel):
    """Per-category provider/model override (both optional)."""

    provider: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=160)

    @field_validator("provider", "model", mode="before")
    @classmethod
    def _blank_to_none(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        value = str(v).strip()
        return value or None


class AnalyzeRequest(BaseModel):
    """Body for POST /api/analyze."""

    symbol: str
    depth: Literal["quick", "standard", "deep"] = "standard"
    asset_type: Literal["auto", "stock", "etf"] = "auto"
    use_cache: bool = True
    llm_provider: Optional[str] = Field(None, max_length=64)
    model: Optional[str] = Field(None, max_length=160)
    category_models: Optional[Dict[_CATEGORY_KEYS, CategoryModelOverride]] = None
    # Reuse specialist stage outputs already on disk and re-run only what is
    # missing. Set when refreshing a run that finished incomplete, so the user
    # does not pay again for the stages that already succeeded.
    resume: bool = False
    # Override the re-run window. The UI sets this only after telling the user
    # how recent the existing analysis is and having them confirm.
    force: bool = False

    @field_validator("symbol")
    @classmethod
    def _normalize_symbol(cls, v: str) -> str:
        import re

        v = (v or "").strip().upper()
        if not re.match(_SYMBOL_RE, v):
            raise ValueError("symbol must be 1–10 chars: letters, digits, '.', '-'")
        return v

    @field_validator("llm_provider", "model", mode="before")
    @classmethod
    def _blank_to_none(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        value = str(v).strip()
        return value or None

    @field_validator("category_models")
    @classmethod
    def _strip_empty_categories(
        cls, v: Optional[Dict[_CATEGORY_KEYS, CategoryModelOverride]]
    ) -> Optional[Dict[_CATEGORY_KEYS, CategoryModelOverride]]:
        if not v:
            return None
        cleaned = {k: ov for k, ov in v.items() if ov.provider or ov.model}
        return cleaned or None


class JobState(BaseModel):
    """Snapshot returned by GET /api/jobs/{id}."""

    id: str
    symbol: str
    company_name: Optional[str] = None
    depth: str
    asset_type: str
    origin: str = "manual"
    state: Literal["queued", "running", "completed", "failed", "aborted", "interrupted"]
    stage: Optional[str] = None
    activity: Optional[str] = None
    progress: float = 0.0
    queue_position: int = 0
    # Totals are ints; by_category maps category → its own totals dict.
    token_usage: Dict[str, Any] = Field(default_factory=dict)
    models_used: Dict[str, Any] = Field(default_factory=dict)
    llm_calls: int = 0
    error: Optional[str] = None
    result_ready: bool = False
    recommendation: Optional[Dict[str, Any]] = None
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    elapsed_seconds: float = 0.0
    stage_timings: Dict[str, float] = Field(default_factory=dict)
    estimated_total_seconds: Optional[float] = None
    estimated_remaining_seconds: Optional[float] = None


class AnalyzeResponse(BaseModel):
    job_id: str
    state: str


class DurationEstimateResponse(BaseModel):
    depth: str
    resume: bool = False
    source: Literal["history", "default"]
    estimated_total_seconds: float
    stage_estimates: Dict[str, float] = Field(default_factory=dict)


class QueueItem(BaseModel):
    id: str
    symbol: str
    depth: str
    origin: str = "manual"
    state: str
    created_at: Optional[str] = None


class QueueResponse(BaseModel):
    active_id: Optional[str] = None
    items: List[QueueItem]


class HistoryItem(BaseModel):
    symbol: str
    name: Optional[str] = None
    sector: Optional[str] = None
    status: str = "completed"  # completed | aborted | failed | incomplete
    asset_type: Optional[str] = None
    recommendation: Optional[str] = None
    summary: Optional[str] = None
    target_price: Optional[float] = None
    confidence: Optional[Any] = None
    risk_level: Optional[str] = None
    current_price: Optional[float] = None
    market_cap: Optional[float] = None
    pe_ratio: Optional[float] = None
    high_52w: Optional[float] = None
    low_52w: Optional[float] = None
    beta: Optional[float] = None
    dividend_yield: Optional[float] = None
    aum_bn: Optional[float] = None
    expense_ratio: Optional[float] = None
    distribution_yield: Optional[float] = None
    ytd_return: Optional[float] = None
    # Post-run display-contract verdict (run_review.py). Anything added to the
    # gallery payload must be declared here — response_model filtering silently
    # drops undeclared keys, so an omission looks like missing data, not a bug.
    review: Optional[Dict[str, Any]] = None
    # Stages the flow could not produce. A degraded run still reports
    # "completed", so the tile needs these to say so honestly.
    degradations: List[str] = Field(default_factory=list)
    has_html: bool = False
    has_chart: bool = False
    spark: List[float] = Field(default_factory=list)
    mtime: Optional[str] = None


class HistoryResponse(BaseModel):
    items: List[HistoryItem]


class PortfolioRequest(BaseModel):
    symbols: List[str]
    period: str = "1y"
    risk_free_rate: float = Field(0.02, ge=0.0, le=0.2)
    weights: Optional[Dict[str, float]] = None

    @field_validator("symbols")
    @classmethod
    def _check_symbols(cls, v: List[str]) -> List[str]:
        import re

        cleaned = [(s or "").strip().upper() for s in v]
        for s in cleaned:
            if not re.match(_SYMBOL_RE, s):
                raise ValueError(f"invalid symbol: {s!r}")
        if len(cleaned) < 2:
            raise ValueError("at least 2 symbols required")
        if len(cleaned) > 20:
            raise ValueError("max 20 symbols")
        return cleaned

    @field_validator("weights")
    @classmethod
    def _check_weights(
        cls, v: Optional[Dict[str, float]]
    ) -> Optional[Dict[str, float]]:
        if v is None:
            return v
        normalized = {}
        for symbol, weight in v.items():
            normalized_symbol = safe_symbol(symbol)
            if not normalized_symbol:
                raise ValueError(f"invalid weight symbol: {symbol!r}")
            if not math.isfinite(weight) or weight < 0:
                raise ValueError("weights must be finite, non-negative values")
            normalized[normalized_symbol] = weight
        total = sum(normalized.values())
        if abs(total - 1.0) > 0.01:
            raise ValueError(f"weights must sum to 1.0 (got {total:.4f})")
        return normalized

    @model_validator(mode="after")
    def _weights_match_symbols(self) -> "PortfolioRequest":
        if self.weights is not None and set(self.weights) != set(self.symbols):
            raise ValueError("weights must contain exactly the requested symbols")
        return self


class PortfolioResponse(BaseModel):
    symbols: List[str]
    period: str
    correlation_matrix: Dict[str, Any]
    individual_metrics: Dict[str, Any]
    equal_weight_allocation: Dict[str, float]
    min_variance_weights: Dict[str, float]
    portfolio_weights: Dict[str, float]
    allocation_method: str
    portfolio_metrics: Dict[str, Any]


class WatchlistAddRequest(BaseModel):
    symbol: str
    notes: str = ""

    @field_validator("symbol")
    @classmethod
    def _normalize(cls, v: str) -> str:
        import re

        v = (v or "").strip().upper()
        if not re.match(_SYMBOL_RE, v):
            raise ValueError("invalid symbol")
        return v


class WatchlistItem(BaseModel):
    symbol: str
    added_at: str
    notes: str = ""


class WatchlistResponse(BaseModel):
    items: List[WatchlistItem]


class WatchlistAnalyzeRequest(BaseModel):
    depth: Literal["quick", "standard", "deep"] = "standard"
    use_cache: bool = True


class RecommendationDiff(BaseModel):
    has_diff: bool
    symbol: str
    message: Optional[str] = None
    current: Optional[Dict[str, Any]] = None
    previous: Optional[Dict[str, Any]] = None
    recommendation_changed: bool = False
    target_price_delta: Optional[float] = None
    confidence_delta: Optional[float] = None
    new_risks: List[str] = Field(default_factory=list)
    removed_risks: List[str] = Field(default_factory=list)
    new_opportunities: List[str] = Field(default_factory=list)
    removed_opportunities: List[str] = Field(default_factory=list)


class AlertItem(BaseModel):
    symbol: str
    timestamp: str
    reason: str
    old_rec: Optional[str] = None
    new_rec: Optional[str] = None
    old_confidence: Optional[float] = None
    new_confidence: Optional[float] = None


class AlertsResponse(BaseModel):
    items: List[AlertItem]


class RecHistoryItem(BaseModel):
    recorded_at: str
    recommendation: Optional[str] = None
    target_price: Optional[float] = None
    stop_loss: Optional[float] = None
    confidence: Optional[float] = None
    price_at_rec: Optional[float] = None


class RecHistoryResponse(BaseModel):
    symbol: str
    items: List[RecHistoryItem]


class AlertSettingsRequest(BaseModel):
    alert_email: Optional[str] = None
    alert_smtp_host: Optional[str] = None
    alert_smtp_port: Optional[int] = None
    alert_smtp_user: Optional[str] = None
    alert_smtp_password: Optional[str] = None
    alert_webhook_url: Optional[str] = None
    alert_slack_enabled: Optional[bool] = None
    alert_slack_webhook: Optional[str] = None
    alert_discord_enabled: Optional[bool] = None
    alert_discord_webhook: Optional[str] = None
    alert_telegram_enabled: Optional[bool] = None
    alert_telegram_bot_token: Optional[str] = None
    alert_telegram_chat_id: Optional[str] = None
    clear_alert_slack_webhook: Optional[bool] = None
    clear_alert_discord_webhook: Optional[bool] = None
    clear_alert_telegram_bot_token: Optional[bool] = None

    @field_validator(
        "alert_webhook_url", "alert_slack_webhook", "alert_discord_webhook"
    )
    @classmethod
    def _validate_webhook_url(cls, v: Optional[str]) -> Optional[str]:
        if not v or "••••" in v:
            return v
        if not v.lower().startswith(("http://", "https://")):
            raise ValueError("webhook URL must start with http:// or https://")
        return v


class AlertSettingsResponse(BaseModel):
    alert_email: str
    alert_smtp_host: str
    alert_smtp_port: int
    alert_smtp_user: str
    alert_smtp_password_set: bool
    alert_webhook_url: str
    alert_slack_enabled: bool = False
    alert_slack_webhook: str = ""
    alert_slack_configured: bool = False
    alert_discord_enabled: bool = False
    alert_discord_webhook: str = ""
    alert_discord_configured: bool = False
    alert_telegram_enabled: bool = False
    alert_telegram_bot_token: str = ""
    alert_telegram_configured: bool = False
    alert_telegram_chat_id: str = ""


class AlertTestRequest(BaseModel):
    channel: Literal["email", "webhook", "slack", "discord", "telegram"]


class ScheduleCreateRequest(BaseModel):
    target: str  # "watchlist" or a specific symbol
    cron_expr: str
    depth: Literal["quick", "standard", "deep"] = "standard"
    use_cache: bool = False
    monitor_only: bool = False

    @field_validator("target")
    @classmethod
    def _validate_target(cls, v: str) -> str:
        import re

        v = (v or "").strip().upper()
        if v == "WATCHLIST":
            return "watchlist"
        if not re.match(_SYMBOL_RE, v):
            raise ValueError("target must be 'watchlist' or a valid ticker symbol")
        return v

    @field_validator("cron_expr")
    @classmethod
    def _validate_cron(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("cron_expr is required")
        return v.strip()


class ScheduleItem(BaseModel):
    id: str
    target: str
    cron_expr: str
    depth: str
    use_cache: bool
    monitor_only: bool
    enabled: bool
    created_at: str
    last_run_at: Optional[str] = None
    last_result: Optional[str] = None

    @field_validator("use_cache", "monitor_only", "enabled", mode="before")
    @classmethod
    def _int_to_bool(cls, v: Any) -> bool:
        return bool(v)


_RULE_TYPES = (
    "price_above",
    "price_below",
    "pct_move_day",
    "target_price_hit",
    "stop_loss_hit",
    "recommendation_changed",
    "confidence_dropped",
    "earnings_within_days",
    "score_cross_above",
    "score_cross_below",
    "insider_buy_above",
    "super_investor_new_position",
    "convergence_at_least",
)


class RuleCreateRequest(BaseModel):
    symbol: str
    rule_type: Literal[_RULE_TYPES]  # type: ignore[valid-type]
    threshold: Optional[float] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    cooldown_min: int = Field(60, ge=1, le=1440)

    @field_validator("symbol")
    @classmethod
    def _validate_symbol(cls, v: str) -> str:
        s = safe_symbol(v)
        if not s:
            raise ValueError("invalid symbol")
        return s

    @model_validator(mode="after")
    def _threshold_required_for_price_rules(self) -> "RuleCreateRequest":
        needs_threshold = {
            "price_above",
            "price_below",
            "pct_move_day",
            "earnings_within_days",
            "score_cross_above",
            "score_cross_below",
            "insider_buy_above",
            "convergence_at_least",
        }
        if self.rule_type in needs_threshold and self.threshold is None:
            raise ValueError(f"rule_type {self.rule_type!r} requires a threshold")
        return self


class RuleItem(BaseModel):
    id: str
    symbol: str
    rule_type: str
    threshold: Optional[float] = None
    params: Dict[str, Any] = Field(default_factory=dict)
    cooldown_min: int
    enabled: bool
    created_at: str
    last_fired_at: Optional[str] = None

    @field_validator("enabled", mode="before")
    @classmethod
    def _int_to_bool(cls, v: Any) -> bool:
        return bool(v)


class TransactionCreateRequest(BaseModel):
    symbol: str
    side: Literal["buy", "sell"]
    qty: float = Field(..., gt=0)
    price: float = Field(..., ge=0)
    fees: float = Field(0.0, ge=0)
    date: str
    note: str = ""
    account: str = "Taxable"
    account_type: Literal["taxable", "ira", "roth_ira", "401k"] = "taxable"

    @field_validator("account")
    @classmethod
    def _clean_account(cls, v: str) -> str:
        s = (v or "").strip()
        return s[:40] if s else "Taxable"

    @field_validator("symbol")
    @classmethod
    def _validate_symbol(cls, v: str) -> str:
        s = safe_symbol(v)
        if not s:
            raise ValueError("invalid symbol")
        return s

    @field_validator("date")
    @classmethod
    def _validate_date(cls, v: str) -> str:
        from datetime import date as _date

        try:
            _date.fromisoformat(v[:10])
        except ValueError:
            raise ValueError("date must be an ISO date (YYYY-MM-DD)")
        return v


class TransactionItem(BaseModel):
    id: int
    symbol: str
    side: str
    qty: float
    price: float
    fees: float
    date: str
    note: str = ""
    account: str = "Taxable"
    account_type: str = "taxable"
    created_at: str


class CSVImportRequest(BaseModel):
    csv: str


class CSVImportResponse(BaseModel):
    imported: int


class PositionItem(BaseModel):
    symbol: str
    qty: float
    avg_cost: float
    cost_basis_total: float
    realized_pnl: float
    lots: List[Dict[str, Any]]
