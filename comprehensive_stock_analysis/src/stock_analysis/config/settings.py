"""Application settings and configuration management."""

from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings

# Project root for anchoring output paths, so reports/logs/data land in the
# project directory no matter which directory the app is launched from.
# settings.py lives at <root>/src/stock_analysis/config/settings.py; for
# non-src installs (e.g. a wheel) fall back to the current working directory.
_pkg_parent = Path(__file__).resolve().parents[2]
PROJECT_ROOT = _pkg_parent.parent if _pkg_parent.name == "src" else Path.cwd()


class Settings(BaseSettings):
    """Application settings loaded from environment variables.

    LLM settings here act as global overrides on top of llm_config.yaml defaults.
    Leave them as empty strings to rely solely on llm_config.yaml.
    """

    _SENSITIVE_REPR_FIELDS = frozenset(
        {
            "openai_api_key",
            "anthropic_api_key",
            "fred_api_key",
            "fmp_api_key",
            "polygon_api_key",
            "sec_api_key",
            "alpaca_api_key",
            "alpaca_api_secret",
            "finnhub_api_key",
            "alpha_vantage_api_key",
            "marketaux_api_key",
            "reddit_client_id",
            "reddit_client_secret",
            "alert_smtp_password",
            "alert_webhook_url",
        }
    )

    def __repr_args__(self):  # type: ignore[no-untyped-def]
        """Keep credentials out of tracebacks and assertion diagnostics."""
        for name, value in super().__repr_args__():
            if name in self._SENSITIVE_REPR_FIELDS and value:
                yield name, "**********"
            else:
                yield name, value

    # ── API Keys ──────────────────────────────────────────────────────────────
    openai_api_key: Optional[str] = Field(None, validation_alias="OPENAI_API_KEY")
    anthropic_api_key: Optional[str] = Field(None, validation_alias="ANTHROPIC_API_KEY")
    fred_api_key: str = Field("demo", validation_alias="FRED_API_KEY")
    # Required by SEC EDGAR terms of service — set to a real contact email.
    # A warning is logged at startup if the placeholder default is still in use.
    sec_edgar_email: str = Field(
        "contact@example.com", validation_alias="SEC_EDGAR_EMAIL"
    )
    # Optional premium providers (tools/providers/) — the app is fully
    # functional without these; when set, the provider router prefers them
    # for the capabilities they cover and falls back to yfinance otherwise.
    fmp_api_key: Optional[str] = Field(None, validation_alias="FMP_API_KEY")
    polygon_api_key: Optional[str] = Field(None, validation_alias="POLYGON_API_KEY")
    # sec-api.io — structured access to SEC filings (Form 4 insider
    # transactions, and 10-K/10-Q section extraction). Distinct from
    # sec_edgar_email above: EDGAR itself is keyless and only needs a contact
    # email, this is a commercial layer over the same filings that returns
    # parsed JSON instead of HTML that has to be scraped.
    sec_api_key: Optional[str] = Field(None, validation_alias="SEC_API_KEY")
    # Market data with an explicit previous-session close, which is what the
    # report's "last close" wording needs; both halves are required.
    alpaca_api_key: Optional[str] = Field(None, validation_alias="ALPACA_API_KEY")
    alpaca_api_secret: Optional[str] = Field(None, validation_alias="ALPACA_API_SECRET")
    # Alpaca's data endpoints assume the consolidated SIP feed, which a free
    # key may not read — bars come back 403 "subscription does not permit
    # querying recent SIP data" while the snapshot endpoint still succeeds, so
    # it presents as a broken bars call rather than a plan limit. IEX is what a
    # free key can read; set "sip" on a paid plan.
    alpaca_data_feed: str = Field("iex", validation_alias="ALPACA_DATA_FEED")
    # Finnhub — analyst recommendation trends, earnings surprises, insider
    # sentiment and structured company news. Free tier covers all of these.
    finnhub_api_key: Optional[str] = Field(None, validation_alias="FINNHUB_API_KEY")
    # Alpha Vantage — used only for its NEWS_SENTIMENT endpoint (per-article
    # sentiment scores). Its free tier is ~25 requests/day, so it is queried
    # once per analysis at most.
    alpha_vantage_api_key: Optional[str] = Field(
        None, validation_alias="ALPHA_VANTAGE_API_KEY"
    )
    # Marketaux — sentiment-scored news, used as the backup to Alpha Vantage.
    # Different daily budget (~100/day vs ~25), so one covers the other.
    marketaux_api_key: Optional[str] = Field(None, validation_alias="MARKETAUX_API_KEY")
    # Reddit — a free registered app (reddit.com/prefs/apps, "script" type).
    # Anonymous JSON search is now 403-ed, and the RSS fallback carries no
    # scores or comment counts, so without these the sentiment stage can report
    # post volume but no engagement signal.
    # A manual re-run inside this window is refused unless explicitly forced.
    # A full analysis costs real money (~130k tokens), and the underlying data
    # barely moves within a day, so an accidental Refresh minutes after a run
    # is almost always a mistake rather than an intent. Scheduled runs are
    # exempt — their cadence is already the user's decision. 0 disables.
    min_rerun_interval_hours: float = Field(
        24.0, validation_alias="MIN_RERUN_INTERVAL_HOURS"
    )
    reddit_client_id: Optional[str] = Field(None, validation_alias="REDDIT_CLIENT_ID")
    reddit_client_secret: Optional[str] = Field(
        None, validation_alias="REDDIT_CLIENT_SECRET"
    )

    # ── Application ───────────────────────────────────────────────────────────
    debug: bool = Field(False, validation_alias="DEBUG")
    log_level: str = Field("INFO", validation_alias="LOG_LEVEL")
    max_workers: int = Field(4, validation_alias="MAX_WORKERS")
    cache_ttl: int = Field(3600, validation_alias="CACHE_TTL")
    # Reuse the full structured data fetch for the same symbol within this
    # window (cross-process, disk-backed). Default 24h — a re-run of the same
    # ticker that day skips all data collection. Set to 0 to always re-fetch.
    data_cache_ttl: int = Field(86400, validation_alias="DATA_CACHE_TTL")
    # Hard per-run LLM-call cap — safety stop against runaway agent loops.
    # ~2x a worst-case legitimate deep run; a normal standard run uses <60.
    max_llm_calls_per_run: int = Field(300, validation_alias="MAX_LLM_CALLS_PER_RUN")
    max_llm_tokens_per_run: int = Field(0, validation_alias="MAX_LLM_TOKENS_PER_RUN")
    # Soft quota alert — log a WARNING when a run's total tokens exceed this.
    # 0 disables. Provider-agnostic (tokens, not a hard-coded price table).
    llm_token_alert: int = Field(0, validation_alias="LLM_TOKEN_ALERT")
    # Local web UI (single-user). Defaults to localhost-only, no auth.
    web_host: str = Field("127.0.0.1", validation_alias="WEB_HOST")
    web_port: int = Field(8000, validation_alias="WEB_PORT")

    # ── Alerts ────────────────────────────────────────────────────────────────
    alert_email: str = Field("", validation_alias="ALERT_EMAIL")
    alert_smtp_host: str = Field("smtp.gmail.com", validation_alias="ALERT_SMTP_HOST")
    alert_smtp_port: int = Field(587, validation_alias="ALERT_SMTP_PORT")
    alert_smtp_user: str = Field("", validation_alias="ALERT_SMTP_USER")
    alert_smtp_password: str = Field("", validation_alias="ALERT_SMTP_PASSWORD")
    alert_webhook_url: str = Field("", validation_alias="ALERT_WEBHOOK_URL")

    # ── LLM — global overrides (empty string = defer to llm_config.yaml) ─────
    # Set these to switch all agents at once without editing llm_config.yaml.
    llm_provider: str = Field("", validation_alias="LLM_PROVIDER")
    llm_model: str = Field("", validation_alias="LLM_MODEL")
    # None (not 0.1) is the true default: base_agent.py only applies this when
    # it is set, so an unset LLM_TEMPERATURE now defers to llm_config.yaml's
    # per-agent/global defaults instead of silently overriding them with 0.1 —
    # which is what sent an unsupported temperature to gpt-5.6-luna and
    # gpt-5.6-terra, models that only accept their own default.
    temperature: Optional[float] = Field(None, validation_alias="LLM_TEMPERATURE")
    max_tokens: int = Field(4000, validation_alias="LLM_MAX_TOKENS")

    # ── Crew output log ───────────────────────────────────────────────────────
    crew_log_file: str = Field(
        str(PROJECT_ROOT / "logs" / "crew_output.log"), validation_alias="CREW_LOG_FILE"
    )

    # ── Cache backend (optional — degrades to no-cache without Redis) ─────────
    redis_url: str = Field("redis://localhost:6379/0", validation_alias="REDIS_URL")

    # ── Data source toggles ───────────────────────────────────────────────────
    sec_edgar_enabled: bool = Field(True, validation_alias="SEC_EDGAR_ENABLED")
    fred_enabled: bool = Field(True, validation_alias="FRED_ENABLED")
    rss_feeds_enabled: bool = Field(True, validation_alias="RSS_FEEDS_ENABLED")
    web_scraping_enabled: bool = Field(True, validation_alias="WEB_SCRAPING_ENABLED")

    # ── Output locations (relative values anchor to the project root) ─────────
    # Masthead and disclosures on the client-facing report. Defaults are
    # deliberately unbranded: this is generated analysis, and putting a firm
    # name on it is a claim the tool cannot make on the operator's behalf.
    report_firm_name: str = Field(
        "Equity Research", validation_alias="REPORT_FIRM_NAME"
    )
    report_author: str = Field("", validation_alias="REPORT_AUTHOR")
    report_disclaimer: str = Field("", validation_alias="REPORT_DISCLAIMER")

    report_output_dir: str = Field(
        str(PROJECT_ROOT / "reports"), validation_alias="REPORT_OUTPUT_DIR"
    )
    data_output_dir: str = Field(
        str(PROJECT_ROOT / "data"), validation_alias="DATA_OUTPUT_DIR"
    )

    # ── Quant analytical store (Phase A) ──────────────────────────────────────
    quant_enabled: bool = Field(True, validation_alias="QUANT_ENABLED")
    quant_data_dir: str = Field(
        str(PROJECT_ROOT / "data" / "quant"), validation_alias="QUANT_DATA_DIR"
    )
    quant_universe_indices: str = Field(
        "SP500,NDX", validation_alias="QUANT_UNIVERSE_INDICES"
    )
    quant_universe_exchanges: str = Field(
        "Nasdaq,NYSE,NYSE American,Cboe",
        validation_alias="QUANT_UNIVERSE_EXCHANGES",
    )
    quant_snapshot_cron: str = Field(
        "30 17 * * 1-5", validation_alias="QUANT_SNAPSHOT_CRON"
    )
    sec_rate_limit_rps: float = Field(8.0, validation_alias="SEC_RATE_LIMIT_RPS")

    # ── Disclosures & convergence (Phase C) ───────────────────────────────────
    form4_poll_minutes: int = Field(10, validation_alias="FORM4_POLL_MINUTES")
    openfigi_api_key: str = Field("", validation_alias="OPENFIGI_API_KEY")
    quant_convergence_model: str = Field(
        "zscore_composite", validation_alias="QUANT_CONVERGENCE_MODEL"
    )

    # ── NL search, formula sandbox & TLH (Phase E) ────────────────────────────
    nl_search_max_calls_per_hour: int = Field(
        60, validation_alias="NL_SEARCH_MAX_CALLS_PER_HOUR"
    )
    nl_search_model: str = Field(
        "openrouter/google/gemini-2.0-flash-001",
        validation_alias="NL_SEARCH_MODEL",
    )
    tlh_min_loss_usd: float = Field(250.0, validation_alias="TLH_MIN_LOSS_USD")
    tlh_min_loss_pct: float = Field(5.0, validation_alias="TLH_MIN_LOSS_PCT")

    # ── Look-through & macro regime (Phase F) ────────────────────────────────
    lookthrough_concentration_warn_pct: float = Field(
        10.0, validation_alias="LOOKTHROUGH_CONCENTRATION_WARN_PCT"
    )
    macro_cache_ttl: int = Field(14400, validation_alias="MACRO_CACHE_TTL")

    # ── Ask the Dossier Q&A (Phase H) ─────────────────────────────────────────
    dossier_qa_model: str = Field("", validation_alias="DOSSIER_QA_MODEL")
    dossier_qa_max_calls_per_hour: int = Field(
        60, validation_alias="DOSSIER_QA_MAX_CALLS_PER_HOUR"
    )

    # ── Validators ────────────────────────────────────────────────────────────

    @field_validator(
        "report_output_dir", "data_output_dir", "crew_log_file", "quant_data_dir"
    )
    @classmethod
    def anchor_relative_paths_to_project_root(cls, v: str) -> str:
        """Anchor relative output paths to the project root.

        Output must land in the project directory regardless of the cwd the
        app happens to be launched from (e.g. REPORT_OUTPUT_DIR=./reports in
        .env means <project>/reports, not <cwd>/reports).
        """
        p = Path(v)
        return str(p if p.is_absolute() else (PROJECT_ROOT / p).resolve())

    @field_validator("sec_rate_limit_rps")
    @classmethod
    def validate_sec_rate_limit_rps(cls, v: float) -> float:
        """Keep SEC EDGAR request rate within the 10 req/s fair-access limit."""
        if v <= 0 or v > 10.0:
            raise ValueError("SEC_RATE_LIMIT_RPS must be in (0, 10.0]")
        return float(v)

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        valid = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        upper = v.upper()
        if upper not in valid:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(valid)}")
        return upper

    @field_validator("llm_provider")
    @classmethod
    def validate_llm_provider(cls, v: str) -> str:
        """Normalise the provider name — not a whitelist.

        BaseAgent._build_llm resolves any provider via LiteLLM's generic
        "<provider>/<model>" convention (config/llm_config.yaml's
        provider_prefixes just documents known ones; unlisted providers fall
        back to that same convention), so this must not reject providers the
        rest of the system already supports.
        """
        if not v:
            return v  # empty = defer to llm_config.yaml
        return v.strip().lower()

    model_config = {
        # Anchored to PROJECT_ROOT for the same reason the output paths are: a
        # bare ".env" resolves against the *cwd*, so launching from anywhere
        # other than the project directory silently loaded no settings at all —
        # no API keys, no LOG_LEVEL — and the app started up looking healthy.
        # A cwd-local .env is still honoured and still wins (later file wins in
        # pydantic-settings), so an explicit per-directory override keeps working.
        "env_file": (str(PROJECT_ROOT / ".env"), ".env"),
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
        "populate_by_name": True,
        # Ignore unknown keys so a stale/legacy .env never blocks startup
        "extra": "ignore",
    }

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,  # type: ignore[no-untyped-def]
        init_settings,  # type: ignore[no-untyped-def]
        env_settings,  # type: ignore[no-untyped-def]
        dotenv_settings,  # type: ignore[no-untyped-def]
        file_secret_settings,  # type: ignore[no-untyped-def]
    ):
        # An empty env var (``LLM_TEMPERATURE=`` in .env, or an exported-but-
        # empty shell variable) reaches pydantic-settings as the empty string,
        # which no numeric type accepts — Settings() then raises at import time
        # and every entry point dies before printing anything useful. Dropping
        # empty values at the source level makes an empty var behave exactly
        # like an unset one for every field: Optional fields stay None,
        # non-Optional fields keep their defaults.
        return (
            init_settings,
            _skip_empty(env_settings),
            _skip_empty(dotenv_settings),
            file_secret_settings,
        )


def _skip_empty(source):  # type: ignore[no-untyped-def]
    """Wrap a pydantic-settings source so empty-string values are dropped."""

    class _NonEmptySource:
        def __call__(self) -> dict:
            data = source()
            return {
                k: v
                for k, v in data.items()
                if not (isinstance(v, str) and not v.strip())
            }

    return _NonEmptySource()


# Global settings instance
settings = Settings()
