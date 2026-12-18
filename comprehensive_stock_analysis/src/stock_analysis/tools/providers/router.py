"""Per-capability provider fallback chains.

Every method tries providers in order and returns the first "capable" result
(:func:`base.is_capable` — non-empty, no ``error`` key), falling through to
the next provider otherwise. ``yfinance`` is always the last resort so every
capability keeps working with zero configuration; FMP/Polygon are only tried
when their API key is set, and are always tried first when available since
they cover more (FMP: 10y statements, transcripts, insider detail, real
estimate revisions; Polygon: unlimited-call quotes/bars).

Provider instances are built fresh per call from current settings rather than
cached at import time — cheap (no persistent connections beyond the shared
``tools._http.SESSION``), and lets a key added mid-process (or changed in
tests) take effect immediately without a restart.
"""

import logging
from typing import Any, Dict, List, Optional

from ...config.settings import settings
from . import base
from .yfinance_provider import YFinanceProvider

_logger = logging.getLogger(__name__)

_ROUTER_CACHE_TTLS: Dict[str, int] = {
    "get_company_news": 1800,
    "get_insider_trades": 21600,
    "get_earnings_surprises": 21600,
    "get_calendar": 21600,
    "get_filing_sections": 43200,
    "get_statements": 43200,
    "get_transcript": 43200,
}


def _fmp() -> Optional[base.ProviderBase]:
    if not settings.fmp_api_key:
        return None
    from .fmp import FMPProvider

    return FMPProvider(settings.fmp_api_key)


def _sec_api() -> Optional[base.ProviderBase]:
    if not settings.sec_api_key:
        return None
    from .sec_api import SecApiProvider

    return SecApiProvider(settings.sec_api_key)


def _finnhub() -> Optional[base.ProviderBase]:
    if not settings.finnhub_api_key:
        return None
    from .finnhub import FinnhubProvider

    return FinnhubProvider(settings.finnhub_api_key)


def _alpha_vantage_news() -> Optional[base.ProviderBase]:
    if not settings.alpha_vantage_api_key:
        return None
    from .news_sentiment import AlphaVantageNewsProvider

    return AlphaVantageNewsProvider(settings.alpha_vantage_api_key)


def _marketaux_news() -> Optional[base.ProviderBase]:
    if not settings.marketaux_api_key:
        return None
    from .news_sentiment import MarketauxNewsProvider

    return MarketauxNewsProvider(settings.marketaux_api_key)


def _polygon() -> Optional[base.ProviderBase]:
    if not settings.polygon_api_key:
        return None
    from .polygon import PolygonProvider

    return PolygonProvider(settings.polygon_api_key)


def _alpaca() -> Optional[base.ProviderBase]:
    if not (settings.alpaca_api_key and settings.alpaca_api_secret):
        return None
    from .alpaca import AlpacaProvider

    return AlpacaProvider(
        settings.alpaca_api_key,
        settings.alpaca_api_secret,
        feed=settings.alpaca_data_feed,
    )


