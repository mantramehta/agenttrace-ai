"""The cost meter: budget enforced before every request; unknown usage never becomes $0."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from agenttrace.llm import (
    AttemptRecord,
    LLMError,
    LLMRequest,
    LLMResponse,
    LLMRetriesExhausted,
    Message,
    TextBlock,
    Usage,
)
from agenttrace.llm.metering import (
    CAP,
    DEADLINE,
    FIXED_INPUT_OVERHEAD_TOKENS,
    INPUT_CEILING,
    MODEL_MISMATCH,
    OUTPUT_LIMIT,
    BudgetExhausted,
    CostMeter,
    CostSummary,
    MeteredLLMClient,
    estimate_input_tokens_upper,
    format_cost,
)
from agenttrace.llm.pricing import load_price_table
from agenttrace.tracing import Tracer

MODEL = "claude-haiku-5-5"
PRICE = load_price_table().price_for(MODEL)
WORST_ATTEMPT = Decimal("0.005248")  # (16000 * 0.20 + 4096 * 0.50) / 1e6
KEY = "case--t0"


def make_meter(
    cap: str = "0.25", attempts: int = 3, ceiling: int = 16_000, **kwargs: Any
) -> CostMeter:
    return CostMeter(
        model=MODEL,
        price=PRICE,
        cap_usd=Decimal(cap),
        input_ceiling_tokens=ceiling,
        max_output_tokens=4096,
        max_attempts=attempts,
        **kwargs,
    )


def request(text: str = "hello", *, model: str = MODEL, max_output: int = 4096) -> LLMRequest:
    return LLMRequest(
        model=model,
        max_output_tokens=max_output,
        messages=(Message(role="user", content=(TextBlock(text=text),)),),
    )


def attempt(n: int, outcome: str = "error") -> AttemptRecord:
    ok = outcome == "response"
    return AttemptRecord(
        number=n,
        outcome=outcome,  # type: ignore[arg-type]
        category=None if ok else "overloaded_or_server_error",
        status_code=200 if ok else 500,
        request_id=None,
        duration_ms=1.0,
        decision="done" if ok else "retry",
        usage_reported=ok,
    )


def response(usage: Usage | None, *, attempts: int = 1, n: int = 1) -> LLMResponse:
    records = tuple(attempt(i, "error") for i in range(1, attempts)) + (
        attempt(attempts, "response"),
    )
    return LLMResponse(
        response_id=f"msg_{n}",
        model=MODEL,
        content=(TextBlock(text="ok"),),
        stop_reason="end_turn",
        usage=usage if usage is not None else Usage(),
        request_id="req_1",
        attempts=records,
        usage_scope="single_attempt" if attempts == 1 else "final_attempt_only",
    )


def priced(input_tokens: int = 100, output_tokens: int = 50) -> Usage:
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=0,
        cache_creation_input_tokens=0,
    )


class Inner:
    def __init__(self, *steps: LLMResponse | BaseException) -> None:
        self.steps = list(steps)
        self.calls = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


# --- the numbers -------------------------------------------------------------------------------


def test_the_worst_case_arithmetic_includes_every_retry_attempt() -> None:
    meter = make_meter()
    assert meter.worst_case_attempt_usd == WORST_ATTEMPT
    assert meter.reservation_usd == WORST_ATTEMPT * 3 == Decimal("0.015744")
    assert make_meter(attempts=1).reservation_usd == WORST_ATTEMPT


def test_an_input_ceiling_above_the_long_context_threshold_is_refused() -> None:
    with pytest.raises(ValueError, match="long-context"):
        make_meter(ceiling=100_001)
    with pytest.raises(ValueError):
        make_meter(cap="0")


# --- the gate runs BEFORE the request ----------------------------------------------------------


def test_a_request_that_does_not_fit_the_cap_is_refused_and_never_sent() -> None:
    meter = make_meter(cap="0.01")  # below one reservation (0.015744)
    inner = Inner(response(priced()))
    with pytest.raises(BudgetExhausted) as info:
        MeteredLLMClient(inner, meter, KEY).complete(request())
    assert info.value.reason == CAP and inner.calls == 0
    assert meter.requests_for(KEY) == 0 and meter.summary().requests == 0


def test_a_request_above_the_input_ceiling_is_refused_before_sending() -> None:
    meter = make_meter(cap="5.00")  # money is no object; the ceiling still applies
    inner = Inner(response(priced()))
    with pytest.raises(BudgetExhausted) as info:
        MeteredLLMClient(inner, meter, KEY).complete(request("x" * 20_000))
    assert info.value.reason == INPUT_CEILING and inner.calls == 0


def test_the_input_bound_counts_utf8_bytes_plus_a_fixed_overhead() -> None:
    plain, wide = request("a" * 100), request("é" * 100)  # é is 2 bytes
    assert estimate_input_tokens_upper(wide) - estimate_input_tokens_upper(plain) == 100
    base = len(plain.model_dump_json().encode("utf-8"))
    assert estimate_input_tokens_upper(plain) == base + FIXED_INPUT_OVERHEAD_TOKENS


def test_a_realistic_request_is_far_below_the_ceiling() -> None:
    assert estimate_input_tokens_upper(request("Please refund $20.00 on order O-5001.")) < 2_000


def test_the_wrong_model_or_a_larger_output_limit_is_refused() -> None:
    meter = make_meter()
    assert meter.refusal_reason(request(model="claude-opus-5-5")) == MODEL_MISMATCH
    assert meter.refusal_reason(request(max_output=4097)) == OUTPUT_LIMIT
    assert meter.refusal_reason(request()) is None


def test_retries_are_budgeted_so_more_attempts_means_less_room() -> None:
    assert make_meter(cap="0.01", attempts=1).refusal_reason(request()) is None
    assert make_meter(cap="0.01", attempts=3).refusal_reason(request()) == CAP


def test_further_requests_stop_as_soon_as_the_remaining_budget_is_insufficient() -> None:
    meter = make_meter(cap="0.02")  # one reservation fits; two do not once one is unpriced
    inner = Inner(response(None), response(priced(), n=2))
    client = MeteredLLMClient(inner, meter, KEY)
    client.complete(request())  # allowed: 0 + 0.015744 <= 0.02; usage is missing
    assert meter.committed_usd == WORST_ATTEMPT  # counted at its worst case, not zero
    with pytest.raises(BudgetExhausted) as info:  # 0.005248 + 0.015744 > 0.02
        client.complete(request())
    assert info.value.reason == CAP and inner.calls == 1


def test_a_deadline_stops_requests() -> None:
    now = datetime(2026, 12, 10, tzinfo=UTC)
    meter = make_meter(deadline=now + timedelta(minutes=1), clock=lambda: now)
    assert meter.refusal_reason(request()) is None
    late = make_meter(deadline=now, clock=lambda: now)
    assert late.refusal_reason(request()) == DEADLINE


def test_a_halted_meter_refuses_everything_and_keeps_the_first_reason() -> None:
    meter = make_meter()
    meter.halt("first")
    meter.halt("second")
    assert meter.halted_reason == "first"
    assert meter.refusal_reason(request()) == "meter_halted:first"


# --- accounting --------------------------------------------------------------------------------


def test_a_fully_priced_response_adds_its_exact_cost() -> None:
    meter = make_meter()
    client = MeteredLLMClient(Inner(response(priced(1500, 300))), meter, KEY)
    client.complete(request())
    summary = meter.summary()
    assert summary.known_usd == Decimal("0.0003")  # (1500 * 0.10 + 300 * 0.50) / 1e6
    assert summary.unknown_upper_usd == 0 and summary.complete and summary.responses == 1
    assert summary.upper_bound_usd == summary.known_usd
    assert format_cost(summary) == "cost $0.000300 (provider-reported usage)"


def test_missing_usage_stays_unknown_and_is_counted_at_its_worst_case() -> None:
    meter = make_meter()
    MeteredLLMClient(Inner(response(None)), meter, KEY).complete(request())
    summary = meter.summary()
    assert summary.known_usd == 0 and summary.unknown_upper_usd == WORST_ATTEMPT
    assert not summary.complete and summary.unknown_attempts == 1
    (call,) = summary.calls
    assert call.cost.status == "unknown" and call.cost.usd is None
    line = format_cost(summary)
    assert ">=" in line and "<=" in line and "unknown usage" in line
    assert "provider-reported usage" not in line  # never presented as a clean cost


def test_earlier_failed_attempts_of_a_retried_request_are_unknown_billing() -> None:
    meter = make_meter()
    MeteredLLMClient(Inner(response(priced(), attempts=3)), meter, KEY).complete(request())
    summary = meter.summary()
    assert summary.unknown_attempts == 2 and summary.unknown_upper_usd == WORST_ATTEMPT * 2
    assert summary.known_usd > 0 and not summary.complete
    assert summary.calls[0].usage_scope == "final_attempt_only" and summary.calls[0].attempts == 3


def test_a_failed_request_is_recorded_reraised_and_counted_per_attempt() -> None:
    meter = make_meter()
    error = LLMRetriesExhausted("failed", attempts=(attempt(1), attempt(2), attempt(3)))
    with pytest.raises(LLMRetriesExhausted) as info:
        MeteredLLMClient(Inner(error), meter, KEY).complete(request())
    assert info.value is error  # re-raised unchanged
    summary = meter.summary()
    assert summary.failed_requests == 1 and summary.unknown_attempts == 3
    assert summary.unknown_upper_usd == WORST_ATTEMPT * 3 and not summary.complete
    assert summary.calls[0].outcome == "error"
    assert summary.calls[0].attempt_categories == ("overloaded_or_server_error",) * 3


@pytest.mark.parametrize("exc", [ConnectionError("x"), KeyboardInterrupt(), LLMError("odd")])
def test_an_unexpected_failure_without_history_counts_every_possible_attempt_and_propagates(
    exc: BaseException,
) -> None:
    meter = make_meter()
    with pytest.raises(type(exc)):
        MeteredLLMClient(Inner(exc), meter, KEY).complete(request())
    # the client may have retried before failing: assume max_attempts (3), invent no AttemptRecord
    summary = meter.summary()
    assert summary.unknown_attempts == 3 and meter.requests_for(KEY) == 1
    assert (
        summary.unknown_upper_usd == WORST_ATTEMPT * 3 and summary.calls[0].attempt_categories == ()
    )


def test_a_response_above_the_ceiling_halts_the_meter() -> None:
    meter = make_meter()
    client = MeteredLLMClient(Inner(response(priced(20_000, 10))), meter, KEY)
    client.complete(request())  # real evidence is kept...
    assert meter.halted_reason == "reported_input_above_ceiling"
    with pytest.raises(BudgetExhausted, match="meter_halted"):  # ...but nothing more is sent
        client.complete(request())


def test_a_priced_cost_above_the_worst_case_halts_the_meter() -> None:
    meter = make_meter()
    MeteredLLMClient(Inner(response(priced(100, 20_000))), meter, KEY).complete(request())
    assert meter.halted_reason == "priced_cost_above_worst_case"


def test_the_summary_round_trips_as_json_with_decimal_strings() -> None:
    meter = make_meter()
    MeteredLLMClient(Inner(response(priced())), meter, KEY).complete(request())
    text = meter.summary().model_dump_json()
    assert '"known_usd":"0.000035"' in text
    assert CostSummary.model_validate_json(text) == meter.summary()
    assert "standard service tier" in text


def test_no_request_means_no_cost_line_claiming_zero() -> None:
    assert format_cost(make_meter().summary()) == "cost: no provider request was sent"


def test_the_metered_client_creates_no_spans() -> None:
    tracer = Tracer()
    meter = make_meter()
    with tracer.trace("t") as trace:
        MeteredLLMClient(Inner(response(priced())), meter, KEY).complete(request())
    assert trace.spans == []  # LLM spans come only from the provider client


def test_per_trial_bookkeeping_is_separate() -> None:
    meter = make_meter()
    MeteredLLMClient(Inner(response(priced())), meter, "a--t0").complete(request())
    MeteredLLMClient(Inner(response(priced(), n=2)), meter, "b--t0").complete(request())
    assert meter.requests_for("a--t0") == 1 and len(meter.calls_for("b--t0")) == 1
