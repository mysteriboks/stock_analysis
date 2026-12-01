"""Isolated lightweight LLM helper for NL search and opt-in filing summaries.

Deliberately never imports or touches ``llm_budget``, ``token_meter``, or
``JobManager`` so utility LLM calls cannot interfere with serialized CrewAI
analysis runs.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Optional

from ..config.settings import settings


class RateLimitExceededError(RuntimeError):
    """Raised when the isolated hourly utility LLM call cap is reached."""


class HourlyCallLimiter:
    """Thread-safe sliding-window rate limiter over the trailing 3600 seconds."""

    def __init__(self, max_calls_per_hour: Optional[int] = None) -> None:
        self._explicit_cap = max_calls_per_hour
        self._lock = threading.Lock()
        self._timestamps: Deque[float] = deque()

    @property
    def cap(self) -> int:
        if self._explicit_cap is not None:
            return int(self._explicit_cap)
        return max(1, int(settings.nl_search_max_calls_per_hour))

    def acquire(self) -> int:
        """Record one call or raise ``RateLimitExceededError`` if over cap."""
        now = time.monotonic()
        cutoff = now - 3600.0
        with self._lock:
            while self._timestamps and self._timestamps[0] < cutoff:
                self._timestamps.popleft()
            if len(self._timestamps) >= self.cap:
                raise RateLimitExceededError(
                    f"Hourly isolated LLM limit reached ({self.cap}/hour). "
                    "Try again later or raise NL_SEARCH_MAX_CALLS_PER_HOUR."
                )
            self._timestamps.append(now)
            return len(self._timestamps)

    def used_last_hour(self) -> int:
        now = time.monotonic()
        cutoff = now - 3600.0
        with self._lock:
            while self._timestamps and self._timestamps[0] < cutoff:
                self._timestamps.popleft()
            return len(self._timestamps)

    def reset(self) -> None:
        with self._lock:
            self._timestamps.clear()


isolated_limiter = HourlyCallLimiter()


def resolve_isolated_model() -> str:
    """Pick ``NL_SEARCH_MODEL`` when OpenRouter is configured, else fallback."""
    if settings.openrouter_api_key and settings.nl_search_model:
        return settings.nl_search_model
    provider = (settings.llm_provider or "openai").strip().lower()
    model = (settings.llm_model or "gpt-4o-mini").strip()
    if "/" in model and model.startswith(f"{provider}/"):
        return model
    if provider == "openai" and "/" not in model:
        return model
    return f"{provider}/{model}"


def isolated_json_completion(
    system_prompt: str,
    user_prompt: str,
    *,
    limiter: Optional[HourlyCallLimiter] = None,
    max_tokens: int = 800,
) -> str:
    """Execute one temperature-0 JSON completion via LiteLLM under the isolated cap."""
    active_limiter = limiter or isolated_limiter
    active_limiter.acquire()

    import litellm

    model_name = resolve_isolated_model()
    kwargs = {
        "model": model_name,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.0,
        "max_tokens": int(max_tokens),
        "response_format": {"type": "json_object"},
    }
    resp = litellm.completion(**kwargs)
    content = resp.choices[0].message.content
    return str(content or "").strip()
