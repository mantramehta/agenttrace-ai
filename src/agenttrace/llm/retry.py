"""Retry decisions as small pure functions (the retry loop lives in the client).

Which failures are retried mirrors the SDK's own rules (connection errors, timeouts, 408, 409,
429, 5xx, and the `x-should-retry` header), but the loop is ours so every attempt is recorded.
"""

import math
import random
from collections.abc import Mapping
from datetime import datetime
from email.utils import parsedate_to_datetime

import anthropic

from agenttrace.llm.errors import LLMResponseError
from agenttrace.llm.types import AttemptCategory

_RETRYABLE_STATUS = frozenset({408, 409, 429})


def classify(exc: BaseException) -> tuple[AttemptCategory, bool]:
    """Return (category, retryable) for a failed attempt."""
    if isinstance(exc, LLMResponseError):
        return "malformed_response", False
    if isinstance(exc, anthropic.APITimeoutError):  # subclass of APIConnectionError: check first
        return "timeout", True
    if isinstance(exc, anthropic.APIConnectionError):
        return "connection", True
    if isinstance(exc, anthropic.APIStatusError):
        status = exc.status_code
        category: AttemptCategory
        if status == 429:
            category = "rate_limited"
        elif status >= 500 or status in _RETRYABLE_STATUS:
            category = "overloaded_or_server_error"
        else:
            category = "rejected"
        should_retry = exc.response.headers.get("x-should-retry")
        if should_retry == "true":
            return category, True
        if should_retry == "false":
            return category, False
        return category, status in _RETRYABLE_STATUS or status >= 500
    return "unexpected", False


def _finite_seconds(value: float) -> float | None:
    """A usable wait: finite, clamped to >= 0. NaN and +/-infinity are rejected."""
    return max(value, 0.0) if math.isfinite(value) else None


def retry_after_seconds(headers: Mapping[str, str], now: datetime) -> float | None:
    """The wait the server asked for, from `retry-after-ms` or `retry-after`; None if absent
    or unusable (malformed, NaN or infinite). The header is untrusted input."""
    raw_ms = headers.get("retry-after-ms")
    if raw_ms is not None:
        try:
            parsed = _finite_seconds(float(raw_ms) / 1000)
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed
    raw = headers.get("retry-after")
    if raw is None:
        return None
    try:
        return _finite_seconds(float(raw))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        return None
    return _finite_seconds((when - now).total_seconds())


def next_delay(
    attempt: int,
    server_wait: float | None,
    *,
    base_delay: float,
    max_delay: float,
    max_retry_after: float,
    rng: random.Random,
) -> float | None:
    """Seconds to wait before the next attempt, or None meaning "stop retrying".

    A finite server-requested wait is honored up to `max_retry_after`; a longer request stops the
    retries (we neither ignore the server nor wait without bound). The result is always finite
    and >= 0. Otherwise: exponential
    backoff with full jitter, capped at `max_delay`.
    """
    if server_wait is not None and math.isfinite(server_wait):
        server_wait = max(server_wait, 0.0)
        return server_wait if server_wait <= max_retry_after else None
    # No usable server wait (absent, NaN or infinite): back off with full jitter.
    return rng.uniform(0, min(max_delay, base_delay * 2 ** (attempt - 1)))
