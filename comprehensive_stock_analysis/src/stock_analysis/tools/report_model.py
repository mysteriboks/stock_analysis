"""One assembled view of a finished run, for whichever renderer wants it.

The HTML report and the PDF previously each reached into `reports/<SYM>/` on
their own and derived their own numbers, which is how a single document came to
quote four different "current prices" and two different analyst counts. This
module reads the artifacts once and resolves every derived figure — price,
upside, valuation range, rating — so both renderers state the same thing by
construction rather than by coincidence.

Reading only. It never fetches, and a missing artifact yields an absent field
rather than an exception: a partial run still has to render.
"""

import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..config.settings import settings

_logger = logging.getLogger(__name__)


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else f


def split_sections(markdown: str) -> List[Tuple[str, str]]:
    """Split a narrative on its ``## `` headings into (title, body) pairs.

    Content before the first heading is dropped: it is invariably a preamble
    the document does not want.
    """
    parts = re.split(r"^##\s+(.+?)\s*$", markdown or "", flags=re.MULTILINE)
    out: List[Tuple[str, str]] = []
    for i in range(1, len(parts) - 1, 2):
        title, body = parts[i].strip(), parts[i + 1].strip()
        if title and body:
            out.append((title, body))
    return out


class ReportModel:
    """Everything a renderer needs about one symbol's finished run."""

    def __init__(self, symbol: str, asset_type: Optional[str] = None) -> None:
        self.symbol = symbol.upper()
        d = Path(settings.report_output_dir) / self.symbol
        self.dir = d
        self.chart = _read_json(d / f"{self.symbol}_chart_data.json")
        self.rec = _read_json(d / f"{self.symbol}_investment_recommendation.json")
        self.narrative = _read_text(d / f"{self.symbol}_comprehensive_report.md")
        self.asset_type = asset_type or self.chart.get("asset_type") or "stock"

    # ── identity ──────────────────────────────────────────────────────────────

    @property
    def company(self) -> Dict[str, Any]:
        return self.chart.get("company") or {}

    @property
    def name(self) -> str:
        return str(self.company.get("name") or self.symbol)

    @property
    def subtitle(self) -> str:
        bits = [
            self.symbol,
            self.company.get("exchange"),
            self.company.get("industry") or self.company.get("sector"),
        ]
        return " · ".join(str(b) for b in bits if b)

    # ── the one price, and everything derived from it ────────────────────────

    @property
    def snapshot(self) -> Dict[str, Any]:
        return self.chart.get("snapshot") or {}

    @property
    def price(self) -> Optional[float]:
        """The run's authoritative price.

        Prefers the snapshot; falls back to key_stats only for reports written
        before snapshots existed, so old artifacts still render.
        """
        return _num(self.snapshot.get("price")) or _num(
            (self.chart.get("key_stats") or {}).get("current_price")
        )

    @property
    def as_of(self) -> str:
        raw = str(self.snapshot.get("as_of") or self.chart.get("data_fetched_at") or "")
        return raw[:16].replace("T", " ")

    @property
    def shares_m(self) -> Optional[float]:
        """The run's one share count (millions), frozen in the snapshot.

        Every per-share figure in the file — cover market cap included — is
        built from this number against the snapshot price, so dividing one by
        the other must return it. None for artifacts predating snapshots.
        """
        return _num(self.snapshot.get("shares_m"))

    @property
    def market_cap(self) -> Optional[float]:
        """The run's one market cap: snapshot math first, key_stats fallback.

        The snapshot value is shares_m × snapshot price by construction.
        key_stats is kept only for artifacts written before the snapshot
        carried it.
        """
        snap_mcap = _num(self.snapshot.get("market_cap"))
        if snap_mcap:
            return snap_mcap
        return _num((self.chart.get("key_stats") or {}).get("market_cap"))

    @property
    def price_label(self) -> str:
        """How the price must be described, in words the reader can trust.

        The fetch timestamp is not the price date. Labelling a settled close
        "as of 2026-08-19 15:42" states the figure is an hour old when it is a
        prior-session close, and mid-session the two genuinely disagree.
        """
        date = str(self.snapshot.get("price_date") or "")[:10]
        basis = str(self.snapshot.get("price_basis") or "").strip()
        if date and basis:
            return f"{basis.capitalize()} {date}"
        if date:
            return f"Close {date}"
        return f"As of {self.as_of}" if self.as_of else ""

    # A house target more than this far from the traded price is a unit, share
    # class or sign error rather than a view: GOOG printed $55.78 against a
    # $341 close and carried a Hold.
    _TARGET_PRICE_BAND = (0.4, 3.0)

    @property
    def target(self) -> Optional[float]:
        """The house target, or None when it cannot be defended.

        Suppressed rather than printed when it is implausible against the
        traded price. A note with no house target and a stated margin-of-safety
        view is publishable; a note asserting a price one-sixth of the tape is
        not, and no amount of surrounding prose repairs it. Withholding is also
        what a reviewer asked for: kill the number, do not swap it for the
        Street's.
        """
        raw = _num(self.rec.get("target_price"))
        price = _num(self.snapshot.get("price")) or _num(
            (self.chart.get("key_stats") or {}).get("current_price")
        )
        if raw is None or not price or price <= 0:
            return raw
        lo, hi = self._TARGET_PRICE_BAND
        if not lo <= raw / price <= hi:
            _logger.warning(
                "%s: target %.2f vs price %.2f is outside the defensible band; "
                "publishing no house target",
                self.symbol,
                raw,
                price,
            )
            return None
        return raw

    @property
    def target_withheld(self) -> bool:
        """Whether a target existed but was suppressed, so the note can say so."""
        return _num(self.rec.get("target_price")) is not None and self.target is None

    @property
    def upside_pct(self) -> Optional[float]:
        p, t = self.price, self.target
        return round((t - p) / p * 100, 1) if p and t else None

    @property
    def stop_loss_display(self) -> Optional[float]:
        """The stop-loss for client documents, or None.

        House rule: a stop with no stated basis (volatility band,
        thesis-break price, risk budget) is omitted from client documents —
        it reads as precision the analysis did not earn. The raw figure stays
        in the JSON for the automation rules engine, which needs a level to
        evaluate stop_loss_hit against. If the advisor ever writes a
        `stop_loss_basis`, this property (and the renderers gating on it)
        publishes the pair together.
        """
        if not str(self.rec.get("stop_loss_basis") or "").strip():
            return None
        return _num(self.rec.get("stop_loss"))

    @property
    def rating(self) -> str:
        return str(self.rec.get("recommendation") or "").strip()

    # ── valuation ─────────────────────────────────────────────────────────────

    @property
    def scenarios(self) -> List[Dict[str, Any]]:
        return [
            s
            for s in (self.chart.get("valuation_scenarios") or [])
            if isinstance(s, dict) and _num(s.get("intrinsic_per_share")) is not None
        ]

    @property
    def valuation_range(self) -> Optional[Tuple[float, float]]:
        vals = [float(s["intrinsic_per_share"]) for s in self.scenarios]
        return (min(vals), max(vals)) if vals else None

    @property
    def target_reconciles(self) -> Optional[bool]:
        """Whether the published target sits inside the modelled range.

        None when there is nothing to compare. The renderer surfaces this
        rather than hiding it — a target outside the range is publishable, but
        only alongside the reason.
        """
        rng, t = self.valuation_range, self.target
        return None if not rng or t is None else rng[0] <= t <= rng[1]

    @property
    def target_bridge_required(self) -> bool:
        """Whether the target needs an explanation the note may not have given.

        True when a published target sits outside the modelled range, lands
        on the consensus mean while the model says something different, or
        disagrees with the exit-multiple cross-check by more than
        _CROSSCHECK_GAP_PCT. All three are publishable — with the bridging
        assumption stated. None is publishable silently, which is what "the
        alignment with Street is a cross-check rather than the basis" amounted
        to when the target was the Street mean to within sixteen cents.
        """
        if self.target is None:
            return False
        rng = self.valuation_range
        if rng and not rng[0] <= self.target <= rng[1]:
            return True
        gap = self.crosscheck_gap_pct
        if gap is not None and abs(gap) > self._CROSSCHECK_GAP_PCT:
            return True
        mean = ((self.chart.get("analyst") or {}).get("price_targets") or {}).get(
            "mean"
        )
        if isinstance(mean, (int, float)) and mean:
            # Within 1% of consensus is an echo, not an independent view.
            if abs(self.target - mean) / mean < 0.01 and rng:
                base = next(
                    (
                        s["intrinsic_per_share"]
                        for s in self.scenarios
                        if str(s.get("scenario", "")).lower() == "base"
                    ),
                    None,
                )
                if base and abs(self.target - base) / base > 0.05:
                    return True
        return False

    # A cross-check this far from the target stops being confirmation and
    # becomes a second view the memo must address (see target_bridge_required).
    _CROSSCHECK_GAP_PCT = 10.0

    @property
    def _base_case_value(self) -> Optional[float]:
        for s in self.scenarios:
            if str(s.get("scenario", "")).lower() == "base":
                return _num(s.get("intrinsic_per_share"))
        return None

    @property
    def matched_dcf_scenario(self) -> Optional[Tuple[str, float]]:
        """Scenario ``(name, value)`` when target equals Bear/Base/Bull DCF (0.5%)."""
        t = self.target
        if not t:
            return None
        for s in self.scenarios:
            val = _num(s.get("intrinsic_per_share"))
            name = str(s.get("scenario") or "").strip()
            if name and val is not None and abs(t - val) / t < 0.005:
                return (name, val)
        return None

    @property
    def target_matches_base_dcf(self) -> bool:
        """True when the published target equals the base-case DCF (within 0.5%)."""
        m = self.matched_dcf_scenario
        return m is not None and m[0].lower() == "base"

    @property
    def crosscheck_value(self) -> Optional[float]:
        """The exit-multiple value derived from the explicit forecast.

        A second method, not a second target: it exists so the reader can see
        whether the forecast underneath the thesis points at the same price.
        """
        return _num((self.chart.get("forecast_valuation") or {}).get("value_per_share"))

    @property
    def crosscheck_gap_pct(self) -> Optional[float]:
        """Signed % gap between cross-check and published target."""
        t, c = self.target, self.crosscheck_value
        if t is None or not c:
            return None
        return round((c - t) / t * 100, 1)

    @property
    def valuation_identity(self) -> Dict[str, Any]:
        """How the published target is derived, as data.

        The house target is the base-case DCF (weight 1.0); the exit-multiple
        value is a cross-check, not a blended component. Stating the weights
        is what makes the target an output of the identity rather than a
        number with prose stapled on.
        """
        return {
            "method": "base-case DCF",
            "target": self.target,
            "base_value": self._base_case_value,
            "weight_base": 1.0,
            "crosscheck_value": self.crosscheck_value,
            "crosscheck_gap_pct": self.crosscheck_gap_pct,
            "crosscheck_method": (
                (self.chart.get("forecast_valuation") or {}).get("method") or ""
            ),
        }

    @property
    def valuation_identity_line(self) -> str:
        """One plain-English line renderers print under the valuation exhibit."""
        t = self.target
        if t is None:
            return ""
        base = self._base_case_value
        matched = self.matched_dcf_scenario
        if matched is not None:
            name, val = matched
            label = name.lower()
            extra = (
                f"; base case ${base:,.2f}"
                if (label != "base" and base is not None)
                else ""
            )
            line = (
                f"Target ${t:,.2f} = {label}-case DCF (${val:,.2f}, weight 1.0{extra})."
            )
        else:
            line = (
                f"Target ${t:,.2f} differs from the base-case DCF "
                f"(${base:,.2f} — see Target reconciliation)."
                if base is not None
                else f"Target ${t:,.2f} (no base-case DCF produced)."
            )
        c = self.crosscheck_value
        gap = self.crosscheck_gap_pct
        if c is not None and gap is not None:
            line += f" Exit-multiple cross-check ${c:,.2f} ({gap:+.1f}%)."
        return line

    def football_field_bands(self) -> List[Tuple[str, float, float]]:
        """Comparable value ranges, widest context first."""
        bands: List[Tuple[str, float, float]] = []
        ks = self.chart.get("key_stats") or {}
        lo52, hi52 = _num(ks.get("low_52w")), _num(ks.get("high_52w"))
        if lo52 and hi52 and hi52 > lo52:
            bands.append(("52-week range", lo52, hi52))
        pt = (self.chart.get("analyst") or {}).get("price_targets") or {}
        plo, phi = _num(pt.get("low")), _num(pt.get("high"))
        if plo and phi and phi > plo:
            bands.append(("Street targets", plo, phi))
        rng = self.valuation_range
        if rng and rng[1] > rng[0]:
            bands.append(("DCF bear–bull", rng[0], rng[1]))
        return bands

    # ── narrative ─────────────────────────────────────────────────────────────

    @property
    def sections(self) -> List[Tuple[str, str]]:
        return split_sections(self._readable_narrative())

    # "with a **$325.0 target price**", "target price of $325.0", "$325.0
    # target price", "target of $325" — including a leading article and
    # markdown emphasis markers on either side of the figure, all consumed in
    # one match so the replacement never leaves an orphaned "**" or "a".
    _TARGET_CLAIM = re.compile(
        r"\b(?:a|an)\s+\**(?:price\s+)?target(?:\s+price)?\s+(?:of\s+)?"
        r"\**\$\s?[\d,]+(?:\.\d+)?\**"
        r"|\**(?:price\s+)?target(?:\s+price)?\s+(?:of\s+)?"
        r"\**\$\s?[\d,]+(?:\.\d+)?\**"
        r"|\b(?:a|an)\s+\**\$\s?[\d,]+(?:\.\d+)?\**\s+(?:price\s+)?"
        r"target(?:\s+price)?\**"
        r"|\**\$\s?[\d,]+(?:\.\d+)?\**\s+(?:price\s+)?target(?:\s+price)?\**",
        re.IGNORECASE,
    )

    @property
    def prose_asserts_a_target(self) -> bool:
        """Whether the narrative names a target the document does not publish.

        The advisor declined to set one — target_price was null, and the cover
        correctly showed no target tile — while the narrative wrote "$325.0
        target price" twice, taken from the consensus median it had printed a
        page earlier. The prose is published unchecked, so a refusal upstream
        does not reach the reader.
        """
        return self.target is None and bool(self._TARGET_CLAIM.search(self.narrative))

    def _readable_narrative(self) -> str:
        """The narrative with a withheld target removed from the prose.

        Suppressing the target tile while the text still says "Target price:
        $55.78" is worse than either alone — page one then contradicts itself
        in consecutive paragraphs. The figure is known exactly, so the edit is
        a literal replacement rather than an attempt to rewrite the sentence.
        """
        text = self.narrative
        # No target published, but the prose names one anyway: strike the claim
        # in one pass, article and emphasis markers included, rather than
        # letting the document contradict its own cover.
        if self.target is None:
            text = self._TARGET_CLAIM.sub("no published price target", text)
        raw = _num(self.rec.get("target_price"))
        if not self.target_withheld or raw is None:
            return text
        for pattern in (
            rf"\$\s*{raw:,.2f}",
            rf"\$\s*{raw:.2f}",
            rf"\$\s*{raw:,.0f}\b",
        ):
            text = re.sub(pattern, "no published target", text)
        return text

    @property
    def summary(self) -> str:
        """The advisor's plain-English summary, else the opening section."""
        s = str(self.rec.get("summary") or "").strip()
        if self.target_withheld:
            raw = _num(self.rec.get("target_price"))
            if raw is not None:
                s = re.sub(rf"\$\s*{raw:,.2f}|\$\s*{raw:.2f}", "no published target", s)
        if s:
            return s
        secs = self.sections
        return secs[0][1] if secs else ""

    def key_stat_tiles(self) -> List[Tuple[str, str]]:
        """The header strip: label/value pairs, already formatted."""
        ks = self.chart.get("key_stats") or {}
        tiles: List[Tuple[str, str]] = []
        if self.rating:
            tiles.append(("Rating", self.rating.upper()))
        if self.target:
            tiles.append(("Target", f"${self.target:,.2f}"))
        if self.price:
            tiles.append(("Price", f"${self.price:,.2f}"))
        if self.upside_pct is not None:
            tiles.append(("Upside", f"{self.upside_pct:+.1f}%"))
        mcap = self.market_cap
        if mcap:
            tiles.append(("Market cap", f"${mcap / 1e9:,.1f}B"))
        pe = _num(ks.get("pe_ratio"))
        if pe:
            # Labelled because it is a market-data TTM multiple, not the ratio
            # a reader gets by dividing the fiscal-year figures in the
            # financials section: Amazon shows 21.0x TTM against 36.3x on
            # FY2025 earnings.
            tiles.append(("P/E (TTM)", f"{pe:,.1f}x"))
        horizon = str(self.rec.get("time_horizon") or "").strip()
        if horizon:
            tiles.append(("Horizon", horizon))
        risk = str(self.rec.get("risk_level") or "").strip()
        if risk:
            tiles.append(("Risk", risk))
        # The appendix defines a confidence scale; nothing printed the value it
        # scores until this tile — the figure existed only in the HTML view's
        # separate raw-reasoning block, so the PDF carried a scale with
        # nothing on it to read against.
        conf = self.rec.get("confidence")
        if isinstance(conf, (int, float)):
            tiles.append(("Confidence", f"{conf * 100:.0f}%"))
        return tiles

    def peers(self) -> List[Dict[str, Any]]:
        return [p for p in (self.chart.get("peers") or []) if isinstance(p, dict)]

    def catalysts(self) -> List[Tuple[str, str]]:
        """Dated events still ahead of the note's own as-of date.

        A calendar is a forward-looking exhibit. yfinance returns the last
        ex-dividend date as readily as the next one, so an IBM note dated
        19 August listed an ex-dividend of 9 August — ten days past — under
        "Calendar", which tells the reader nothing and undermines the rest.
        """
        c = self.chart.get("catalysts") or {}
        labels = [
            ("next_earnings_date", "Next earnings"),
            ("ex_dividend_date", "Ex-dividend"),
            ("dividend_date", "Dividend paid"),
        ]
        cutoff = (self.snapshot.get("price_date") or self.as_of or "")[:10]
        out = []
        for key, label in labels:
            value = str(c.get(key) or "")[:10]
            if value and (not cutoff or value >= cutoff):
                out.append((label, value))
        return out

    @property
    def valuation_method_note(self) -> str:
        """Base-scenario methodology note reconciled with scenario discount rates."""
        if not self.scenarios:
            return ""
        base_s = next(
            (s for s in self.scenarios if str(s.get("scenario", "")).lower() == "base"),
            self.scenarios[0],
        )
        method = str(base_s.get("method") or "").strip()
        if not method:
            return ""
        distinct_waccs = {
            s.get("discount_pct")
            for s in self.scenarios
            if s.get("discount_pct") is not None
        }
        if len(distinct_waccs) > 1 and base_s.get("discount_pct") is not None:
            method = re.sub(
                r",?\s*WACC\s+[0-9.]+%",
                f"; base WACC {float(base_s['discount_pct']):.2f}% "
                "(scenario discount rates shown in table above)",
                method,
            )
        return method

    @staticmethod
    def _fmt_billions(v: Any, absolute: bool = False) -> str:
        n = _num(v)
        if n is None:
            return "—"
        if absolute:
            n = abs(n)
        return f"${n / 1000:,.1f}B"

    @staticmethod
    def _fmt_pct(v: Any, plus: bool = False) -> str:
        n = _num(v)
        if n is None:
            return "—"
        return f"{n:+.1f}%" if plus else f"{n:.1f}%"

    def _sorted_financial_years(
        self,
    ) -> Tuple[List[str], Dict[str, Any], Dict[str, Any]]:
        fin = self.chart.get("financials") or {}
        inc = fin.get("annual_income") or {}
        cf = fin.get("cash_flow") or {}
        years = sorted(set(inc.keys()) | set(cf.keys()))
        return years, inc, cf

    def financial_summary_table(self) -> Tuple[List[str], List[List[str]]]:
        """Annual income statement and cash-flow figures as (headers, rows)."""
        years, inc, cf = self._sorted_financial_years()
        if not years:
            return [], []
        headers = [
            "FY",
            "Rev ($B)",
            "YoY",
            "Gross Mgn",
            "Op Inc ($B)",
            "Op Mgn",
            "Op CF ($B)",
            "CapEx ($B)",
            "FCF ($B)",
        ]
        rows: List[List[str]] = []
        for y in years:
            i_row = inc.get(y) or {}
            c_row = cf.get(y) or {}
            rev = _num(i_row.get("revenue_m"))
            gp = _num(i_row.get("gross_profit_m"))
            op_inc = _num(i_row.get("operating_income_m"))
            gm = (gp / rev * 100.0) if (rev and gp is not None) else None
            om = (op_inc / rev * 100.0) if (rev and op_inc is not None) else None
            rows.append(
                [
                    f"FY{y[:4]}",
                    self._fmt_billions(rev),
                    self._fmt_pct(i_row.get("revenue_yoy_pct"), plus=True),
                    self._fmt_pct(gm),
                    self._fmt_billions(op_inc),
                    self._fmt_pct(om),
                    self._fmt_billions(c_row.get("operating_cf_m")),
                    self._fmt_billions(c_row.get("capex_m"), absolute=True),
                    self._fmt_billions(c_row.get("free_cash_flow_m")),
                ]
            )
        return headers, rows

    def capital_return_table(self) -> Tuple[List[str], List[List[str]]]:
        """Cash generation, reinvestment, buybacks, and dividends as (headers, rows)."""
        years, _, cf = self._sorted_financial_years()
        cf_years = [y for y in years if isinstance(cf.get(y), dict) and cf[y]]
        if not cf_years:
            return [], []
        headers = [
            "FY",
            "Op CF ($B)",
            "CapEx ($B)",
            "FCF ($B)",
            "Buybacks ($B)",
            "Dividends ($B)",
        ]
        rows = [
            [
                f"FY{y[:4]}",
                self._fmt_billions(cf[y].get("operating_cf_m")),
                self._fmt_billions(cf[y].get("capex_m"), absolute=True),
                self._fmt_billions(cf[y].get("free_cash_flow_m")),
                self._fmt_billions(
                    (
                        cf[y].get("buybacks_m")
                        if cf[y].get("buybacks_m") is not None
                        else 0.0
                    ),
                    absolute=True,
                ),
                self._fmt_billions(
                    (
                        cf[y].get("dividends_paid_m")
                        if cf[y].get("dividends_paid_m") is not None
                        else 0.0
                    ),
                    absolute=True,
                ),
            ]
            for y in cf_years
        ]
        return headers, rows

    def positioning_catalysts_table(self) -> Tuple[List[str], List[List[str]]]:
        """Analyst consensus, options/short positioning, and upcoming catalysts."""
        rows: List[List[str]] = []
        analyst = self.chart.get("analyst") or {}
        rc = analyst.get("rating_counts") or {}
        if rc:
            total = sum(
                int(rc.get(k) or 0)
                for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")
            )
            if total > 0:
                rows.append(
                    [
                        "Analyst ratings",
                        f"{total} total — {rc.get('strong_buy', 0)} Strong Buy, "
                        f"{rc.get('buy', 0)} Buy, {rc.get('hold', 0)} Hold, "
                        f"{rc.get('sell', 0)} Sell, "
                        f"{rc.get('strong_sell', 0)} Strong Sell",
                    ]
                )
        pt = analyst.get("price_targets") or {}
        if _num(pt.get("mean")) is not None:
            lo = _num(pt.get("low"))
            med = _num(pt.get("median"))
            hi = _num(pt.get("high"))
            up = _num(pt.get("implied_upside_pct"))
            bits = [f"Mean ${float(pt['mean']):,.2f}"]
            if med is not None:
                bits.append(f"median ${med:,.2f}")
            if lo is not None and hi is not None:
                bits.append(f"range ${lo:,.2f}–${hi:,.2f}")
            if up is not None:
                bits.append(f"({up:+.1f}% vs last close)")
            rows.append(["Street price targets", ", ".join(bits)])

        sent = self.chart.get("sentiment_snapshot") or {}
        if _num(sent.get("put_call_oi_ratio")) is not None:
            rows.append(
                ["Options put/call OI", f"{float(sent['put_call_oi_ratio']):.2f}"]
            )
        if _num(sent.get("short_pct_of_float")) is not None:
            rows.append(
                [
                    "Short interest (% float)",
                    f"{float(sent['short_pct_of_float']):.2f}%",
                ]
            )

        eps_est = _num((self.chart.get("catalysts") or {}).get("earnings_eps_estimate"))
        for label, value in self.catalysts():
            if label == "Next earnings" and eps_est is not None:
                value = f"{value} (est. EPS ${eps_est:.2f})"
            rows.append([label, value])
        return (["Metric", "Value"], rows) if rows else ([], [])

    def dcf_sensitivity_table(self) -> Tuple[List[str], List[List[str]]]:
        """WACC x terminal/growth sensitivity matrix as (headers, rows)."""
        sens = self.chart.get("dcf_sensitivity") or {}
        discounts = sens.get("discount_rates") or []
        growths = sens.get("growth_rates") or []
        values = sens.get("values") or []
        if not discounts or not growths or not values:
            return [], []
        base = sens.get("base") or {}
        base_d = base.get("discount_pct")
        base_g = base.get("growth_pct")
        headers = ["WACC \\ Growth"] + [
            f"{g:.1f}%{' (base)' if g == base_g else ''}" for g in growths
        ]
        rows: List[List[str]] = []
        for d, row_vals in zip(discounts, values):
            cells = [f"{d:.2f}%{' (base)' if d == base_d else ''}"]
            for g, val in zip(growths, row_vals):
                n = _num(val)
                if n is None:
                    cells.append("—")
                elif d == base_d and g == base_g:
                    cells.append(f"${n:,.2f} (base)")
                else:
                    cells.append(f"${n:,.2f}")
            rows.append(cells)
        return headers, rows

    def is_renderable(self) -> bool:
        """Enough to produce a document at all."""
        return bool(self.narrative or self.rec or self.chart)