class ProviderRouter:
    def __init__(self) -> None:
        self._yfinance = YFinanceProvider()

    def _price_chain(self) -> List[base.ProviderBase]:
        # Alpaca leads: it is the only source here that reports the previous
        # session's close as a distinct field, so "last close" comes from the
        # data rather than from inferring whether today's bar has settled.
        chain = [p for p in (_alpaca(), _polygon()) if p]
        return chain + [self._yfinance]

    def get_last_close(self, symbol: str) -> Dict[str, Any]:
        """The last settled close, from the first provider that reports one.

        Outside the eight-capability Protocol, like get_batch_quotes: only
        Alpaca distinguishes a completed session from one in progress, so
        callers treat an empty result as "fall back to inferring it" rather
        than as an error.
        """
        for provider in self._price_chain():
            fn = getattr(provider, "get_last_close", None)
            if not fn:
                continue
            try:
                result = fn(symbol)
            except Exception as exc:  # pragma: no cover - defensive
                _logger.warning("%s get_last_close failed: %s", provider.name, exc)
                continue
            if result and not result.get("error"):
                return result
        return {}

    def _fundamentals_chain(self) -> List[base.ProviderBase]:
        fmp = _fmp()
        return ([fmp] if fmp else []) + [self._yfinance]

    def _sentiment_chain(self) -> List[base.ProviderBase]:
        """Analyst trends, earnings surprises, insider sentiment and news.

        Finnhub leads: yfinance carries recommendation trends only patchily and
        FMP's free tier not at all, yet these are the headline inputs to the
        sentiment and fundamental stages.
        """
        finnhub = _finnhub()
        return ([finnhub] if finnhub else []) + self._fundamentals_chain()

    def _news_sentiment_chain(self) -> List[base.ProviderBase]:
        """Sentiment-scored news: Alpha Vantage, then Marketaux.

        Alpha Vantage leads on volume (50 scored articles per call against
        Marketaux's free-tier 3); Marketaux follows because it has a separate
        daily budget, so it still answers once Alpha Vantage's is spent.
        """
        return [p for p in (_alpha_vantage_news(), _marketaux_news()) if p]

    def _filings_chain(self) -> List[base.ProviderBase]:
        """Filing-derived data: sec-api.io first, then the usual fundamentals.

        sec-api.io reads the Form 4s themselves, so it leads for insider
        activity — FMP's insider endpoint is paid-tier (402 on free) and
        yfinance only carries coarse aggregates.
        """
        sec = _sec_api()
        return ([sec] if sec else []) + self._fundamentals_chain()

    def _try(
        self, chain: List[base.ProviderBase], method: str, *args: Any
    ) -> Dict[str, Any]:
        ttl = _ROUTER_CACHE_TTLS.get(method)
        cache_key = ""
        if ttl:
            from ..cache import get_cached, set_cached

            norm_args = [
                a.strip().upper() if (i == 0 and isinstance(a, str)) else a
                for i, a in enumerate(args)
            ]
            cache_key = "|".join(str(a) for a in norm_args)
            cached = get_cached(f"router:{method}", cache_key)
            if isinstance(cached, dict) and base.is_capable(cached):
                return cached
        last: Dict[str, Any] = {}
        for provider in chain:
            fn = getattr(provider, method, None)
            if fn is None:
                continue
            result = fn(*args)
            if base.is_capable(result):
                if ttl and cache_key:
                    set_cached(f"router:{method}", cache_key, result, ttl)
                return result
            last = result or last
        return last

    # ── price/market data (Polygon → yfinance) ────────────────────────────
    def get_quote(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._price_chain(), "get_quote", symbol)

    def get_daily_bars(self, symbol: str, start: str, end: str) -> Dict[str, Any]:
        return self._try(self._price_chain(), "get_daily_bars", symbol, start, end)

    def get_batch_quotes(self, symbols: List[str]) -> Dict[str, Dict[str, Any]]:
        """Polygon-only capability (yfinance has no efficient batch quote
        call) — used by the Phase 3 rule-evaluation poller. Empty when
        Polygon isn't configured; callers must treat that as "skip this
        cycle," not an error."""
        polygon = _polygon()
        if polygon is None:
            return {}
        return polygon.get_batch_quotes(symbols)  # type: ignore[attr-defined]

    # ── fundamentals/depth (FMP → yfinance) ───────────────────────────────
    def get_statements(self, symbol: str, years: int = 10) -> Dict[str, Any]:
        return self._try(self._fundamentals_chain(), "get_statements", symbol, years)

    def get_estimates(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._fundamentals_chain(), "get_estimates", symbol)

    def get_transcript(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._fundamentals_chain(), "get_transcript", symbol)

    def get_insider_trades(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._filings_chain(), "get_insider_trades", symbol)

    def get_filing_sections(self, symbol: str) -> Dict[str, Any]:
        """Business / Risk Factors / MD&A text from the latest 10-K.

        sec-api.io only — the keyless EDGAR path in free_data_collection
        remains the fallback for callers that want scraped sections, so this
        returns {} rather than an error when no key is configured.
        """
        return self._try(self._filings_chain(), "get_filing_sections", symbol)

    def get_calendar(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._fundamentals_chain(), "get_calendar", symbol)

    def get_etf_holdings(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._fundamentals_chain(), "get_etf_holdings", symbol)

    def get_revenue_segments(self, symbol: str) -> Dict[str, Any]:
        """Revenue by product line and geography — FMP-only in practice.

        yfinance sits at the end of the chain as always, but reports this as a
        capability gap, so with no FMP key the caller simply gets {} and the
        report omits the segment section rather than failing.
        """
        return self._try(self._fundamentals_chain(), "get_revenue_segments", symbol)

    # ── analyst/news signals (Finnhub → FMP → yfinance) ───────────────────
    def get_recommendation_trends(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._sentiment_chain(), "get_recommendation_trends", symbol)

    def get_earnings_surprises(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._sentiment_chain(), "get_earnings_surprises", symbol)

    def get_insider_sentiment(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._sentiment_chain(), "get_insider_sentiment", symbol)

    def get_company_news(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._sentiment_chain(), "get_company_news", symbol)

    def get_news_sentiment(self, symbol: str) -> Dict[str, Any]:
        """News with per-ticker sentiment already scored.

        Returns {} when neither key is configured; the keyless RSS headlines in
        free_data_collection remain the fallback, so the sentiment stage still
        has material either way.
        """
        return self._try(self._news_sentiment_chain(), "get_news_sentiment", symbol)

    def get_peers(self, symbol: str) -> Dict[str, Any]:
        """Comparable companies.

        FMP leads because it returns price and market cap with each peer, which
        is what a comparables table needs; Finnhub's bare ticker list is the
        fallback and still beats the qualitative-only comparison the competitor
        stage fell back to before.

        Both are queried and merged rather than taking the first that answers.
        They disagree usefully: for IBM, FMP returns SAP, Salesforce and
        Accenture but also Micron — a memory-chip maker ranked in on size
        alone — while Finnhub returns Cognizant, DXC and Kyndryl, all services
        peers but none of the software names. Either list alone gives a
        lopsided comparables table; the union covers the businesses the company
        actually competes in, and the caller screens it down.
        """
        merged: List[Dict[str, Any]] = []
        seen = {symbol.upper()}
        sources: List[str] = []
        for provider in self._fundamentals_chain() + [_f for _f in [_finnhub()] if _f]:
            result = self._try([provider], "get_peers", symbol)
            for peer in result.get("peers") or []:
                sym = (
                    peer.get("symbol") if isinstance(peer, dict) else str(peer)
                ) or ""
                if sym.upper() in seen:
                    continue
                seen.add(sym.upper())
                merged.append(peer if isinstance(peer, dict) else {"symbol": sym})
            if result.get("peers") and result.get("source"):
                sources.append(str(result["source"]))
        if not merged:
            return {}
        return {"symbol": symbol, "peers": merged, "source": "+".join(sources)}

    def get_shareholder_returns(self, symbol: str) -> Dict[str, Any]:
        return self._try(self._fundamentals_chain(), "get_shareholder_returns", symbol)

    def get_congress_trades(
        self, symbol: Optional[str] = None, limit: int = 200
    ) -> Dict[str, Any]:
        """Congressional disclosures — keyed-provider only ({} when keyless)."""
        return self._try(
            self._fundamentals_chain(), "get_congress_trades", symbol, limit
        )

    # ── introspection (GET /api/providers/status) ─────────────────────────
    def status(self) -> Dict[str, Any]:
        return {
            "fmp": {"configured": bool(settings.fmp_api_key)},
            "polygon": {"configured": bool(settings.polygon_api_key)},
            "alpaca": {
                "configured": bool(
                    settings.alpaca_api_key and settings.alpaca_api_secret
                )
            },
            "sec_api": {"configured": bool(settings.sec_api_key)},
            "finnhub": {"configured": bool(settings.finnhub_api_key)},
            "alpha_vantage": {"configured": bool(settings.alpha_vantage_api_key)},
            "marketaux": {"configured": bool(settings.marketaux_api_key)},
            "yfinance": {"configured": True},  # always available, keyless
        }


ROUTER = ProviderRouter()
