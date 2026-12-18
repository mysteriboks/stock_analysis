"""Flow-based crew implementation using CrewAI 1.x Flow API."""

import json
import logging
import os
import re
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, wait
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from crewai import Crew, Process, Task
from crewai.flow.flow import Flow, listen, or_, router, start
from pydantic import BaseModel, Field

from ..agents import (
    CompetitorAnalystAgent,
    DataCollectorAgent,
    EconomicAnalystAgent,
    FundamentalAnalystAgent,
    IndustryAnalystAgent,
    InvestmentAdvisorAgent,
    MarketAnalystAgent,
    ReportGeneratorAgent,
    RiskAnalystAgent,
    SentimentAnalystAgent,
    TechnicalAnalystAgent,
)
from ..config.loader import config_loader
from ..config.settings import settings
from ..models.stock_data import InvestmentRecommendation
from ..quant.scoring.prompt_context import build_quant_prompt_block
from ..symbols import normalize_symbol
from .event_listener import (  # noqa: F401 — registers event handlers on import
    event_listener,
)

_logger = logging.getLogger(__name__)


def _report_path(symbol: str, filename: str) -> str:
    """Build an output path inside the configured reports directory."""
    return str(Path(settings.report_output_dir) / normalize_symbol(symbol) / filename)


def _strip_md_fences(text: str) -> str:
    """Remove a wrapping markdown code fence the LLM may have added."""
    text = re.sub(r"^```(?:json)?\s*\n?", "", text.strip())
    text = re.sub(r"\n?```\s*$", "", text)
    return text.strip()


def _write_report_file(symbol: str, filename: str, content: str) -> None:
    """Write a stage output file into the configured reports directory.

    Files are written directly (not via Task.output_file) because CrewAI strips
    the leading slash from absolute non-template output_file paths, which would
    silently redirect output to a cwd-relative location.
    """
    tmp_path: Optional[Path] = None
    try:
        path = Path(_report_path(symbol, filename))
        path.parent.mkdir(parents=True, exist_ok=True)
        # Readers poll while the worker writes. Replace a complete temp file in
        # one operation so they never observe truncated JSON or markdown.
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp.write(content)
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, path)
    except Exception as exc:
        _logger.warning("Could not write %s: %s", filename, exc)
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


# ── Typed flow state ──────────────────────────────────────────────────────────


class StockAnalysisState(BaseModel):
    """Shared state carried through the analysis flow."""

    symbol: str = ""
    analysis_depth: str = "standard"  # "quick" | "standard" | "deep"
    asset_type: str = "stock"  # "stock" | "etf"
    # None = resolved by BaseAgent from llm_config.yaml + env vars
    llm_provider: Optional[str] = None
    model: Optional[str] = None
    data: Dict[str, Any] = Field(default_factory=dict)
    technical: Dict[str, Any] = Field(default_factory=dict)
    fundamental: Dict[str, Any] = Field(default_factory=dict)
    ownership: Dict[str, Any] = Field(default_factory=dict)
    risk: Dict[str, Any] = Field(default_factory=dict)
    sentiment: Dict[str, Any] = Field(default_factory=dict)
    market: Dict[str, Any] = Field(default_factory=dict)
    industry: Dict[str, Any] = Field(default_factory=dict)
    competitor: Dict[str, Any] = Field(default_factory=dict)
    economic: Dict[str, Any] = Field(default_factory=dict)
    recommendation: Dict[str, Any] = Field(default_factory=dict)
    report: str = ""
    errors: List[str] = Field(default_factory=list)
    # Failures that were caught and worked around rather than aborting the run.
    # The flow degrades by design (a partial report beats no report), but until
    # these were recorded a degraded run was indistinguishable from a clean one:
    # the recommendation crew 400'd on every run for over a week while the run
    # still reported "completed". `errors` fails the run; `degradations` does
    # not — it makes the compromise visible to the caller and the UI.
    degradations: List[str] = Field(default_factory=list)
    # Stages whose previous output was reused instead of re-run (resume mode).
    # Reported so a resumed run is never mistaken for a fully fresh one.
    resumed_stages: List[str] = Field(default_factory=list)
    # The single authoritative {as_of, price, price_source} for this run.
    #
    # Every stage quotes the price from here, so the document states one number
    # and one date. Without it each consumer read whichever field answered when
    # it happened to run: one MSFT report carried $494.97, $495, $495.40 and
    # $502.54 as "the current price" and 12%, 12.9% and 14% as "the upside",
    # because the prose came from a three-day-old resumed stage while the charts
    # came from a fetch twenty minutes later.
    snapshot: Dict[str, Any] = Field(default_factory=dict)
    # Bear/base/bull intrinsic value per share. Carried on state so the advisor
    # can be shown its own model: previously this was computed, written to
    # chart_data for the HTML table, and never placed in any prompt — so the
    # target price was anchored to sell-side consensus while the valuation
    # exhibit beside it said something entirely different.
    valuation_scenarios: List[Dict[str, Any]] = Field(default_factory=list)


def _step_callback(step_output: Any) -> None:
    _logger.info("[flow-step] %s", str(step_output)[:200])


_AGENT_CLASS_NAMES: Dict[type, str] = {
    DataCollectorAgent: "data_collector",
    TechnicalAnalystAgent: "technical_analyst",
    FundamentalAnalystAgent: "fundamental_analyst",
    RiskAnalystAgent: "risk_analyst",
    SentimentAnalystAgent: "sentiment_analyst",
    MarketAnalystAgent: "market_analyst",
    IndustryAnalystAgent: "industry_analyst",
    CompetitorAnalystAgent: "competitor_analyst",
    EconomicAnalystAgent: "economic_analyst",
    InvestmentAdvisorAgent: "investment_advisor",
    ReportGeneratorAgent: "report_generator",
}


def _category_for_agent_class(cls: type) -> Optional[str]:
    """Workload category for an agent class, via llm_config's mapping.

    Resolved live (not hardcoded) so editing `agent_categories` in
    llm_config.yaml re-buckets accounting with no code change. Unknown
    classes yield None and are counted in the run total only.
    """
    name = _AGENT_CLASS_NAMES.get(cls)
    if not name:
        return None
    try:
        return config_loader.load_llm_config().agent_categories.get(name)
    except Exception:
        return None


def _run_crew(
    agents_list: list,
    tasks_list: list,
    inputs: dict,
    log_suffix: str = "",
    category: Optional[str] = None,
) -> Any:
    """Helper: build and kick off a mini crew, returning the raw result.

    `log_suffix` (typically the stage key) routes concurrent stage crews to
    their own log file, avoiding interleaved writes to the shared crew log
    when several stages run at once. `category` attributes the crew's tokens
    and requests to a workload class for per-category cost reporting.
    """
    log_file = (
        f"{settings.crew_log_file}.{log_suffix}"
        if log_suffix
        else settings.crew_log_file
    )
    c = Crew(
        agents=agents_list,
        tasks=tasks_list,
        process=Process.sequential,
        verbose=False,
        memory=False,
        output_log_file=log_file,
    )
    result = c.kickoff(inputs=inputs)
    # Accumulate this crew's token usage into the per-run total (otherwise
    # discarded — the flow builds a fresh crew per stage).
    try:
        from ..token_meter import add as _add_tokens

        _add_tokens(getattr(c, "usage_metrics", None), category)
    except Exception:
        pass
    return result


# CrewAI appends the full Pydantic schema prompt to the task output when
# output_pydantic is set.  Strip it so it doesn't pollute stored results.
_SCHEMA_LEAK_RE = re.compile(
    r"\n*This is the expected criteria for your final answer:.*",
    re.DOTALL,
)


def _narrative_guardrail(output: Any) -> Tuple[bool, Any]:
    """Task guardrail: the answer must be the thesis-led narrative document.

    Catches two failure modes: a status summary about the work instead of the
    document, and a sectioned summary without the opening Investment Thesis.
    Accepts investment-framing synonyms (Investment Overview, Executive Summary,
    etc.) so minor LLM phrasing variation doesn't trigger a spurious retry.
    """
    text = _strip_md_fences(str(getattr(output, "raw", output)))
    headings = [
        line.strip() for line in text.splitlines() if line.strip().startswith("## ")
    ]
    first_lower = headings[0].lower() if headings else ""
    # Accept "## Investment Thesis", "## Investment Overview/Analysis/Summary",
    # and "## Executive Summary" as valid opening headings.
    valid_opening = (
        "thesis" in first_lower
        or "investment " in first_lower
        or "executive summary" in first_lower
    )
    if len(headings) >= 3 and valid_opening:
        return (True, text)
    return (
        False,
        "Your answer must be ONLY the research narrative document itself in "
        "markdown, beginning with '## Investment Thesis' and containing all "
        "required '## ' sections — not a summary of what you did.",
    )


def _extract_recommendation_dict(output: Any) -> Optional[Dict[str, Any]]:
    """Extract a recommendation mapping from a CrewAI TaskOutput or raw JSON."""
    pyd = getattr(output, "pydantic", None)
    if pyd is not None and hasattr(pyd, "model_dump"):
        data = pyd.model_dump()
        if isinstance(data, dict):
            return data
    jdict = getattr(output, "json_dict", None)
    if isinstance(jdict, dict):
        return jdict
    if isinstance(output, dict):
        return output
    raw = _strip_md_fences(str(getattr(output, "raw", output) or ""))
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return None


def _make_recommendation_guardrail(
    current_price: Optional[float],
) -> Callable[[Any], Tuple[bool, Any]]:
    """Build a Task guardrail verifying target price agrees with rating and tape."""

    def _guardrail(output: Any) -> Tuple[bool, Any]:
        passthru = "" if output is None else output
        if current_price is None or current_price <= 0:
            return (True, passthru)
        rec = _extract_recommendation_dict(output)
        if not rec:
            return (True, passthru)
        raw_target = rec.get("target_price")
        if raw_target is None:
            return (True, passthru)
        try:
            target_f = float(raw_target)
        except (TypeError, ValueError):
            return (True, passthru)
        if target_f <= 0:
            return (True, passthru)

        ratio = target_f / current_price
        implied = (ratio - 1.0) * 100.0
        if not (0.4 <= ratio <= 3.0):
            return (
                False,
                f"target_price {target_f:.2f} vs current_price {current_price:.2f} "
                f"implies {implied:+.0f}%, outside the plausible 0.4x-3.0x range. "
                "Re-check share count, units, or valuation math and emit a "
                "plausible target_price.",
            )

        rating = str(rec.get("recommendation") or "").upper().replace(" ", "_")
        contradiction = (
            ("BUY" in rating and implied < -10)
            or ("SELL" in rating and implied > 10)
            or (rating == "HOLD" and abs(implied) > 25)
        )
        if contradiction:
            return (
                False,
                f"Rating/target contradiction: {rating} with target_price "
                f"{target_f:.2f} vs current_price {current_price:.2f} implies "
                f"{implied:+.0f}%. Rules: HOLD must imply within ±25% of current "
                "price, BUY cannot imply below -10%, and SELL cannot imply above "
                "+10%. Either update your recommendation rating to match this "
                "upside/downside or apply an explicit valuation discount/haircut "
                "so target_price and reasoning agree with the rating.",
            )

        raw_stop = rec.get("stop_loss")
        if raw_stop is not None:
            try:
                stop_f = float(raw_stop)
            except (TypeError, ValueError):
                stop_f = None
            if stop_f is not None and stop_f > 0:
                if "SELL" in rating and stop_f <= current_price:
                    return (
                        False,
                        f"Inverted stop_loss for SELL: stop_loss {stop_f:.2f} is "
                        f"at or below current_price {current_price:.2f}. A stop-loss "
                        "on a SELL rating is an upside short-cover risk limit and "
                        "MUST be strictly above current_price (or null if omitted).",
                    )
                if ("BUY" in rating or rating == "HOLD") and stop_f >= current_price:
                    return (
                        False,
                        f"Inverted stop_loss for {rating}: stop_loss {stop_f:.2f} "
                        f"is at or above current_price {current_price:.2f}. For BUY "
                        "or HOLD, stop_loss MUST be strictly below current_price "
                        "(or null if omitted).",
                    )
        return (True, passthru)

    return _guardrail


def _result_str(result: Any) -> str:
    """Serialize a crew result to a clean string.

    Prefers JSON when the task had output_pydantic so that downstream
    consumers get structured data rather than Python Decimal/datetime reprs.
    Also strips the CrewAI schema-leak suffix that appears in raw output.
    """
    if hasattr(result, "pydantic") and result.pydantic is not None:
        return result.pydantic.model_dump_json()
    if hasattr(result, "json_dict") and result.json_dict:
        return json.dumps(result.json_dict)
    raw = str(result)
    return _SCHEMA_LEAK_RE.sub("", raw).strip()


