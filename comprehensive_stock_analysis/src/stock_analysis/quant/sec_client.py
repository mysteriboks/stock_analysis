"""Rate-limited SEC EDGAR HTTP client routed through ``tools._http.SESSION``."""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Optional, Union

import requests

from ..config.settings import settings
from ..tools import _http

_logger = logging.getLogger(__name__)

_DEFAULT_SEC_EMAIL = "contact@example.com"
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

_COMPANY_TICKERS_EXCHANGE_URL = (
    "https://www.sec.gov/files/company_tickers_exchange.json"
)
_SUBMISSIONS_URL_TMPL = "https://data.sec.gov/submissions/CIK{cik10}.json"
_COMPANY_FACTS_URL_TMPL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"

_warned_default_email = False


def normalize_cik(cik: Union[int, str]) -> str:
    """Zero-pad a numeric or string CIK to 10 digits."""
    digits = re.sub(r"\D", "", str(cik).strip())
    if not digits:
        raise ValueError(f"Invalid CIK: {cik!r}")
    if len(digits) > 10:
        raise ValueError(f"CIK exceeds 10 digits: {cik!r}")
    return digits.zfill(10)


class _TokenBucket:
    """Thread-safe spacing limiter enforcing <= rate_per_sec requests."""

    def __init__(
        self,
        rate_per_sec: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if rate_per_sec <= 0:
            raise ValueError("rate_per_sec must be positive")
        self._min_interval = 1.0 / float(rate_per_sec)
        self._clock = clock
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._next_allowed: Optional[float] = None

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            if self._next_allowed is None:
                self._next_allowed = now + self._min_interval
                return
            wait = self._next_allowed - now
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
            self._next_allowed = max(now, self._next_allowed) + self._min_interval


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    if not value:
        return None
    try:
        parsed = float(value.strip())
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


class SecClient:
    """SEC EDGAR client enforcing User-Agent compliance and request pacing."""

    def __init__(
        self,
        rps: Optional[float] = None,
        email: Optional[str] = None,
        app_name: str = "EquityLens",
        timeout: int = 20,
        max_retries: int = 3,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        global _warned_default_email

        resolved_rps = float(settings.sec_rate_limit_rps if rps is None else rps)
        if resolved_rps <= 0 or resolved_rps > 10.0:
            raise ValueError("SEC rate limit must be in (0, 10.0] req/s")

        resolved_email = (settings.sec_edgar_email if email is None else email).strip()
        if not resolved_email or resolved_email == _DEFAULT_SEC_EMAIL:
            if not _warned_default_email:
                _logger.warning(
                    "SEC_EDGAR_EMAIL is not configured (using %r); set a real "
                    "contact email to comply with SEC EDGAR fair-access rules.",
                    resolved_email or _DEFAULT_SEC_EMAIL,
                )
                _warned_default_email = True
            if not resolved_email:
                resolved_email = _DEFAULT_SEC_EMAIL

        self._app_name = app_name.strip() or "EquityLens"
        self._email = resolved_email
        self._timeout = timeout
        self._max_retries = max_retries
        self._sleep = sleep_fn
        self._bucket = _TokenBucket(resolved_rps, clock=clock, sleep_fn=sleep_fn)

    @property
    def user_agent(self) -> str:
        """Compliant SEC EDGAR User-Agent header value."""
        return f"{self._app_name} {self._email}"

    def get(
        self,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> requests.Response:
        """Perform a paced GET through ``tools._http.SESSION`` with 429/5xx retries."""
        req_headers: Dict[str, str] = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate",
        }
        if headers:
            req_headers.update(headers)

        last_resp: Optional[requests.Response] = None
        for attempt in range(self._max_retries + 1):
            self._bucket.acquire()
            resp = _http.SESSION.get(
                url,
                params=params,
                headers=req_headers,
                timeout=self._timeout,
            )
            last_resp = resp
            if resp.status_code not in _RETRYABLE_STATUS_CODES:
                resp.raise_for_status()
                return resp

            if attempt < self._max_retries:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                delay = retry_after if retry_after is not None else 0.5 * (2**attempt)
                self._sleep(delay)

        assert last_resp is not None
        last_resp.raise_for_status()
        return last_resp

    def get_text(self, url: str, *, params: Optional[Dict[str, Any]] = None) -> str:
        """Fetch a URL and return its decoded text body (XML, Atom, HTML)."""
        return self.get(url, params=params).text

    def get_json(self, url: str, *, params: Optional[Dict[str, Any]] = None) -> Any:
        """Fetch a URL and decode its JSON payload."""
        return self.get(url, params=params).json()

    def fetch_company_tickers_exchange(self) -> Dict[str, Any]:
        """Fetch SEC's master ticker/CIK/exchange mapping."""
        payload = self.get_json(_COMPANY_TICKERS_EXCHANGE_URL)
        if not isinstance(payload, dict):
            raise ValueError("Unexpected SEC company_tickers_exchange payload")
        return payload

    def fetch_submissions(self, cik: Union[int, str]) -> Dict[str, Any]:
        """Fetch SEC submissions JSON (SIC, entity metadata, recent filings)."""
        cik10 = normalize_cik(cik)
        payload = self.get_json(_SUBMISSIONS_URL_TMPL.format(cik10=cik10))
        if not isinstance(payload, dict):
            raise ValueError(f"Unexpected SEC submissions payload for {cik10}")
        return payload

    def fetch_company_facts(self, cik: Union[int, str]) -> Dict[str, Any]:
        """Fetch SEC XBRL companyfacts JSON for a single CIK."""
        cik10 = normalize_cik(cik)
        payload = self.get_json(_COMPANY_FACTS_URL_TMPL.format(cik10=cik10))
        if not isinstance(payload, dict):
            raise ValueError(f"Unexpected SEC companyfacts payload for {cik10}")
        return payload
