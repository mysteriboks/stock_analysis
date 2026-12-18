"""Isolated lightweight LLM helper for NL search and opt-in filing summaries.

Deliberately never imports or touches ``llm_budget``, ``token_meter``, or
``JobManager`` so utility LLM calls cannot interfere with serialized CrewAI
analysis runs.
"""

from __future__ import annotations

import os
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


def resolve_isolated_model(preferred_model: Optional[str] = None) -> str:
    """Pick preferred model -> NL_SEARCH_MODEL (OpenRouter) -> global LLM."""
    chosen: Optional[str] = None
    if preferred_model and preferred_model.strip():
        chosen = preferred_model.strip()
    elif os.environ.get("OPENROUTER_API_KEY") and settings.nl_search_model:
        chosen = settings.nl_search_model.strip()
    if chosen:
        return "openrouter/openrouter/auto" if chosen == "openrouter/auto" else chosen
    provider = (settings.llm_provider or "openai").strip().lower()
    model = (settings.llm_model or "gpt-4o-mini").strip()
    if provider == "openrouter" and model == "openrouter/auto":
        return "openrouter/openrouter/auto"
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
    model: Optional[str] = None,
    max_tokens: int = 800,
) -> str:
    """Execute one temperature-0 JSON completion under the isolated cap."""
    active_limiter = limiter or isolated_limiter
    active_limiter.acquire()

    model_name = resolve_isolated_model(preferred_model=model)
    try:
        import litellm

        resp = litellm.completion(
            model=model_name,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.0,
            max_tokens=int(max_tokens),
            response_format={"type": "json_object"},
        )
        return str(resp.choices[0].message.content or "").strip()
    except ModuleNotFoundError:
        from crewai import LLM

        llm = LLM(model=model_name, temperature=0.0, max_tokens=int(max_tokens))
        return str(
            llm.call(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
            )
            or ""
        ).strip()