# ── Main analysis flow ────────────────────────────────────────────────────────


class StockAnalysisFlow(Flow[StockAnalysisState]):
    """
    Event-driven flow for comprehensive stock analysis.

    Stages:
      collect_data  →  (router)  →  quick / standard / deep  →  synthesize  →  report
    """

    def __init__(
        self,
        llm_provider: Optional[str] = None,
        model: Optional[str] = None,
        asset_type: str = "auto",
        use_data_cache: bool = True,
        resume: bool = False,
        category_models: Optional[Dict[str, Dict[str, str]]] = None,
        **kwargs: Any,
    ):
        super().__init__(**kwargs)
        self._llm_provider = llm_provider  # None = read from config
        self._model = model
        self._category_models = category_models
        self._raw_asset_type = asset_type
        self._use_data_cache = use_data_cache  # False = force a fresh data pull
        # True = reuse specialist stage outputs already on disk (see
        # _skip_completed_stages); synthesis and the report always re-run.
        self._resume = resume

    # ── helpers ───────────────────────────────────────────────────────────────

    def _make_agent(self, cls: type) -> Any:
        inst = cls(self._llm_provider, self._model)
        inst.apply_category_overrides(self._category_models)
        return inst.get_agent()

    def _advisor_on_specialized_model(self, agent: Any) -> bool:
        """True when the advisor's resolved model differs from the global one.

        Used to decide whether a failed recommendation crew is worth retrying
        on the global model — pointless if it already ran on the global model.
        """
        try:
            advisor_cfg = (
                config_loader.load_llm_config().agents.get("investment_advisor") or {}
            )
            specialized_model = advisor_cfg.get("model")
            if not specialized_model:
                return False
            global_model = config_loader.load_llm_config().global_defaults.model
            return str(specialized_model).lower() != str(global_model).lower()
        except Exception:
            return False

    def _inputs(self) -> dict:
        base = {"symbol": self.state.symbol, "asset_type": self.state.asset_type}
        raw = self.state.data.get("raw", "")
        if raw:
            # Strip markdown code fences the data-collection agent may have added
            raw = re.sub(r"^```(?:json)?\s*\n?", "", raw.strip())
            raw = re.sub(r"\n?```\s*$", "", raw)
            # Truncate at a clean newline boundary so we never cut mid-value
            limit = 8000
            if len(raw) > limit:
                cut = raw.rfind("\n", 0, limit)
                raw = raw[: cut if cut > 0 else limit]
            base["collected_data"] = raw.strip()
        else:
            base["collected_data"] = "No pre-collected data available."

        # Pre-computed technical indicators — guaranteed to reach the technical analyst
        # even when the data-collector LLM didn't forward them.
        tech = self.state.data.get("technical_summary", {})
        if tech:
            base["technical_data"] = json.dumps(tech, indent=2)
        else:
            base["technical_data"] = "No pre-computed technical indicators available."

        # Structured data side-channels — fetched deterministically in collect_data
        # so real numbers reach the analysts verbatim, not via LLM paraphrase.
        structured = self.state.data.get("structured", {})

        def _blob(key: str, cap: int = 5000) -> str:
            v = structured.get(key)
            if not v:
                # Reads as data, not an instruction: it lands mid-sentence in
                # the stage prompts, including stages with no Gaps section.
                return "(none supplied)"
            s = json.dumps(v, separators=(",", ":"), default=str)
            return s[:cap]

        # The one price and date every stage must quote. Rendered as prose
        # rather than a JSON blob so the model has no field names to copy.
        snap = self.state.snapshot or {}
        comp = (self.state.data.get("chart") or {}).get("company") or {}
        issuer_prefix = ""
        if comp.get("name"):
            meta_parts = [
                p
                for p in (
                    comp.get("exchange"),
                    comp.get("sector"),
                    comp.get("industry"),
                    comp.get("headquarters"),
                    f"CEO: {comp['ceo']}" if comp.get("ceo") else "",
                    f"Employees: {comp['employees']}" if comp.get("employees") else "",
                )
                if p
            ]
            desc_raw = str(comp.get("description") or "").strip()
            desc_clip = (
                (desc_raw[:450].rstrip() + "…") if len(desc_raw) > 450 else desc_raw
            )
            issuer_prefix = (
                f"VERIFIED ISSUER: {comp['name']} ({self.state.symbol})"
                + (f" [{'; '.join(meta_parts)}]" if meta_parts else "")
                + (f" — {desc_clip}" if desc_clip else "")
                + f" Treat this profile as the authoritative verified identity of "
                f"{self.state.symbol}; never speculate that {self.state.symbol} is "
                "unverified or a different/historical entity.\n"
            )
        # CrewAI injects today's date into every task (inject_date), which the
        # model then attaches to whatever price it is holding. Mid-session that
        # is false twice over: the price belongs to the prior close, and the
        # figure it quotes has already moved. The rule has to be stated, not
        # implied — a note said "IBM closed at $237.45 on August 19" at 11:27
        # ET with the market open and the price $236.53 an hour later.
        price_line = (
            f"{(snap.get('price_basis') or 'Close').capitalize()}: "
            f"${snap['price']} on {snap.get('price_date') or 'the last session'}. "
            "This is the ONLY share price you may quote, and "
            f"{snap.get('price_date') or 'that date'} is the ONLY date you may "
            "attach to it. Never write that the company closed at this price "
            "on today's date, never call it a current or live price, and never "
            "pair it with the date given to you as today. Describe it as the "
            "last close and give that date."
            if snap.get("price") is not None
            else "No verified price snapshot — do not quote a share price."
        )
        base["snapshot_data"] = issuer_prefix + price_line
        base["analyst_data"] = _blob("analyst")
        base["financials_data"] = _blob("financials")
        base["ownership_data"] = _blob("ownership")
        base["sentiment_data"] = _blob("sentiment", 6000)
        # Only ever populated on deep runs with an FMP key configured
        # (_enrich_with_premium_providers) — "Not available" otherwise, same
        # as every other side-channel above.
        base["statements_10y_data"] = _blob("statements_10y")
        base["transcript_data"] = _blob("transcript", 6000)
        # Revenue by product line and geography — FMP-only, so "Not available"
        # whenever no key is configured (see _enrich_with_premium_providers).
        base["segments_data"] = _blob("segments", 4000)
        # Business / Risk Factors / MD&A straight from the latest 10-K
        # (sec-api.io). Larger cap than the other side-channels because this is
        # filing prose rather than a compact numeric summary.
        base["filing_sections_data"] = _blob("filing_sections", 12000)
        # Actual vs estimated EPS by quarter (Finnhub) — the execution track
        # record, previously only whatever the collector LLM transcribed.
        base["earnings_surprises_data"] = _blob("earnings_surprises", 2500)
        # Named peers with market cap (FMP) or tickers (Finnhub) — the
        # competitor stage previously had to compare qualitatively.
        base["peers_data"] = _blob("peer_set", 2500)
        # The comparable-multiples table (P/E trailing and forward, operating
        # margin, revenue growth, market cap per peer). summarize_peers has
        # always computed this and written it into chart_data, but it had no
        # blob here — so the stage asked to judge relative valuation could see
        # only the bare peer tickers above, and reported that no valuation
        # multiples were available.
        base["peer_metrics_data"] = _blob("peers", 3000)
        # The subject's own multiples as a sentence. Stated explicitly because
        # a model asked to discuss valuation will otherwise supply EV/EBITDA
        # and PEG from memory — one report quoted "16.8 times enterprise value
        # to EBITDA", which happened to be right and was still unsourced.
        rows = (structured.get("peers") or {}).get("rows") or []
        me = next((r for r in rows if r.get("is_subject")), {})
        pairs = [
            ("trailing P/E", me.get("pe_ttm"), "x"),
            ("forward P/E", me.get("fwd_pe"), "x"),
            ("EV/EBITDA", me.get("ev_to_ebitda"), "x"),
            ("PEG", me.get("peg"), ""),
            ("free-cash-flow yield", me.get("fcf_yield_pct"), "%"),
            ("operating margin", me.get("operating_margin_pct"), "%"),
        ]
        stated = [f"{lb} {v}{sfx}" for lb, v, sfx in pairs if v is not None]
        # The load-bearing figures of a positioning section, stated as data.
        # The narrative stage otherwise sees only {analyses_summary} — nine
        # stage reports truncated to 1500 chars each — and re-types every
        # number out of that prose. It duly published IBM's short interest as
        # 2.1% of float when every workpaper and the collected data said 2.62%.
        sent = structured.get("sentiment") or {}
        si = (sent.get("short_interest") or {}).get("short_pct_of_float")
        opt = (sent.get("options_positioning") or {}).get("put_call_oi_ratio")
        an = structured.get("analyst") or {}
        trend = (an.get("recommendation_trend") or [{}])[0]
        pts = an.get("price_targets") or {}
        facts = []
        if si is not None:
            facts.append(f"short interest {si}% of float")
        counts = [
            (trend.get(k), lb)
            for k, lb in (
                ("strong_buy", "strong buy"),
                ("buy", "buy"),
                ("hold", "hold"),
                ("sell", "sell"),
                ("strong_sell", "strong sell"),
            )
            if trend.get(k)
        ]
        if counts:
            total = sum(c for c, _ in counts)
            facts.append(
                "analyst mix "
                + ", ".join(f"{c} {lb}" for c, lb in counts)
                + f" across {total} analysts"
            )
        if pts.get("mean"):
            # Rounded to the cent. Interpolated raw this printed "consensus
            # target 326.8373" straight into the client document.
            facts.append(
                f"consensus target ${pts['mean']:,.2f}"
                + (f", median ${pts['median']:,.2f}" if pts.get("median") else "")
                + (
                    f", range ${pts['low']:,.2f}-${pts['high']:,.2f}"
                    if pts.get("low") and pts.get("high")
                    else ""
                )
            )
        if opt is not None:
            facts.append(f"put/call open-interest ratio {opt}")
        base["positioning_data"] = (
            "Verified figures — quote these exactly, do not restate them from "
            "the stage summaries: " + "; ".join(facts) + "."
            if facts
            else "No verified positioning figures — do not quote any."
        )

        # The forecast and the value it implies, so the target has something to
        # be derived from. Without it the advisor had only consensus to anchor
        # on, and duly reproduced it.
        chart_now = (self.state.data.get("chart") or {}) or {}
        fcast = chart_now.get("forecast") or {}
        fval = chart_now.get("forecast_valuation") or {}
        if fcast.get("years"):
            lines = [
                f"{r['year']}: revenue ${r['revenue_m'] / 1000:,.1f}bn "
                f"(+{r['revenue_growth_pct']}%), operating margin "
                f"{r['operating_margin_pct']}%, operating income "
                f"${r['operating_income_m'] / 1000:,.1f}bn, capex "
                f"{r['capex_pct_of_revenue']}% of revenue, free cash flow "
                f"${r['free_cash_flow_m'] / 1000:,.1f}bn"
                for r in fcast["years"]
            ]
            base["forecast_data"] = (
                "Three-year forecast for this run — "
                + "; ".join(lines)
                + ". "
                + (
                    f"Value implied by it: ${fval['value_per_share']:,.2f} a "
                    f"share ({fval.get('method', '')}). THIS VALUE EXISTS AND "
                    "IS AVAILABLE — do not write that no valuation could be "
                    "produced, that a forecast is unavailable, or that "
                    "assigning a target would be false precision; all of those "
                    "statements would be false while this figure is present. "
                    "Your target must follow from this forecast: either adopt "
                    "this value, or state which assumption you change and what "
                    "it changes it to. This is separate from any discounted-"
                    "cash-flow scenario range mentioned elsewhere, which may be "
                    "unavailable for a different reason — that absence does not "
                    "make this value unavailable too."
                    if fval.get("value_per_share")
                    else "No value could be derived from it — this one, "
                    "specifically, genuinely does not exist for this run."
                )
            )
        else:
            base["forecast_data"] = (
                "No forecast was produced — do not publish a price target."
            )

        # What the advisor actually decided, so the narrative cannot contradict
        # it. The report stage previously saw only the stage summaries: when the
        # advisor declined to set a target, the narrative wrote "$325.0 target
        # price" anyway, lifted from the consensus median printed a page above.
        rec_state = self.state.recommendation or {}
        decided: Dict[str, Any] = {}
        if rec_state.get("result"):
            try:
                decided = json.loads(_strip_md_fences(str(rec_state["result"])))
            except Exception:
                decided = {}
        if decided:
            tgt = decided.get("target_price")
            base["decision_data"] = (
                f"The rating is {decided.get('recommendation', 'unrated')}. "
                + (
                    f"The published target is ${tgt}. Use that figure and no "
                    "other; never restate the consensus target as ours."
                    if tgt is not None
                    else "NO price target is published for this company. Do not "
                    "state a target price anywhere, do not infer one, and do "
                    "not repeat the consensus figure as though it were ours. "
                    "Say the rating rests on margin of safety at the current "
                    "level instead."
                )
            )
        else:
            base["decision_data"] = (
                "No recommendation is available; do not state a rating or a "
                "target price."
            )

        # Fiscal-year statement facts, computed here rather than left to the
        # model to recall. The Financial Performance section is meant to
        # discuss FY-basis figures, but "operating margin 13.7%" — the TTM
        # multiple stated in valuation_multiples_data below, for a different
        # section — was pulled into that narrative instead of the FY2025
        # figure the same document's own numbers compute to: $80.0bn operating
        # income on $716.9bn revenue is 11.2%, not 13.7%. Both figures are
        # correct on their own basis; the fault was using one where the other
        # belonged with no label distinguishing them.
        fin_income = (structured.get("financials") or {}).get("annual_income") or {}
        fy_facts = []
        for period in sorted(fin_income)[-3:]:
            row = fin_income[period]
            rev, op = row.get("revenue_m"), row.get("operating_income_m")
            if isinstance(rev, (int, float)) and isinstance(op, (int, float)) and rev:
                fy_facts.append(
                    f"FY{str(period)[:4]}: revenue ${rev / 1000:,.1f}bn, operating "
                    f"income ${op / 1000:,.1f}bn, operating margin "
                    f"{op / rev * 100:.1f}%"
                )
        base["fy_financial_facts_data"] = (
            "Verified fiscal-year figures — use these exact operating margins "
            "when discussing a fiscal year's results: " + "; ".join(fy_facts) + ". "
            "These are on a DIFFERENT basis from any trailing-twelve-month "
            "multiple stated elsewhere in this prompt (labelled TTM) — the two "
            "will not match, and that is expected. Never state a fiscal year's "
            "operating margin as a TTM figure or vice versa."
            if fy_facts
            else "No verified fiscal-year figures available."
        )

        base["valuation_multiples_data"] = (
            f"{self.state.symbol} trades at " + ", ".join(stated) + "."
            if stated
            else "No valuation multiples available — do not quote any."
        )
        # The run's own valuation model, rendered as prose so the advisor reads
        # it as a conclusion rather than a payload to restate.
        scen = self.state.valuation_scenarios or []
        base["valuation_model_data"] = (
            "Discounted-cash-flow model for this run — "
            + "; ".join(
                f"{s['scenario']} ${s['intrinsic_per_share']} "
                f"(growth {s['growth_pct']}%, WACC {s['discount_pct']}%)"
                for s in scen
            )
            + f". Method: {scen[0].get('method', 'unlevered FCF')}."
            if scen
            else "No discounted-cash-flow model was produced for this run."
        )
        # Dividend/buyback yields for the capital-allocation verdict.
        base["shareholder_returns_data"] = _blob("shareholder_returns", 2000)

        # Deterministic quantitative rankings, forensic scores, and universe medians.
        if settings.quant_enabled:
            try:
                base["quant_data"] = build_quant_prompt_block(self.state.symbol)
            except Exception as exc:
                _logger.debug(
                    "Quant prompt context unavailable for %s: %s",
                    self.state.symbol,
                    exc,
                )
                base["quant_data"] = "Quant snapshot not available."
        else:
            base["quant_data"] = "Quant snapshot not available."

        return base

    @property
    def _prompts(self) -> Dict[str, Any]:
        """Stage prompt configuration (config/flow_tasks.yaml)."""
        return config_loader.load_flow_tasks_config()

    def _with_data(self, description: str) -> str:
        """Place static rigor rules first (prompt-cache prefix) before task data."""
        shared = self._prompts["shared"]
        return (
            shared["rigor_footer"].strip()
            + "\n\n"
            + description.strip()
            + "\n\n"
            + shared["with_data_suffix"].strip()
        )

    def _with_prose_rules(self, description: str) -> str:
        """Place static client-prose rules first before synthesis inputs."""
        return (
            self._prompts["shared"]["client_prose_rules"].strip()
            + "\n\n"
            + description.strip()
        )

    def _expected_for(self, key: str) -> str:
        """Expected-output text, honouring stock/ETF variants like _desc_for."""
        spec = self._prompts[key]["expected_output"]
        if isinstance(spec, dict):
            return str(spec["etf" if self._is_etf else "stock"])
        return str(spec)

    def _resolve_asset_type(self, symbol: str) -> str:
        if self._raw_asset_type != "auto":
            return self._raw_asset_type
        from ..tools.free_data_collection import _detect_asset_type

        return _detect_asset_type(symbol)

    @property
    def _is_etf(self) -> bool:
        return self.state.asset_type == "etf"

    def _stage_filename(self, key: str) -> str:
        """Output filename for a stage, using the ETF-specific slugs the
        report generator looks for when the asset is an ETF."""
        etf_map = {
            "fundamental": "etf_fundamental_analysis",
            "industry": "etf_holdings_analysis",
            "competitor": "etf_peer_analysis",
        }
        slug = (
            etf_map.get(key, f"{key}_analysis") if self._is_etf else f"{key}_analysis"
        )
        return f"{self.state.symbol}_{slug}.md"

    def _format_historical_context(self) -> str:
        """Format past recommendations for this symbol as LLM context.

        Queries web.db.rec_history for the last ~5 prior analyses. Returns a
        formatted block (dates, recommendations, confidence, target prices) or
        a fallback string if no history exists. Always succeeds—any DB errors
        degrade gracefully, so a DB-less CLI run is unaffected.

        Note: only the web-UI job path (web/jobs.py) writes to rec_history
        today; pure CLI usage will see empty history until a web run occurs.
        """
        try:
            from ..web import db

            history = db.list_rec_history(self.state.symbol)
            if not history:
                return ""
            # Take last 5 entries, format compactly
            recent = history[-5:]
            lines = [f"Prior analyses for {self.state.symbol} (newest first):"]
            for entry in reversed(recent):
                date = entry.get("recorded_at", "?")[:10]
                rec = entry.get("recommendation", "?")
                conf = entry.get("confidence", "?")
                target = entry.get("target_price", "?")
                price_at_rec = entry.get("price_at_rec", "?")
                lines.append(
                    f"  {date}: {rec} (confidence: {conf}), target: {target}, "
                    f"price: {price_at_rec}"
                )
            lines.append("")
            lines.append(self._prompts["shared"]["history_instruction"].strip())
            return "\n".join(lines)
        except Exception as exc:
            # A lookup failure is not the same as a genuinely new ticker, and
            # neither is the reader's business: emit nothing either way, but
            # record the failure so it is not mistaken for "no history".
            _logger.debug("Could not fetch recommendation history: %s", exc)
            self.state.degradations.append(
                f"recommendation history: {exc} (the memo was written without "
                "reference to prior calls)"
            )
            return ""

    # ── stage 1: data collection ──────────────────────────────────────────────

    @start()
    def collect_data(self) -> None:
        """Collect raw stock data from all free sources."""
        from ..tools.cache import get_cached, set_cached

        sym = self.state.symbol
        caching_enabled = settings.data_cache_ttl > 0

        # Deterministic structured fetch runs FIRST so DataCollectorAgent and
        # all downstream specialists immediately receive VERIFIED ISSUER,
        # snapshot_data, and pre-warmed @cached_tool caches (zero duplicate
        # Yahoo Finance pulls across concurrent specialist threads).
        try:
            self._fetch_structured()
        except Exception as _exc:
            _logger.warning("Structured data fetch failed: %s", _exc)

        raw: Optional[str] = None
        if caching_enabled and (self._use_data_cache or self._resume):
            cached_raw = get_cached("data_collector_raw", sym)
            if isinstance(cached_raw, str) and cached_raw.strip():
                raw = cached_raw
                _logger.info(
                    "[collect_data] reusing cached data_collector brief for %s "
                    "(within %ds TTL) — skipping LLM calls",
                    sym,
                    settings.data_cache_ttl,
                )

        if raw is None and (self._resume or (caching_enabled and self._use_data_cache)):
            data_path = (
                Path(settings.report_output_dir)
                / sym.upper()
                / f"{sym.upper()}_data.json"
            )
            try:
                if data_path.exists():
                    age_s = time.time() - data_path.stat().st_mtime
                    ttl_cap = settings.data_cache_ttl if caching_enabled else 86400
                    disk_text = data_path.read_text(encoding="utf-8").strip()
                    if len(disk_text) >= self._MIN_RESUMABLE_CHARS and age_s <= ttl_cap:
                        raw = disk_text
                        _logger.info(
                            "[collect_data] reusing existing %s_data.json from disk "
                            "— skipping LLM calls",
                            sym,
                        )
                        if caching_enabled:
                            set_cached(
                                "data_collector_raw", sym, raw, settings.data_cache_ttl
                            )
            except OSError:
                pass

        if raw is None:
            agent = self._make_agent(DataCollectorAgent)
            t = Task(
                name="Data Collection",
                description=self._desc_for("collect_data"),
                expected_output=self._expected_for("collect_data"),
                agent=agent,
            )
            result = _run_crew([agent], [t], self._inputs(), category="extraction")
            raw = _result_str(result)
            if caching_enabled and isinstance(raw, str) and raw.strip():
                set_cached("data_collector_raw", sym, raw, settings.data_cache_ttl)

        state_data = dict(self.state.data or {})
        state_data["raw"] = raw
        self.state.data = state_data
        _write_report_file(sym, f"{sym}_data.json", _strip_md_fences(raw))

    def _fetch_structured(self, *, publish: bool = True) -> None:
        """Reuse a recent structured fetch for this symbol, else fetch fresh.

        The full data bundle (structured blocks, technical summary, chart data)
        is cached cross-process keyed by symbol for `data_cache_ttl` (24h by
        default), so a repeat analysis of the same ticker that day skips all
        network collection. Set DATA_CACHE_TTL=0 to always re-fetch.
        """
        from ..tools.cache import get_cached, set_cached

        sym = self.state.symbol
        caching_enabled = settings.data_cache_ttl > 0
        bundle: Optional[Dict[str, Any]] = None
        if caching_enabled and (self._use_data_cache or self._resume):
            bundle = get_cached("structured", sym)
        if bundle is not None:
            _logger.info(
                "[collect_data] reusing cached structured data for %s "
                "(within %ds TTL) — no network fetch",
                sym,
                settings.data_cache_ttl,
            )
        else:
            bundle = self._fetch_structured_uncached()
            # Always refresh the store after a fresh pull (even with --no-cache),
            # so the next normal run can reuse it.
            if bundle and caching_enabled:
                set_cached("structured", sym, bundle, settings.data_cache_ttl)
        if bundle and publish:
            self._apply_structured_bundle(bundle)

    def _apply_structured_bundle(self, bundle: Dict[str, Any]) -> None:
        """Restore state from a (fresh or cached) bundle and write chart data."""
        sym = self.state.symbol
        structured = bundle.get("structured") or {}
        # Flow.state returns a fresh model copy on access. Mutating a nested
        # dict through one copy is therefore unreliable. Build the complete
        # data value locally and assign it once so every later stage sees the
        # exact structured bundle used to write the chart artifact.
        state_data = dict(self.state.data or {})
        state_data["structured"] = structured
        if bundle.get("technical_summary") is not None:
            state_data["technical_summary"] = bundle["technical_summary"]
        _logger.info(
            "[collect_data] structured blocks for %s: %s", sym, list(structured.keys())
        )

        # Held in a local and used from there. CrewAI's Flow.state returns a
        # fresh copy on each access (`self.state is self.state` is False), so a
        # value written to state is not reliably readable back within the same
        # method — reading it here silently yielded {} and shipped a chart_data
        # with an empty snapshot. Assign to state for later stages, but never
        # round-trip through it.
        snapshot = dict(bundle.get("snapshot") or {})
        self.state.snapshot = snapshot

        chart = bundle.get("chart")
        if chart:
            chart = dict(chart)
            chart["snapshot"] = snapshot
            scenarios = list(chart.get("valuation_scenarios") or [])
            self.state.valuation_scenarios = scenarios
            # Recomputed at apply time so the trend stays fresh and is appended
            # at most once per day even when the rest of the bundle was cached.
            chart["sentiment_history"] = self._update_sentiment_history(
                chart.get("sentiment_snapshot") or {}
            )
            # The original fetch time (survives cache hits) — drives the
            # dashboard's data-freshness indicator.
            chart["data_fetched_at"] = bundle.get("data_fetched_at")
            # _inputs() reads forecast and forecast_valuation from this block.
            # Previously the chart was written to disk but never stored in
            # state, so the advisor was told that no forecast existed.
            state_data["chart"] = chart
            _write_report_file(
                sym, f"{sym}_chart_data.json", json.dumps(chart, indent=2)
            )
        self.state.data = state_data
        # Pre-warm @cached_tool entries so concurrent specialists hit cache
        # instead of firing duplicate Yahoo Finance / social requests.
        try:
            from ..tools.cache import seed_tool_cache

            sym_u = sym.upper()
            as_of = str(bundle.get("data_fetched_at") or "")
            for tool_name, block, ttl in (
                ("Analyst Consensus and Estimates", structured.get("analyst"), 43200),
                (
                    "Insider and Institutional Ownership",
                    structured.get("ownership"),
                    43200,
                ),
                ("Financial Statements Summary", structured.get("financials"), 86400),
            ):
                if isinstance(block, dict) and block and "error" not in block:
                    seed_tool_cache(
                        tool_name,
                        {"symbol": sym_u},
                        {
                            "symbol": sym_u,
                            **block,
                            "source": "yahoo_finance",
                            "as_of": as_of,
                        },
                        ttl,
                    )
            sent_block = structured.get("sentiment") or {}
            if isinstance(sent_block, dict) and sent_block:
                opt_block = sent_block.get("options")
                if (
                    isinstance(opt_block, dict)
                    and opt_block
                    and "error" not in opt_block
                ):
                    seed_tool_cache(
                        "Options Market Sentiment",
                        {"symbol": sym_u},
                        {
                            "symbol": sym_u,
                            **opt_block,
                            "source": "yahoo_finance",
                            "as_of": as_of,
                        },
                        3600,
                    )
                if "error" not in sent_block:
                    seed_tool_cache(
                        "Social Media Sentiment",
                        {"symbol": sym_u},
                        sent_block,
                        1800,
                    )
        except Exception as _exc:  # pragma: no cover - defensive
            _logger.debug("tool cache pre-warm skipped for %s: %s", sym, _exc)

    def _fetch_structured_uncached(self) -> Dict[str, Any]:
        """Fetch all structured data with one shared Ticker + parallel summarizers.

        One cached YahooFinanceTool call covers snapshot/technical/news; the
        remaining summaries share a single yf.Ticker to minimize API calls.
        Returns a bundle {structured, technical_summary, chart} for caching.
        """
        import yfinance as yf

        from ..tools import yf_summaries as ys
        from ..tools.free_data_collection import YahooFinanceTool
        from ..tools.social_sentiment import SocialSentimentTool

        sym = self.state.symbol
        structured: Dict[str, Any] = {}
        technical_summary: Optional[Dict[str, Any]] = None

        yf_result: Dict[str, Any] = {}
        try:
            yf_result = YahooFinanceTool()._run(sym)  # Redis-cached
        except Exception as exc:
            _logger.warning("YahooFinanceTool failed in structured fetch: %s", exc)
        if yf_result and "error" not in yf_result:
            technical_summary = yf_result.get("technical_summary", {})
            structured["snapshot"] = {
                "market_data": yf_result.get("market_data", {}),
                "fundamentals": yf_result.get("fundamental_data", {}),
                "quarterly_income": yf_result.get("quarterly_income", {}),
                "earnings_history": yf_result.get("earnings_history", []),
            }
            if yf_result.get("etf_profile"):
                structured["etf_profile"] = yf_result["etf_profile"]

        ticker = yf.Ticker(sym)
        jobs: Dict[str, Any] = {
            "analyst": lambda: ys.summarize_analyst_data(ticker),
            "financials": lambda: {
                **ys.summarize_financial_statements(ticker),
                **ys.summarize_dividends_splits(ticker),
            },
            "ownership": lambda: ys.summarize_ownership(ticker),
            "options": lambda: ys.summarize_options_sentiment(ticker),
            "social": lambda: SocialSentimentTool()._run(symbol=sym),
        }
        jobs["catalysts"] = lambda: ys.summarize_catalysts(ticker)
        jobs["search_interest"] = lambda: ys.summarize_search_interest(sym)
        if self._is_etf:
            jobs["etf_portfolio"] = lambda: ys.summarize_etf_portfolio(ticker)
        else:
            jobs["peers"] = lambda: ys.summarize_peers(sym)

        fetched: Dict[str, Any] = {}
        ex = ThreadPoolExecutor(max_workers=min(len(jobs), settings.max_workers))
        futures = {ex.submit(fn): name for name, fn in jobs.items()}
        done, pending = wait(futures, timeout=45)
        for fut in done:
            name = futures[fut]
            try:
                fetched[name] = fut.result()
            except Exception as exc:
                _logger.warning("Structured fetch '%s' failed: %s", name, exc)
        for fut in pending:
            name = futures[fut]
            fut.cancel()
            _logger.warning("Structured fetch '%s' exceeded the 45s stage budget", name)
        # Do not let one slow optional source hold the analysis queue. Running
        # provider calls have their own HTTP timeouts and finish in the
        # background; queued calls are cancelled here.
        ex.shutdown(wait=False, cancel_futures=True)

        for key in ("analyst", "financials", "ownership", "etf_portfolio"):
            if fetched.get(key):
                structured[key] = fetched[key]

        if self._is_etf:
            try:
                from ..tools.etf_holdings import (
                    fetch_sec_etf_holdings,
                    merge_sec_into_etf_profile,
                )

                etf_prof = dict(structured.get("etf_profile") or {})
                fund_name = (
                    (structured.get("snapshot") or {})
                    .get("market_data", {})
                    .get("company_name")
                )
                sec_etf = fetch_sec_etf_holdings(
                    sym,
                    fund_name=fund_name,
                    fund_family=etf_prof.get("fund_family"),
                )
                if sec_etf.get("holdings"):
                    structured["etf_profile"] = merge_sec_into_etf_profile(
                        etf_prof, sec_etf
                    )
            except Exception as exc:
                _logger.debug(
                    "SEC ETF holdings enrichment skipped for %s: %s", sym, exc
                )

        headlines = [
            n.get("title", "") for n in (yf_result.get("recent_news") or [])[:10]
        ]
        structured["sentiment"] = {
            "social": fetched.get("social") or {"note": "social sources unavailable"},
            "options_positioning": fetched.get("options") or {"available": False},
            "short_interest": (yf_result or {}).get("short_interest") or {},
            "search_interest": fetched.get("search_interest") or {},
            "recent_news_headlines": headlines,
        }
        if fetched.get("catalysts"):
            structured["catalysts"] = fetched["catalysts"]
        if fetched.get("peers"):
            structured["peers"] = fetched["peers"]

        self._enrich_with_premium_providers(sym, structured)

        # The multiples table is discovered by a keyless web search, which can
        # come back empty for a perfectly ordinary ticker — IBM shipped a peer
        # comparison whose every cell read "Not available" while the provider
        # chain had already returned MU/CSCO/SAP/CRM/ACN/INFY. Enrichment runs
        # after the parallel fetch, so this is the first point where both are
        # known: if discovery found nothing but the providers did, price the
        # provider's peers instead of publishing an empty table.
        # A conglomerate's segments name business lines a single industry
        # label cannot: Amazon's own label is "Internet Retail", which never
        # surfaces Microsoft or Google Cloud though every note's own risk
        # section names them as AWS's competitors. Matched here so those
        # tickers are priced and reach select_comparables alongside the
        # provider pool, whichever path populated it.
        seg_periods = ((structured.get("segments") or {}).get("by_product")) or []
        seg_names = list(
            (seg_periods[0].get("segments") or {}).keys() if seg_periods else []
        )
        # The subject's own industry label counts as a "segment name" too —
        # many issuers (foreign private issuers especially) report no product
        # segments at all, so it's the only signal available to catch a broad
        # yfinance label (e.g. "Information Technology Services") that hides
        # very different business models at the same market cap.
        company_industry = ((yf_result or {}).get("company_info") or {}).get("industry")
        segment_groups = ys.named_segment_peer_tickers(
            seg_names + ([company_industry] if company_industry else [])
        )
        segment_tickers = sorted(
            {t for tickers in segment_groups.values() for t in tickers}
        )

        if not (structured.get("peers") or {}).get("rows"):
            tickers = [
                p.get("symbol")
                for p in ((structured.get("peer_set") or {}).get("peers") or [])
                if p.get("symbol")
                # The pool is the union of two providers and carries junk from
                # both; screening needs enough candidates to choose between.
            ][:14]
            tickers = list(dict.fromkeys(tickers + segment_tickers))
            if tickers:
                try:
                    priced = ys.summarize_peers(sym, peer_symbols=tickers)
                except Exception as exc:
                    _logger.debug("provider-peer metrics failed for %s: %s", sym, exc)
                    priced = {}
                # One slot per recognised business line, plus room for the
                # general-pool comparison so named competitors do not crowd it
                # out entirely — a subject competing in three industries at
                # once needs more than four total rows to show all three.
                rows = ys.select_comparables(
                    priced.get("rows") or [],
                    limit=4 + max(0, len(segment_groups) - 1),
                    segment_groups=segment_groups,
                )
                if len(rows) >= 2:
                    structured["peers"] = {"rows": rows, "basis": "provider peer list"}
                    _logger.info(
                        "[collect_data] comparables for %s: %s (from %s)",
                        sym,
                        ", ".join(r["symbol"] for r in rows if not r.get("is_subject")),
                        ", ".join(tickers),
                    )

        bundle: Dict[str, Any] = {
            "structured": structured,
            "technical_summary": technical_summary,
        }

        # The one share count for this fetch, assigned inside the chart block
        # below and finalised against the settled close in the snapshot block
        # after it. Hoisted so the snapshot can reference it even when the
        # chart block exits early.
        subject_shares_m: Optional[float] = None

        # The settled close, resolved ONCE up front so every division below —
        # key_stats price, the share-count fallback, market cap, analyst
        # upside — uses the same price. Previously the live quote fed the
        # fallbacks while the snapshot carried the settled close: a PEGA
        # artifact valued 164.4M shares (raw cap ÷ live $35.17) beside a
        # $36.07 settled close implying 160.3M.
        try:
            from ..tools.providers import ROUTER as _ROUTER

            _early_settled = _ROUTER.get_last_close(sym) or ys.last_settled_close(
                ticker
            )
        except Exception as exc:
            _logger.debug("settled close unavailable, using live quote: %s", exc)
            _early_settled = {}
        _early_px = (_early_settled or {}).get("price")
        if not isinstance(_early_px, (int, float)):
            _early_px = None

        # Chart data for the HTML report (1y weekly closes + quarterly revenue)
        try:
            hist = ticker.history(period="1y", interval="1wk")
            chart: Dict[str, Any] = {"asset_type": self.state.asset_type}
            ci = (yf_result or {}).get("company_info") or {}
            chart["company"] = {
                "name": ci.get("name"),
                "website": ci.get("website"),
                "sector": ci.get("sector"),
                "industry": ci.get("industry"),
                "exchange": ci.get("exchange"),
                # CompanyInfo already collects these; they were being dropped
                # here, which left the Overview with no way to say what the
                # company actually does.
                "description": ci.get("description"),
                "employees": ci.get("employees"),
                "country": ci.get("country"),
                "headquarters": ci.get("headquarters"),
                "ceo": ci.get("ceo"),
                "currency": ci.get("currency"),
            }
            # ETF fund facts (expense ratio, AUM, yield, …) for the dashboard —
            # these replace the stock-only tiles (P/E, beta, analyst target).
            if structured.get("etf_profile"):
                chart["etf_profile"] = structured["etf_profile"]

            # Recent headlines: the "why" behind a price move, and the first
            # thing a reader wants at the top of a report. Collected already —
            # it simply was not reaching the UI.
            news = (yf_result or {}).get("recent_news") or []
            if news:
                chart["news"] = [
                    {
                        "title": n.get("title"),
                        "publisher": n.get("publisher"),
                        "published": n.get("published"),
                    }
                    for n in news[:5]
                    if n.get("title")
                ]

            # S&P 500 over the same weekly grid, so the report can say whether
            # a move was the company or simply the market. Without a benchmark
            # "down 8%" is unreadable — it means nothing in a market down 10%.
            try:
                import yfinance as _yf

                spx = _yf.Ticker("^GSPC").history(period="1y", interval="1wk")
                if spx is not None and not spx.empty:
                    chart["benchmark"] = {
                        "symbol": "S&P 500",
                        "history": [
                            {
                                "date": idx.date().isoformat(),
                                "close": round(float(row["Close"]), 2),
                            }
                            for idx, row in spx.iterrows()
                            if row["Close"] == row["Close"]
                        ],
                    }
            except Exception as exc:
                _logger.debug("benchmark history unavailable: %s", exc)
            if hist is not None and not hist.empty:
                chart["price_history"] = [
                    {
                        "date": idx.date().isoformat(),
                        "close": round(float(row["Close"]), 2),
                    }
                    for idx, row in hist.iterrows()
                    if row["Close"] == row["Close"]
                ]
            q = structured.get("snapshot", {}).get("quarterly_income", {})
            chart["quarterly_revenue_m"] = {
                label: round(vals["total_revenue"] / 1e6, 1)
                for label, vals in sorted(q.items())
                if isinstance(vals, dict) and vals.get("total_revenue")
            }
            etf_p = structured.get("etf_portfolio") or {}
            if etf_p.get("sector_weightings_pct"):
                chart["sector_weightings_pct"] = etf_p["sector_weightings_pct"]

            # Revenue mix by business unit — charted on the Overview so the
            # split is visible without reading the narrative.
            seg = structured.get("segments") or {}
            for axis, key in (
                ("by_product", "revenue_by_segment"),
                ("by_geography", "revenue_by_geography"),
            ):
                periods = seg.get(axis) or []
                if not periods:
                    continue
                latest = periods[0]
                chart[key] = {
                    "fiscal_year": latest.get("fiscal_year"),
                    "total": latest.get("total"),
                    "segments": {
                        name: vals.get("revenue")
                        for name, vals in (latest.get("segments") or {}).items()
                    },
                    "pct_of_total": {
                        name: vals.get("pct_of_total")
                        for name, vals in (latest.get("segments") or {}).items()
                    },
                    # Prior years let the UI show growth per segment, which is
                    # the point — a static mix hides which unit is compounding.
                    "history": [
                        {
                            "fiscal_year": p.get("fiscal_year"),
                            "segments": {
                                n: v.get("revenue")
                                for n, v in (p.get("segments") or {}).items()
                            },
                        }
                        for p in periods
                    ],
                }

            def _f(v: Any) -> Optional[float]:
                try:
                    x = float(v)
                    return None if x != x else x
                except (TypeError, ValueError):
                    return None

            md = (yf_result or {}).get("market_data") or {}
            fd = (yf_result or {}).get("fundamental_data") or {}
            chart["key_stats"] = {
                # Settled close when known — the snapshot block below used to
                # overwrite this after the fact while market cap (and the
                # share-count fallback) had already divided by the live quote.
                "current_price": _f(
                    _early_px if _early_px is not None else md.get("current_price")
                ),
                "market_cap": _f(md.get("market_cap")),
                "pe_ratio": _f(fd.get("pe_ratio")),
                "high_52w": _f(md.get("high_52w")),
                "low_52w": _f(md.get("low_52w")),
                "beta": _f(md.get("beta")),
            }
            # The subject's own multiples, taken from the same peer-metrics
            # helper that prices the comparables, so the subject row and the
            # peer table cannot disagree about how IBM trades.
            subject = (structured.get("peers") or {}).get("rows") or []
            me = next((r for r in subject if r.get("is_subject")), {})
            for key in ("ev_to_ebitda", "peg", "fcf_yield_pct", "fwd_pe"):
                if me.get(key) is not None:
                    chart["key_stats"][key] = _f(me[key])
            # Share count is the single number everything else in this block
            # is derived from — never divided back out of a market cap that
            # embeds a different price. me["market_cap_b"] was computed inside
            # summarize_peers from *its own* live-quote fetch, seconds or
            # minutes apart from the settled-close snapshot used everywhere
            # else in the report; dividing that market cap by the settled
            # price recovered a share count 225m off (10,784m vs the correct
            # 10,559m), which then fed a market cap ($2,866B) that matched
            # neither the cover's nor the peer table's own figure. Shares are
            # instead derived from me's own internally consistent
            # (market_cap_b, current_price) pair, and every other dollar
            # figure in the file — cover market cap included — is built by
            # multiplying that share count back out against the settled
            # close (finalised in the snapshot block below, where the settled
            # price is known), so cover mcap / cover price is exactly the
            # share count the valuation uses, by construction rather than by
            # coincidence.
            if me.get("market_cap_b") and me.get("current_price"):
                subject_shares_m = (
                    (me["market_cap_b"] * 1e9) / me["current_price"] / 1e6
                )
            settled_price = chart["key_stats"].get("current_price")
            if subject_shares_m and settled_price:
                chart["key_stats"]["market_cap"] = _f(
                    subject_shares_m * 1e6 * settled_price
                )
            elif me.get("market_cap_b") is not None:
                chart["key_stats"]["market_cap"] = _f(me["market_cap_b"] * 1e9)

            # Cash-flow history, for the free-cash-flow-versus-capex exhibit.
            # summarize_financial_statements has always produced this; nothing
            # carried it into chart_data, so the one chart a reviewer wanted at
            # the centre of the note had no data to draw.
            fin = structured.get("financials") or {}
            if fin.get("cash_flow") or fin.get("annual_income"):
                # annual_income travels too so the review can divide operating
                # income by revenue and check it against the printed margin.
                chart["financials"] = {
                    k: fin[k] for k in ("cash_flow", "annual_income") if fin.get(k)
                }
            an = structured.get("analyst") or {}
            chart["analyst"] = {
                "price_targets": an.get("price_targets") or {},
                "rating_counts": (an.get("recommendation_trend") or [{}])[0],
            }
            sent = structured.get("sentiment") or {}
            st = (sent.get("social") or {}).get("stocktwits") or {}
            opt = sent.get("options_positioning") or {}
            mood = (sent.get("social") or {}).get("market_mood") or {}
            si = sent.get("short_interest") or {}
            search = sent.get("search_interest") or {}
            chart["sentiment_snapshot"] = {
                "stocktwits_bullish_pct": st.get("bullish_ratio_pct"),
                "stocktwits_labeled": (st.get("bullish") or 0)
                + (st.get("bearish") or 0),
                "watchers": st.get("watchers"),
                "put_call_oi_ratio": opt.get("put_call_oi_ratio"),
                "short_pct_of_float": si.get("short_pct_of_float"),
                "fear_greed_score": mood.get("fear_greed_score"),
                "fear_greed_rating": mood.get("rating"),
                "search_momentum_pct": search.get("momentum_pct"),
            }
            if structured.get("catalysts"):
                chart["catalysts"] = structured["catalysts"]
            peer_rows = (structured.get("peers") or {}).get("rows") or []
            if peer_rows:
                chart["peers"] = peer_rows
            # Valuation scenarios: unlevered FCF discounted at a CAPM-derived
            # WACC, bridged through net debt to equity value per share. The
            # previous grid discounted an EPS stream at hard-coded rates that
            # were anti-correlated with growth, so for a profitable compounder
            # every scenario could land below the traded price — which is
            # exactly what a reviewer rejected.
            eps_est = an.get("eps_estimates") or {}
            growth = (eps_est.get("+1y") or {}).get("growth_pct")
            fin = structured.get("financials") or {}
            cf_years = fin.get("cash_flow") or {}
            bs_years = fin.get("balance_sheet") or {}
            latest_cf = cf_years.get(max(cf_years)) if cf_years else {}
            latest_bs = bs_years.get(max(bs_years)) if bs_years else {}
            ks = chart.get("key_stats") or {}
            mcap = ks.get("market_cap")
            price = ks.get("current_price")
            # The one share count computed above, reused rather than
            # re-derived. Re-dividing chart mcap by chart price here was the
            # second of two independent share-count computations in this
            # function — they used different price sources and disagreed by
            # 225m shares (2.1%) in the artifact a reviewer caught it in.
            shares_m = subject_shares_m or (
                (mcap / price) / 1e6 if mcap and price and price > 0 else None
            )
            debt_m = latest_bs.get("total_debt_m")
            cash_m = latest_bs.get("cash_and_sti_m")
            scen = ys.fcf_dcf_scenarios(
                fcf_m=latest_cf.get("free_cash_flow_m"),
                shares_m=shares_m,
                net_debt_m=(debt_m or 0.0) - (cash_m or 0.0),
                base_wacc_pct=ys.wacc_pct(
                    beta=ks.get("beta"),
                    market_cap_m=(mcap / 1e6) if mcap else None,
                    total_debt_m=debt_m,
                ),
                growth_pct=growth,
            )
            if scen:
                chart["valuation_scenarios"] = scen
                # Sensitivity grid over the same two-stage model — the centre
                # cell equals the Base case by construction, so the two
                # exhibits can never disagree. Computed here (inside the cached
                # bundle) rather than at render time so cache hits carry it.
                sens = ys.fcf_dcf_sensitivity(
                    fcf_m=latest_cf.get("free_cash_flow_m"),
                    shares_m=shares_m,
                    net_debt_m=(debt_m or 0.0) - (cash_m or 0.0),
                    base_wacc_pct=ys.wacc_pct(
                        beta=ks.get("beta"),
                        market_cap_m=(mcap / 1e6) if mcap else None,
                        total_debt_m=debt_m,
                    ),
                    growth_pct=growth,
                )
                if sens:
                    chart["dcf_sensitivity"] = sens

            # An explicit three-year forecast, and a value derived from it.
            # Built revenue-first from consensus rather than from a single EPS
            # growth figure, because that figure is a one-year comparison and
            # broke on every capex-heavy compounder it was applied to.
            try:
                from ..tools import forecast as fc

                fcast = fc.build_forecast(
                    fin.get("annual_income") or {},
                    cf_years,
                    an.get("revenue_estimates_m"),
                )
                if fcast.get("years"):
                    chart["forecast"] = fcast
                    ebit_now = (
                        (fin.get("annual_income") or {})
                        .get(max(fin["annual_income"]), {})
                        .get("operating_income_m")
                    )
                    mult = fc.current_ev_ebit(
                        (mcap / 1e6) if mcap else None,
                        (debt_m or 0) - (cash_m or 0),
                        ebit_now,
                    )
                    valued = fc.value_by_exit_multiple(
                        fcast,
                        shares_m,
                        mult,
                        (debt_m or 0) - (cash_m or 0),
                        discount_pct=ys.wacc_pct(
                            beta=ks.get("beta"),
                            market_cap_m=(mcap / 1e6) if mcap else None,
                            total_debt_m=debt_m,
                        ),
                    )
                    if valued:
                        chart["forecast_valuation"] = valued
            except Exception as exc:
                _logger.warning("forecast failed for %s: %s", sym, exc)
            # sentiment_history is appended at apply time (kept fresh on cache
            # hits), so it is intentionally not stored in the cached chart here.
            bundle["chart"] = chart
        except Exception as exc:
            _logger.warning("Chart data generation failed: %s", exc)
            self.state.degradations.append(
                f"chart data: {exc} (the interactive Overview and every history "
                "tile statistic are built from this file)"
            )

        # Recorded once here (not at apply time) so it survives a cache hit and
        # always reflects when the underlying data was actually pulled — the
        # UI's freshness indicator would be misleading if this were stamped on
        # every cache-hit apply instead of the real network fetch.
        bundle["data_fetched_at"] = datetime.now().isoformat(timespec="seconds")

        # The price every stage must quote. Two fields can answer "what does it
        # trade at" — the last daily close and the analyst-target payload's
        # `current` — and they disagree (495.40 vs 495.4 vs a 3-day-old 502.54).
        # Pick one, name where it came from, and carry it with its timestamp.
        # The last *settled* close, not the latest tick. yfinance's newest daily
        # bar is today's bar while the session is running, so quoting it as a
        # close is untrue mid-session: a note generated at 11:27 ET said IBM
        # "closed at $237.45 on August 19" with the market open and the price
        # already $236.53 an hour later. A settled close is also stable, so two
        # stages running minutes apart cannot disagree.
        # A provider that reports the previous session explicitly beats
        # inferring it from a bar's date against market hours. Alpaca does;
        # nothing else in the chain has the concept, so the yfinance-derived
        # fallback stays for every keyless install.
        # Reuses the up-front resolution: a second provider call here could
        # return a different bar across a session boundary and re-split the
        # prices this block exists to unify.
        settled = _early_settled or {}
        px = settled.get("price")
        price_date = settled.get("date")
        basis = settled.get("basis")
        if px is None:
            px = ((bundle.get("chart") or {}).get("key_stats") or {}).get(
                "current_price"
            )
            basis = "latest available price" if px is not None else None
        bundle["snapshot"] = {
            "as_of": bundle["data_fetched_at"],
            "price": round(px, 2) if isinstance(px, (int, float)) else None,
            "price_date": price_date,
            "price_basis": basis,
            "price_source": (
                {"alpaca": "Alpaca (IEX)", "polygon": "Polygon"}.get(
                    str(settled.get("source") or ""), "Yahoo Finance"
                )
                if px is not None
                else None
            ),
        }
        # Finalise the one share count against the settled close. The chart
        # block above rebuilt key_stats.market_cap from these same shares but
        # against the *live* quote (the settled overwrite happens below), so
        # an IBM artifact carried a $217.5B cover cap alongside a 942.1M
        # valuation share count — 914.7M implied. Rebuilding here, where the
        # settled price is known, makes cover mcap / cover price exactly the
        # valuation share count. The snapshot carries both so renderers and
        # reviewers never re-derive them from different inputs.
        #
        # When the peers subject row is missing there is no subject_shares_m
        # and the forecast fell back to raw cap ÷ live price (a PEGA artifact
        # valued 164.4M shares beside a close implying 160.3M). The same
        # fallback is recomputed here against the settled close, so the
        # snapshot still freezes exactly what the cover implies.
        final_shares_m = subject_shares_m
        if not final_shares_m:
            _mcap_now = ((bundle.get("chart") or {}).get("key_stats") or {}).get(
                "market_cap"
            )
            if (
                isinstance(_mcap_now, (int, float))
                and isinstance(px, (int, float))
                and px > 0
            ):
                final_shares_m = _mcap_now / px / 1e6
        if final_shares_m and isinstance(px, (int, float)) and px > 0:
            settled_px = round(px, 2)
            snap_mcap = final_shares_m * 1e6 * settled_px
            bundle["snapshot"]["shares_m"] = round(final_shares_m, 1)
            bundle["snapshot"]["market_cap"] = snap_mcap
            chart_snap = bundle.get("chart") or {}
            if isinstance(chart_snap.get("key_stats"), dict):
                chart_snap["key_stats"]["market_cap"] = snap_mcap
        # One price in the file, not two. key_stats.current_price carried the
        # live bar while the snapshot carried the settled close, so a single
        # report could show $232.67 in the header and compute upside off
        # $236.68 in the scenario table — the identity failure a reviewer
        # caught as "$237, $237.45 and chart $238 on the same as-of".
        if isinstance(px, (int, float)):
            settled_px = round(px, 2)
            chart_now = bundle.get("chart") or {}
            if chart_now.get("key_stats"):
                chart_now["key_stats"]["current_price"] = settled_px
            # The analyst payload carries its own live "current" and an upside
            # derived from it. Left alone that is a third price in the same
            # file and a percentage disagreeing with the header. Both the
            # prompt copy and the chart copy are normalised, and the upside
            # recomputed so every derived figure follows the settled close.
            for block in (
                (structured.get("analyst") or {}).get("price_targets"),
                (chart_now.get("analyst") or {}).get("price_targets"),
            ):
                if not isinstance(block, dict):
                    continue
                block["current_price"] = settled_px
                mean = block.get("mean")
                block["implied_upside_pct"] = (
                    round((mean - settled_px) / settled_px * 100, 1)
                    if isinstance(mean, (int, float)) and settled_px
                    else None
                )
        return bundle

    def _enrich_with_premium_providers(
        self, symbol: str, structured: Dict[str, Any]
    ) -> None:
        """Deepen ``structured`` in place with FMP data when an API key is
        configured (10y statements, estimate revisions, an earnings-call
        transcript excerpt, and insider-trade detail) — a no-op when FMP
        isn't configured, and gated to deep runs only since the transcript
        excerpt alone roughly doubles prompt volume for that stage.

        Never raises: provider methods already degrade to ``{}``/``{"error"}``
        internally, so a bad key or an outage just means this contributes
        nothing beyond what the keyless yfinance summarizers already added.

        Revenue segmentation is the exception to the deep-only gate: it is one
        small dict, it is the single most-asked-for fundamental fact ("how much
        of Amazon is AWS?"), and no keyless source provides it — so it runs at
        every depth while the bulky extras stay gated.
        """
        from .. import run_diagnostics as diag
        from ..config.settings import settings
        from ..tools.providers import ROUTER
        from ..tools.providers.base import is_capable

        def _attempt(item: str, source: str, key: Any, fn, apply) -> None:
            """Run one optional enrichment and record why it produced nothing.

            The stages can only say a value was absent; only here can we tell a
            missing key from a tier limit from a failed request — which is the
            difference between a config fix, a billing decision and a retry.
            """
            if not key:
                diag.record(item, diag.NOT_CONFIGURED, source)
                return
            try:
                result = fn()
            except Exception as exc:
                diag.record(item, diag.FAILED, source, str(exc)[:160])
                _logger.warning("%s enrichment failed for %s: %s", item, symbol, exc)
                return
            if isinstance(result, dict) and result.get("error"):
                diag.record(item, diag.FAILED, source, str(result["error"])[:160])
                return
            if not is_capable(result):
                # {} from a provider that *is* configured means either a tier
                # limit or genuinely no data; the provider logs which.
                diag.record(item, diag.NOT_IN_PLAN, source)
                return
            if not apply(result):
                diag.record(item, diag.NO_DATA, source)

        sec_key = settings.sec_api_key
        fin_key = settings.finnhub_api_key
        news_key = settings.alpha_vantage_api_key or settings.marketaux_api_key

        # Filing-derived enrichment (sec-api.io) is independent of FMP: Form 4
        # detail and 10-K sections come from the filings themselves, and are
        # worth having at every depth since they anchor the ownership and risk
        # stages to what the company actually disclosed.
        if self._is_etf:
            for item in ("insider transactions", "10-K sections", "earnings surprises"):
                diag.record(item, diag.NOT_APPLICABLE, "", "funds file no 10-K")
        else:

            def _apply_insider(r):
                own = structured.setdefault("ownership", {})
                if not r.get("insider_trades"):
                    return False
                own["insider_trades_detail"] = r["insider_trades"]
                if r.get("open_market_summary"):
                    own["insider_open_market_summary"] = r["open_market_summary"]
                return True

            _attempt(
                "insider transactions",
                "sec-api.io",
                sec_key,
                lambda: ROUTER.get_insider_trades(symbol),
                _apply_insider,
            )
            _attempt(
                "10-K sections (business/risk/MD&A)",
                "sec-api.io",
                sec_key,
                lambda: ROUTER.get_filing_sections(symbol),
                lambda r: bool(structured.__setitem__("filing_sections", r) or True),
            )
            _attempt(
                "earnings surprises",
                "finnhub",
                fin_key,
                lambda: ROUTER.get_earnings_surprises(symbol),
                lambda r: bool(r.get("quarters"))
                and bool(structured.__setitem__("earnings_surprises", r) or True),
            )
            # Dated, source-attributed company news. The keyless path scrapes
            # Google/Bing/Yahoo RSS, which breaks silently when a layout
            # changes; this capability existed in the router and the Finnhub
            # client but had no caller at all.
            _attempt(
                "company news",
                "finnhub",
                fin_key,
                lambda: ROUTER.get_company_news(symbol),
                lambda r: bool(r.get("articles"))
                and bool(structured.__setitem__("company_news", r) or True),
            )
            _attempt(
                "insider sentiment trend",
                "finnhub",
                fin_key,
                lambda: ROUTER.get_insider_sentiment(symbol),
                lambda r: bool(r.get("months"))
                and bool(
                    structured.setdefault("ownership", {}).__setitem__(
                        "insider_sentiment", r
                    )
                    or True
                ),
            )

        _attempt(
            "analyst recommendation trend",
            "finnhub",
            fin_key,
            lambda: ROUTER.get_recommendation_trends(symbol),
            lambda r: bool(r.get("recommendation_trend"))
            and bool(
                structured.setdefault("analyst", {}).__setitem__(
                    "recommendation_trend", r["recommendation_trend"]
                )
                or True
            ),
        )

        def _apply_news(r):
            if not r.get("sentiment"):
                return False
            sent = structured.setdefault("sentiment", {})
            sent["news_sentiment"] = r["sentiment"]
            sent["scored_headlines"] = [
                {
                    "headline": a.get("headline"),
                    "sentiment": a.get("sentiment_label"),
                    "score": a.get("sentiment_score"),
                    "published_at": a.get("published_at"),
                }
                for a in (r.get("articles") or [])[:12]
            ]
            return True

        _attempt(
            "news sentiment scores",
            "alpha vantage / marketaux",
            news_key,
            lambda: ROUTER.get_news_sentiment(symbol),
            _apply_news,
        )

        _attempt(
            "peer comparables",
            "fmp / finnhub",
            settings.fmp_api_key or fin_key,
            lambda: ROUTER.get_peers(symbol),
            lambda r: bool(r.get("peers"))
            and bool(structured.__setitem__("peer_set", r) or True),
        )

        _attempt(
            "shareholder yield & dividends",
            "fmp",
            settings.fmp_api_key,
            lambda: ROUTER.get_shareholder_returns(symbol),
            lambda r: bool(structured.__setitem__("shareholder_returns", r) or True),
        )

        _attempt(
            "revenue segmentation",
            "fmp",
            settings.fmp_api_key,
            lambda: ROUTER.get_revenue_segments(symbol),
            lambda r: bool(structured.__setitem__("segments", r) or True),
        )

        # Bulky extras stay gated to deep runs: the transcript excerpt alone
        # roughly doubles prompt volume for the fundamental stage.
        if self.state.analysis_depth != "deep":
            for item in ("10-year statements", "earnings-call transcript"):
                diag.record(item, diag.NOT_APPLICABLE, "", "deep-depth runs only")
            return

        fmp_key = settings.fmp_api_key
        _attempt(
            "10-year statements",
            "fmp",
            fmp_key,
            lambda: ROUTER.get_statements(symbol, years=10),
            lambda r: bool(structured.__setitem__("statements_10y", r) or True),
        )
        _attempt(
            "analyst estimate revisions",
            "fmp",
            fmp_key,
            lambda: ROUTER.get_estimates(symbol),
            lambda r: bool(r.get("estimate_revisions"))
            and bool(
                structured.setdefault("analyst", {}).__setitem__(
                    "estimate_revisions", r["estimate_revisions"]
                )
                or True
            ),
        )
        _attempt(
            "earnings-call transcript",
            "fmp",
            fmp_key,
            lambda: ROUTER.get_transcript(symbol),
            lambda r: bool(structured.__setitem__("transcript", r) or True),
        )
        if self._is_etf:
            _attempt(
                "ETF holdings & sector weights",
                "fmp",
                fmp_key,
                lambda: ROUTER.get_etf_holdings(symbol),
                lambda r: bool(
                    structured.__setitem__(
                        "etf_portfolio",
                        {**(structured.get("etf_portfolio") or {}), **r},
                    )
                    or True
                ),
            )

    def _update_sentiment_history(
        self, snapshot: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """Append today's sentiment snapshot to the per-symbol history file.

        Enables trend statements like 'retail bullishness up from 62% to 82%
        over two weeks' across runs. One entry per day, capped at 120 days.
        """
        import datetime as _dt

        path = (
            Path(settings.data_output_dir)
            / f"{self.state.symbol.upper()}_sentiment_history.json"
        )
        history: List[Dict[str, Any]] = []
        try:
            if path.exists():
                history = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            history = []
        today = _dt.date.today().isoformat()
        entry = {
            "date": today,
            "stocktwits_bullish_pct": snapshot.get("stocktwits_bullish_pct"),
            "put_call_oi_ratio": snapshot.get("put_call_oi_ratio"),
            "short_pct_of_float": snapshot.get("short_pct_of_float"),
            "fear_greed_score": snapshot.get("fear_greed_score"),
        }
        history = [h for h in history if h.get("date") != today] + [entry]
        history = history[-120:]
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(history, indent=1), encoding="utf-8")
        except Exception as exc:
            _logger.warning("Could not persist sentiment history: %s", exc)
        return history

    # ── stage runner ───────────────────────────────────────────────────────────

    # Markers that only ever appear when the model emitted machinery instead
    # of analysis: tracebacks, provider error envelopes, HTTP mechanics.
    # Kept tight — ordinary prose ("the company failed to meet guidance")
    # must never trip them.
    _STAGE_ERROR_MARKERS = (
        "traceback (most recent call",
        "error code:",
        "status code",
        "exception:",
        "failed with status",
    )

    def _stage_problem(self, key: str, text: str) -> Optional[str]:
        """Why a stage output is unusable, or None when it is acceptable.

        Catches what the per-stage except cannot: a crew that *succeeded*
        while producing nothing a reader could use — an empty answer, a stub
        below the resumability floor, prose without sections, or leaked
        machinery. Returning a reason (rather than raising) lets the caller
        retry boundedly before recording the error. Instance method (not
        classmethod): on this Flow subclass underscore attributes are
        Pydantic private attributes and only resolve via the instance.
        """
        body = text or ""
        if len(body) < self._MIN_RESUMABLE_CHARS:
            return f"only {len(body)} chars (floor {self._MIN_RESUMABLE_CHARS})"
        if "## " not in body:
            return "no markdown sections"
        lowered = body.lower()
        for marker in self._STAGE_ERROR_MARKERS:
            if marker in lowered:
                return f"leaked machinery ({marker!r})"
        if self._looks_truncated(body):
            return "output appears truncated"
        return None

    @staticmethod
    def _looks_truncated(text: str) -> bool:
        """Detect output cut off mid-generation (premature stop / token cap).

        Free models sometimes end an answer mid-word or leave markdown open.
        CrewAI treats any non-error response as success, so without this check
        a beheaded analysis is stored and reported as ✓ complete. Heuristics:
        an unclosed **bold** marker, or a final line that ends mid-word with no
        terminal punctuation. Deliberately conservative — tables and code
        blocks legitimately end without sentence punctuation.
        """
        stripped = text.rstrip()
        if not stripped:
            return False
        if stripped.count("**") % 2 != 0:
            return True
        last_line = stripped.splitlines()[-1].rstrip()
        # Headings/list/table/blockquote endings are legitimate without
        # sentence punctuation.
        if re.match(r"^[#>|*\-\d]", last_line):
            return False
        return len(last_line) > 0 and last_line[-1] not in ".!?:;)\"'”]"

    def _run_stages(self, stages: List[Tuple[type, str, str]]) -> None:
        """Run independent analysis stages concurrently.

        Each stage is its own mini-crew (own agent + task), so they parallelize
        cleanly; results land in state and on disk as they complete.
        """
        inputs = self._inputs()
        sym = self.state.symbol

        stage_expected = self._prompts["shared"]["stage_expected_output"]

        if self._resume:
            stages = self._skip_completed_stages(stages)
            if not stages:
                return

        # One retry for a stage that errored or produced an unusable
        # document. Bounded at one: the per-run LLM budget is the backstop,
        # but a retry loop here would spend it on a stage that keeps failing
        # instead of letting the surviving stages complete.
        _STAGE_MAX_ATTEMPTS = 2

        def _one(spec: Tuple[type, str, str]) -> Tuple[str, str]:
            cls, key, desc = spec
            last_exc: Optional[Exception] = Exception(f"{key}: no attempt ran")
            for attempt in range(1, _STAGE_MAX_ATTEMPTS + 1):
                try:
                    ag = self._make_agent(cls)
                    t = Task(
                        name=f"{key.replace('_', ' ').title()} Analysis",
                        description=self._with_data(desc),
                        expected_output=stage_expected,
                        agent=ag,
                        markdown=True,
                    )
                    stage_inputs = dict(inputs, analysis_key=key)
                    text = _result_str(
                        _run_crew(
                            [ag],
                            [t],
                            stage_inputs,
                            log_suffix=key,
                            category=_category_for_agent_class(cls),
                        )
                    )
                    problem = self._stage_problem(key, text)
                    if problem is None:
                        if attempt > 1:
                            _logger.info(
                                "Stage '%s' recovered on attempt %d", key, attempt
                            )
                        return key, text
                    last_exc = Exception(f"{key}: rejected output ({problem})")
                except Exception as exc:
                    last_exc = exc
                _logger.warning(
                    "Stage '%s' attempt %d/%d failed: %s",
                    key,
                    attempt,
                    _STAGE_MAX_ATTEMPTS,
                    last_exc,
                )
            raise last_exc

        max_workers = max(1, min(len(stages), settings.max_workers))
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futures = {ex.submit(_one, s): s[1] for s in stages}
            for fut in as_completed(futures):
                key = futures[fut]
                try:
                    k, text = fut.result()
                    assert k == key, f"Stage key mismatch: got {k!r}, expected {key!r}"
                    setattr(self.state, key, {"result": text})
                    _write_report_file(sym, self._stage_filename(key), text)
                    print(f"  ✓ {key.replace('_', ' ').title()} analysis", flush=True)
                    if self._looks_truncated(text):
                        msg = (
                            f"{key}: output appears truncated after retry — "
                            "analysis may be incomplete"
                        )
                        _logger.warning("%s", msg)
                        self.state.degradations.append(msg)
                except Exception as exc:
                    _logger.error("Stage '%s' failed: %s", key, exc)
                    # A failed stage degrades the report, it does not fail the
                    # run: synthesis and report generation still execute on
                    # whatever succeeded (plus the deterministic collected-data
                    # side-channels), so the stage is named here — surfaced in
                    # the run report, job result, and history marker — rather
                    # than in state.errors, which would mark the whole run
                    # "failed" despite complete artifacts.
                    self.state.degradations.append(
                        f"{key}: analysis stage failed ({exc}) — "
                        "report generated without this stage's findings"
                    )

    # ── stage 2: route by depth ────────────────────────────────────────────────

    @router(collect_data)
    def route_by_depth(self) -> str:
        """Route to quick, standard, or deep analysis based on analysis_depth."""
        return self.state.analysis_depth  # returns "quick" | "standard" | "deep"

    # ── stage descriptions (shared between depths) ────────────────────────────

    def _desc_technical(self, brief: bool = False, backtest: bool = False) -> str:
        t = self._prompts["technical"]
        desc = (
            (t["brief"] if brief else t["comprehensive"]) + " " + t["indicators_source"]
        )
        if backtest:
            desc += " " + t["backtest_addendum"]
        return desc

    def _desc_for(self, key: str) -> str:
        """Stage description from flow_tasks.yaml, honouring stock/ETF variants."""
        spec = self._prompts[key]
        if isinstance(spec, dict) and ("stock" in spec or "etf" in spec):
            return spec["etf" if self._is_etf else "stock"]
        return spec["description"] if isinstance(spec, dict) else str(spec)

    # Below this, a stage file is treated as a stub rather than real analysis —
    # an empty or one-line file means the stage did not actually produce work.
    _MIN_RESUMABLE_CHARS = 200

    def _resume_cutoff(self) -> Optional[float]:
        """Epoch seconds before which a stage file is too old to reuse.

        Derived from the run's own snapshot, with `data_cache_ttl` as the
        tolerance — the same window that decides a fetched bundle is still
        current, so resume and caching cannot disagree about what "fresh"
        means. Returns None (reuse anything) when there is no snapshot to
        compare against, which keeps resume working for callers that skip
        collection entirely.
        """
        as_of = (self.state.snapshot or {}).get("as_of")
        if not as_of:
            return None
        try:
            stamped = datetime.fromisoformat(str(as_of)).timestamp()
        except ValueError:
            return None
        return stamped - max(0, int(getattr(settings, "data_cache_ttl", 0) or 0))

    def _skip_completed_stages(
        self, stages: List[Tuple[type, str, str]]
    ) -> List[Tuple[type, str, str]]:
        """Drop stages whose output already exists, loading it into state.

        Resume exists so a run that died partway (rate limit, exhausted credits,
        cancelled) can be finished without paying again for the stages that
        already succeeded. Only the specialist stages are reusable: the
        recommendation and report are always regenerated, because they
        synthesize *all* stages and would otherwise reflect a partial set.

        A stage file is only reusable while it still describes the *same*
        market snapshot. Without that test, resume silently mixed vintages: an
        MSFT run reused stage prose written three days earlier, so the report
        quoted a $502.54 price and 56 analysts beside charts built from a fetch
        minutes old showing $495.40 and 69 analysts. Anything older than the
        snapshot is re-run rather than reused.
        """
        todo: List[Tuple[type, str, str]] = []
        cutoff = self._resume_cutoff()
        for spec in stages:
            key = spec[1]
            path = (
                Path(settings.report_output_dir)
                / self.state.symbol.upper()
                / self._stage_filename(key)
            )
            try:
                text = path.read_text(encoding="utf-8").strip()
            except OSError:
                text = ""
            if text and cutoff is not None:
                try:
                    if path.stat().st_mtime < cutoff:
                        _logger.info(
                            "[resume] discarding stale %s analysis for %s "
                            "(predates this run's data snapshot)",
                            key,
                            self.state.symbol,
                        )
                        text = ""
                except OSError:
                    text = ""
            if len(text) >= self._MIN_RESUMABLE_CHARS:
                setattr(self.state, key, {"result": text})
                self.state.resumed_stages.append(key)
                _logger.info(
                    "[resume] reusing existing %s analysis for %s",
                    key,
                    self.state.symbol,
                )
                print(
                    f"  ↻ {key.replace('_', ' ').title()} analysis (reused)", flush=True
                )
            else:
                todo.append(spec)
        return todo

    def _stages_for(self, depth: str) -> List[Tuple[type, str, str]]:
        stages: List[Tuple[type, str, str]] = []
        # Investor-first report: technical analysis only runs in deep mode and is
        # framed as a timing footnote; the standard path covers ownership instead.
        if depth == "deep" and not self._is_etf:
            stages.append(
                (
                    TechnicalAnalystAgent,
                    "technical",
                    self._desc_technical(brief=False, backtest=True),
                )
            )
        stages.append(
            (FundamentalAnalystAgent, "fundamental", self._desc_for("fundamental"))
        )
        if depth in ("standard", "deep"):
            if not self._is_etf:
                stages.append(
                    (FundamentalAnalystAgent, "ownership", self._desc_for("ownership"))
                )
            stages += [
                (RiskAnalystAgent, "risk", self._desc_for("risk")),
                (SentimentAnalystAgent, "sentiment", self._desc_for("sentiment")),
            ]
        if depth == "deep":
            stages += [
                (MarketAnalystAgent, "market", self._desc_for("market")),
                (IndustryAnalystAgent, "industry", self._desc_for("industry")),
                (CompetitorAnalystAgent, "competitor", self._desc_for("competitor")),
                (EconomicAnalystAgent, "economic", self._desc_for("economic")),
            ]
        return stages

    # ── stage 3: analysis paths (stages run concurrently) ─────────────────────

    @listen("quick")
    def quick_analysis(self) -> None:
        """Fast path: fundamental (and technical for stocks)."""
        self._run_stages(self._stages_for("quick"))

    @listen("standard")
    def standard_analysis(self) -> None:
        """Standard path: technical, fundamental, risk, and sentiment."""
        self._run_stages(self._stages_for("standard"))

    @listen("deep")
    def deep_analysis(self) -> None:
        """Deep path: all specialist analysts."""
        self._run_stages(self._stages_for("deep"))

    # ── stage 4: synthesize recommendation ────────────────────────────────────

    @listen(or_(quick_analysis, standard_analysis, deep_analysis))
    def synthesize_recommendation(self) -> None:
        """Generate investment recommendation from all completed analyses."""
        context_summary = "\n".join(
            f"{k}: {v.get('result', '')[:1500]}"
            for k, v in {
                "technical": self.state.technical,
                "fundamental": self.state.fundamental,
                "ownership": self.state.ownership,
                "risk": self.state.risk,
                "sentiment": self.state.sentiment,
                "market": self.state.market,
                "industry": self.state.industry,
                "competitor": self.state.competitor,
                "economic": self.state.economic,
            }.items()
            if v
        )

        agent = self._make_agent(InvestmentAdvisorAgent)
        # A hard failure on a specialized (per-agent) model is worth one retry
        # on the global model; on the global model itself it isn't.
        specialized = self._advisor_on_specialized_model(agent)
        rec = self._prompts["recommendation"]
        snap_price = (self.state.snapshot or {}).get("price")
        try:
            current_price: Optional[float] = (
                float(snap_price) if snap_price is not None else None
            )
        except (TypeError, ValueError):
            current_price = None
        t = Task(
            name="Investment Recommendation",
            description=self._with_prose_rules(self._desc_for("recommendation")),
            expected_output=rec["expected_output"],
            agent=agent,
            output_pydantic=InvestmentRecommendation,
            guardrail=_make_recommendation_guardrail(current_price),
            guardrail_max_retries=2,
        )
        inputs = dict(
            self._inputs(),
            analyses_summary=context_summary,
            historical_context=self._format_historical_context(),
        )
        try:
            result = _run_crew([agent], [t], inputs, category="synthesis")
            rec_text = _result_str(result)
        except Exception as exc:
            if not specialized:
                _logger.warning(
                    "Recommendation crew failed for %s: %s; "
                    "report will fall back to N/A rating",
                    self.state.symbol,
                    exc,
                )
                self.state.degradations.append(
                    f"recommendation: {exc}"
                    " (no investment_recommendation.json — the report and history "
                    "tile lose their rating, target price and confidence)"
                )
                return
            # The advisor's specialized model failed after CrewAI's own retries.
            # Rebuild the same task on the global model and try once more before
            # degrading — a weak-but-present rating beats no rating.
            _logger.warning(
                "Recommendation crew failed for %s on the specialized model: %s; "
                "retrying once on the global model",
                self.state.symbol,
                exc,
            )
            print(
                f"  ⏳ {self.state.symbol}: specialized model failed — "
                "retrying recommendation on the global model…",
                flush=True,
            )
            try:
                global_cfg = config_loader.load_llm_config().global_defaults
                fallback_agent = InvestmentAdvisorAgent(
                    global_cfg.provider, global_cfg.model
                ).get_agent()
                t.agent = fallback_agent
                result = _run_crew([fallback_agent], [t], inputs)
                rec_text = _result_str(result)
                self.state.degradations.append(
                    f"recommendation: specialized model failed ({exc}); "
                    "produced by the global fallback model instead"
                )
            except Exception as exc2:
                _logger.warning(
                    "Recommendation crew failed for %s even on the global "
                    "fallback model: %s; report will fall back to N/A rating",
                    self.state.symbol,
                    exc2,
                )
                self.state.degradations.append(
                    f"recommendation: {exc2}"
                    " (no investment_recommendation.json — the report and history "
                    "tile lose their rating, target price and confidence)"
                )
                return

        self.state.recommendation = {"result": rec_text}
        # _result_str returns clean JSON when output_pydantic parsed successfully
        _write_report_file(
            self.state.symbol,
            f"{self.state.symbol}_investment_recommendation.json",
            _strip_md_fences(rec_text),
        )

    # ── stage 5: generate report ───────────────────────────────────────────────

    @listen(synthesize_recommendation)
    def generate_report(self) -> None:
        """Write the synthesized research narrative, then render the HTML report.

        The agent's job is the one thing an LLM is needed for: a single
        coherently-voiced narrative that becomes the body of the HTML report.
        Rendering itself is deterministic templating done in code afterwards —
        no tool calls, no loop risk.
        """
        sym = self.state.symbol
        agent = self._make_agent(ReportGeneratorAgent)
        all_analyses = {
            "technical": self.state.technical,
            "fundamental": self.state.fundamental,
            "ownership": self.state.ownership,
            "risk": self.state.risk,
            "sentiment": self.state.sentiment,
            "market": self.state.market,
            "industry": self.state.industry,
            "competitor": self.state.competitor,
            "economic": self.state.economic,
            "recommendation": self.state.recommendation,
        }
        summary = "\n".join(
            f"### {k}\n{v.get('result', 'N/A')[:3000]}"
            for k, v in all_analyses.items()
            if v
        )

        rep = self._prompts["report"]
        t = Task(
            name="Report Generation",
            description=self._with_prose_rules(self._desc_for("report")),
            expected_output=rep["expected_output"],
            agent=agent,
            # Native output validation: CrewAI re-prompts the agent with the
            # guardrail feedback when the answer isn't the narrative document
            guardrail=_narrative_guardrail,
            guardrail_max_retries=1,
            markdown=True,
        )
        report_inputs = dict(self._inputs(), analyses_summary=summary)
        # Free-provider pools intermittently return empty/malformed responses
        # (crewai raises "'NoneType' object is not subscriptable" indexing
        # response.choices[0]). One retry clears the transient case before we
        # degrade the whole report to the executive summary.
        narrative = ""
        last_exc: Optional[Exception] = None
        for attempt in (1, 2):
            try:
                result = _run_crew([agent], [t], report_inputs, category="synthesis")
                narrative = _strip_md_fences(_result_str(result))
                if narrative.count("## ") >= 3:
                    break
                last_exc = None  # got text, just structurally short — no retry
                break
            except Exception as exc:
                last_exc = exc
                _logger.warning(
                    "Report crew attempt %d failed for %s: %s",
                    attempt,
                    sym,
                    exc,
                )
        if narrative.count("## ") >= 3:
            self.state.report = narrative
            _write_report_file(sym, f"{sym}_comprehensive_report.md", narrative)
            self._self_review_and_repair(agent)
        else:
            if last_exc is not None:
                self.state.degradations.append(
                    f"report narrative: {last_exc} after retry "
                    "(HTML falls back to the executive summary)"
                )
            else:
                self.state.degradations.append(
                    "report narrative: malformed (fewer than 3 sections) — HTML "
                    "falls back to the executive summary"
                )
            _logger.warning(
                "Narrative unusable for %s; HTML will fall back to the "
                "executive summary",
                sym,
            )
            self.state.report = narrative

        self._render_html()

    def _self_review_and_repair(self, agent: Any) -> None:
        """Audit the draft report pre-publish; run one surgical repair if needed.

        Clean drafts cost zero extra LLM calls. When deterministic checks flag a
        numeric contradiction or prompt leak, a single editing pass fixes it before
        HTML/PDF rendering.
        """
        from .. import llm_budget
        from ..tools.self_review import audit_report_draft

        sym = self.state.symbol
        if llm_budget.aborted() or not self.state.report:
            return
        try:
            audit = audit_report_draft(sym, self.state.report)
            issues = audit.get("issues") or []
            if not issues:
                _logger.info("[self-review] %s: passed cleanly (0 issues)", sym)
                return

            issues_text = "\n".join(
                f"- [{i.get('severity', 'error')}] {i.get('code')}: {i.get('detail')}"
                for i in issues
            )
            _logger.info(
                "[self-review] %s: %d issue(s) found — running surgical repair",
                sym,
                len(issues),
            )
            sr = self._prompts["self_review"]
            t = Task(
                name="Report Self-Review",
                description=self._with_prose_rules(sr["description"]),
                expected_output=sr["expected_output"],
                agent=agent,
                guardrail=_narrative_guardrail,
                guardrail_max_retries=1,
                markdown=True,
            )
            repair_inputs = dict(
                self._inputs(),
                authoritative_facts=audit.get("authoritative_facts") or "",
                self_review_issues=issues_text,
                draft_report=self.state.report,
            )
            result = _run_crew([agent], [t], repair_inputs, category="self_review")
            revised = _strip_md_fences(_result_str(result))
            if revised.count("## ") >= 3:
                post = audit_report_draft(sym, revised)
                post_issues = post.get("issues") or []
                if len(post_issues) < len(issues):
                    self.state.report = revised
                    _write_report_file(sym, f"{sym}_comprehensive_report.md", revised)
                    _logger.info(
                        "[self-review] %s: repaired (%d -> %d issue(s))",
                        sym,
                        len(issues),
                        len(post_issues),
                    )
                else:
                    _logger.warning(
                        "[self-review] %s: repair did not reduce issues (%d -> %d); "
                        "keeping original draft",
                        sym,
                        len(issues),
                        len(post_issues),
                    )
            else:
                _logger.warning(
                    "[self-review] %s: repair output lacked structure; "
                    "keeping original draft",
                    sym,
                )
        except Exception as exc:
            _logger.warning(
                "[self-review] %s failed (%s) — keeping original draft",
                sym,
                exc,
            )

    def _render_html(self) -> None:
        """Publish the HTML report. Deterministic — never done by the LLM."""
        from .. import llm_budget
        from ..tools.report_tools import render_html_report

        sym = self.state.symbol

        # A cancelled run has, by definition, only some of its stages. Rendering
        # anyway republishes the previous run's files around whatever this one
        # managed to write: the report a reviewer rejected was rendered by an
        # aborted run and mixed three collection times in one document. Leave
        # the last good report in place instead.
        if llm_budget.aborted():
            _logger.warning(
                "Run for %s was cancelled — keeping the previous report rather "
                "than publishing a partial one",
                sym,
            )
            self.state.degradations.append(
                "html render: skipped because the run was cancelled (the "
                "previous report is left untouched rather than overwritten "
                "with a partial one)"
            )
            return

        try:
            current_rec: Dict[str, Any] = {}
            rec_text = (self.state.recommendation or {}).get("result")
            if rec_text:
                try:
                    current_rec = json.loads(_strip_md_fences(str(rec_text)))
                except (TypeError, ValueError):
                    current_rec = {}
            rendered = render_html_report(
                sym,
                asset_type=self.state.asset_type,
                analysis_data={
                    "investment_recommendation": current_rec,
                    # An explicit empty recommendation means this run failed to
                    # produce one. The renderer must not silently revive the
                    # previous run's JSON from the shared symbol directory.
                    "current_run_only": True,
                },
            )
            if rendered.get("report_path"):
                self.state.report = rendered["report_path"]
        except Exception as exc:
            _logger.warning("HTML render failed for %s: %s", sym, exc)
            self.state.degradations.append(
                f"html render: {exc} (no viewable report for this run)"
            )

        # The typeset note. Separate from the HTML view and non-fatal: a
        # failure here costs the PDF, not the run.
        try:
            from ..tools.pdf_report import render_pdf_report

            if render_pdf_report(sym, asset_type=self.state.asset_type) is None:
                self.state.degradations.append(
                    "pdf render: produced no file (the Download PDF button will "
                    "fall back to the previous note)"
                )
        except Exception as exc:
            _logger.warning("PDF render failed for %s: %s", sym, exc)
            self.state.degradations.append(f"pdf render: {exc} (no typeset note)")

    # ── public API ─────────────────────────────────────────────────────────────

    def analyze_stock(
        self, symbol: str, analysis_depth: str = "standard", **kwargs: Any
    ) -> Dict[str, Any]:
        """Run the full flow for a single stock or ETF."""
        try:
            from .. import token_meter, tool_telemetry
            from ..llm_budget import reset as _reset_llm_budget
            from ..llm_budget import used as _llm_calls_used

            symbol = normalize_symbol(symbol)
            _reset_llm_budget()
            token_meter.reset()
            tool_telemetry.reset()
            # Explicitly clear mutable state so repeated calls on the same
            # flow instance never bleed results from a prior symbol into the next.
            self.state.errors = []
            self.state.degradations = []
            self.state.resumed_stages = []
            from .. import run_diagnostics as _diag

            _diag.reset()
            self.state.report = ""
            self.state.recommendation = {}
            self.state.technical = {}
            self.state.fundamental = {}
            self.state.ownership = {}
            self.state.risk = {}
            self.state.sentiment = {}
            self.state.market = {}
            self.state.industry = {}
            self.state.competitor = {}
            self.state.economic = {}
            resolved_type = self._resolve_asset_type(symbol)
            self.kickoff(
                inputs={
                    "symbol": symbol,
                    "analysis_depth": analysis_depth,
                    "asset_type": resolved_type,
                    "llm_provider": self._llm_provider,
                    "model": self._model,
                    **kwargs,
                }
            )
            token_meter.check_alert()
            # One consolidated console line per unavailable dataset, with the
            # actual cause — the operator's answer to "why is this thin?".
            _diag.log_summary(symbol)
            errors = list(self.state.errors)
            degradations = list(self.state.degradations)
            if degradations:
                # Logged at WARNING at each site too, but a single consolidated
                # line means one grep answers "what did this run not produce?"
                _logger.warning(
                    "[degraded] %s completed with %d degradation(s): %s",
                    symbol,
                    len(degradations),
                    "; ".join(degradations),
                )
            return {
                "symbol": symbol,
                "analysis_depth": analysis_depth,
                "report": self.state.report,
                "recommendation": self.state.recommendation,
                "status": "failed" if errors else "completed",
                "error": "; ".join(errors) if errors else None,
                "errors": errors,
                # Deliberately does not change `status`: a degraded run is still
                # worth showing. It travels with the result so the caller can
                # surface it instead of it living only in the log.
                "degradations": degradations,
                # Stages carried over from a previous run rather than re-run.
                "resumed_stages": list(self.state.resumed_stages),
                # Why each optional dataset is absent (run report + console).
                "data_gaps": _diag.snapshot(),
                "token_usage": token_meter.snapshot(),
                "tool_usage": tool_telemetry.snapshot(),
                "llm_calls": _llm_calls_used(),
                "timestamp": datetime.now().isoformat(),
            }
        except Exception as e:
            _logger.error("Flow analysis failed for %s: %s", symbol, e)
            token_meter.check_alert()
            return {
                "symbol": symbol,
                "error": str(e),
                "status": "failed",
                "timestamp": datetime.now().isoformat(),
            }
