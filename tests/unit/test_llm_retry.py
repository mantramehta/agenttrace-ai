"""Retry decisions as pure functions: classification, server-requested waits, backoff bounds."""

import math
import random
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import anthropic
import httpx2
import pytest

from agenttrace.llm import LLMResponseError
from agenttrace.llm.retry import classify, next_delay, retry_after_seconds

REQUEST = httpx2.Request("POST", "https://mock.anthropic.invalid/v1/messages")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def status_error(code: int, headers: dict[str, str] | None = None) -> anthropic.APIStatusError:
    response = httpx2.Response(code, headers=headers or {}, request=REQUEST)
    return anthropic.APIStatusError("mock", response=response, body=None)


@pytest.mark.parametrize(
    ("code", "category", "retryable"),
    [
        (400, "rejected", False),
        (401, "rejected", False),
        (403, "rejected", False),
        (404, "rejected", False),
        (413, "rejected", False),
        (422, "rejected", False),
        (408, "overloaded_or_server_error", True),
        (409, "overloaded_or_server_error", True),
        (429, "rate_limited", True),
        (500, "overloaded_or_server_error", True),
        (503, "overloaded_or_server_error", True),
        (529, "overloaded_or_server_error", True),
    ],
)
def test_status_classification(code: int, category: str, retryable: bool) -> None:
    assert classify(status_error(code)) == (category, retryable)


def test_should_retry_header_overrides_the_status() -> None:
    assert classify(status_error(400, {"x-should-retry": "true"})) == ("rejected", True)
    assert classify(status_error(500, {"x-should-retry": "false"})) == (
        "overloaded_or_server_error",
        False,
    )


def test_transport_and_other_failures() -> None:
    assert classify(anthropic.APITimeoutError(request=REQUEST)) == ("timeout", True)
    assert classify(anthropic.APIConnectionError(request=REQUEST)) == ("connection", True)
    assert classify(LLMResponseError("bad body")) == ("malformed_response", False)
    assert classify(ValueError("bug")) == ("unexpected", False)


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"retry-after-ms": "1500"}, 1.5),
        ({"retry-after": "2"}, 2.0),
        ({"retry-after": format_datetime(NOW + timedelta(seconds=3), usegmt=True)}, 3.0),
        ({"retry-after": format_datetime(NOW - timedelta(seconds=30), usegmt=True)}, 0.0),
        ({"retry-after": "soon"}, None),
        ({}, None),
    ],
)
def test_retry_after_parsing(headers: dict[str, str], expected: float | None) -> None:
    assert retry_after_seconds(headers, NOW) == expected


def test_server_wait_is_honored_up_to_the_cap() -> None:
    kwargs = {"base_delay": 1.0, "max_delay": 8.0, "max_retry_after": 20.0, "rng": random.Random(1)}
    assert next_delay(1, 2.0, **kwargs) == 2.0  # type: ignore[arg-type]
    assert next_delay(1, 25.0, **kwargs) is None  # type: ignore[arg-type]  # longer than cap: stop


def test_backoff_with_jitter_is_bounded_and_seeded() -> None:
    def delays(seed: int) -> list[float]:
        rng = random.Random(seed)
        return [
            next_delay(n, None, base_delay=1.0, max_delay=8.0, max_retry_after=20.0, rng=rng)  # type: ignore[misc]
            for n in range(1, 7)
        ]

    first = delays(7)
    assert first == delays(7)  # deterministic with a seeded rng
    for n, delay in enumerate(first, start=1):
        assert 0 <= delay <= min(8.0, 2 ** (n - 1))


@pytest.mark.parametrize(
    "value",
    ["nan", "NaN", "inf", "-inf", "Infinity", "-Infinity", "1e999", "-1e999", "", " ", "1,5"],
)
@pytest.mark.parametrize("header", ["retry-after", "retry-after-ms"])
def test_non_finite_or_malformed_retry_after_is_ignored(header: str, value: str) -> None:
    assert retry_after_seconds({header: value}, NOW) is None


def test_negative_retry_after_is_clamped_to_zero() -> None:
    assert retry_after_seconds({"retry-after": "-5"}, NOW) == 0.0
    assert retry_after_seconds({"retry-after-ms": "-5000"}, NOW) == 0.0


def test_unusable_ms_header_falls_back_to_the_seconds_header() -> None:
    assert retry_after_seconds({"retry-after-ms": "nan", "retry-after": "3"}, NOW) == 3.0


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize("attempt", [1, 3, 6])
def test_next_delay_never_returns_a_non_finite_or_negative_wait(bad: float, attempt: int) -> None:
    kwargs = {"base_delay": 1.0, "max_delay": 8.0, "max_retry_after": 20.0}
    delay = next_delay(attempt, bad, rng=random.Random(3), **kwargs)  # type: ignore[arg-type]
    assert delay is not None and math.isfinite(delay) and 0 <= delay <= 8.0  # backoff instead


def test_next_delay_clamps_a_negative_server_wait() -> None:
    kwargs = {"base_delay": 1.0, "max_delay": 8.0, "max_retry_after": 20.0, "rng": random.Random(3)}
    assert next_delay(1, -4.0, **kwargs) == 0.0  # type: ignore[arg-type]
