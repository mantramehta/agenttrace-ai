"""Anthropic adapter, fully offline.

The real SDK runs against `httpx2.MockTransport`, which serves hand-written JSON bodies in the
documented Messages format (synthetic test fixtures, never real model output). The base URL is
a `.invalid` host, sleeps and randomness are injected, and no API key from the environment is
used. Nothing here is a real model run.
"""

import json
import math
import random
from collections.abc import Callable
from datetime import UTC, datetime

import httpx2
import pytest
from anthropic import DefaultHttpxClient
from pydantic import SecretStr

from agenttrace.config import AnthropicSettings, LLMConfigurationError
from agenttrace.llm import (
    AnthropicClient,
    LLMRequest,
    LLMRequestRejected,
    LLMResponseError,
    LLMRetriesExhausted,
    Message,
    TextBlock,
    ToolDefinition,
    ToolResultBlock,
    normalize_response,
    to_anthropic_params,
)
from agenttrace.tracing import ExecutionStatus, SpanKind, Tracer
from agenttrace.tracing import attributes as attr
from shopdesk.tools import tool_definitions

CANARY_KEY = "sk-ant-test-CANARY-key-0123456789"
ERROR_BODY_CANARY = "PROVIDER-MESSAGE-CANARY internal detail"
REQUESTED_MODEL = "mock-requested-model"
RESPONDING_MODEL = "mock-responding-model-2026"  # differs from the request on purpose
BASE_URL = "https://mock.anthropic.invalid"

Step = Callable[[httpx2.Request], httpx2.Response]


# --- mock provider -----------------------------------------------------------------------------


def body(content: list[dict], stop_reason: str = "end_turn", usage: dict | None = None, **extra):
    result = {
        "id": "msg_mock_0001",
        "type": "message",
        "role": "assistant",
        "model": RESPONDING_MODEL,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 11, "output_tokens": 7} if usage is None else usage,
    }
    result.update(extra)
    return result


def ok(payload: dict, request_id: str = "req_mock_ok") -> Step:
    return lambda request: httpx2.Response(200, json=payload, headers={"request-id": request_id})


def fail(code: int, headers: dict[str, str] | None = None, error_type: str = "api_error") -> Step:
    payload = {"type": "error", "error": {"type": error_type, "message": ERROR_BODY_CANARY}}
    all_headers = {"request-id": f"req_mock_{code}", **(headers or {})}
    return lambda request: httpx2.Response(code, json=payload, headers=all_headers)


def connect_error(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("mock connection refused", request=request)


def read_timeout(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ReadTimeout("mock read timeout", request=request)


class Provider:
    """Serves steps in order; the last step repeats. Records every HTTP request."""

    def __init__(self, *steps: Step) -> None:
        self.steps = list(steps)
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        return step(request)

    def sent(self, index: int = 0) -> dict:
        return json.loads(self.requests[index].content)


def make_client(provider: Provider, *, tracer: Tracer | None = None, **settings_overrides):
    settings = AnthropicSettings(
        api_key=SecretStr(CANARY_KEY), base_url=BASE_URL, **settings_overrides
    )
    sleeps: list[float] = []
    client = AnthropicClient(
        settings,
        tracer=tracer,
        http_client=DefaultHttpxClient(transport=httpx2.MockTransport(provider)),
        sleep=sleeps.append,  # no real waiting
        rng=random.Random(7),
        clock=lambda: datetime(2026, 12, 7, 12, 0, tzinfo=UTC),
    )
    return client, sleeps


def make_request(**overrides) -> LLMRequest:
    fields = {
        "model": REQUESTED_MODEL,
        "max_output_tokens": 1000,
        "messages": (Message(role="user", content=(TextBlock(text="Refund order O-5001"),)),),
    }
    fields.update(overrides)
    return LLMRequest(**fields)


THINKING = {"type": "thinking", "thinking": "", "signature": "EqQBCkYIAxgCIkD-opaque-signature=="}
MIXED_CONTENT = [
    THINKING,
    {"type": "text", "text": "Let me check."},
    {
        "type": "tool_use",
        "id": "toolu_mock_A",
        "name": "get_order",
        "input": {"order_id": "O-5001"},
    },
    {"type": "text", "text": "And refund it."},
    {
        "type": "tool_use",
        "id": "toolu_mock_B",
        "name": "request_refund",
        "input": {"order_id": "O-5001", "amount_cents": 1000},
    },
]


# --- request translation ------------------------------------------------------------------------


def test_request_parameters_are_explicit_and_minimal() -> None:
    tools = tuple(ToolDefinition.model_validate(d) for d in tool_definitions())
    params = to_anthropic_params(make_request(system="be careful", tools=tools))
    assert params["model"] == REQUESTED_MODEL and params["max_tokens"] == 1000
    assert params["system"] == "be careful"
    assert params["tools"] == tool_definitions()  # M1.3 definitions passed through unchanged
    for absent in (
        "temperature",
        "top_p",
        "top_k",
        "thinking",
        "tool_choice",
        "fallbacks",
        "output_config",
    ):
        assert absent not in params
    assert all("strict" not in tool for tool in params["tools"])
    assert to_anthropic_params(make_request(effort="low"))["output_config"] == {"effort": "low"}


def test_tool_results_serialize_deterministically() -> None:
    result = Message(
        role="user",
        content=(ToolResultBlock(call_id="toolu_1", content={"b": 2, "a": 1}, is_error=True),),
    )
    params = to_anthropic_params(
        make_request(
            messages=(
                make_request().messages[0],
                Message(role="assistant", content=(TextBlock(text="x"),)),
                result,
            )
        )
    )
    assert params["messages"][2]["content"] == [
        {
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "content": '{"a": 1, "b": 2}',
            "is_error": True,
        }
    ]


# --- opaque replay round trip -----------------------------------------------------------------


def test_provider_blocks_replay_exactly_in_order() -> None:
    original = body(MIXED_CONTENT, stop_reason="tool_use")
    response = normalize_response(json.loads(json.dumps(original)), request_id="req_1")

    results = Message(
        role="user",
        content=tuple(
            ToolResultBlock(call_id=call.call_id, content={"ok": True})
            for call in response.tool_calls
        ),
    )
    next_request = make_request(
        messages=(make_request().messages[0], response.as_assistant_message(), results)
    )
    params = to_anthropic_params(next_request)

    assert params["messages"][1] == {"role": "assistant", "content": original["content"]}
    assert params["messages"][1]["content"][0]["signature"] == THINKING["signature"]
    assert [b["tool_use_id"] for b in params["messages"][2]["content"]] == [
        "toolu_mock_A",
        "toolu_mock_B",
    ]


# --- normalization ---------------------------------------------------------------------------


def test_text_response_uses_actual_provider_fields() -> None:
    provider = Provider(ok(body([{"type": "text", "text": "Hello"}]), request_id="req_abc"))
    client, _ = make_client(provider)
    response = client.complete(make_request())

    assert (response.response_id, response.model) == ("msg_mock_0001", RESPONDING_MODEL)
    assert response.model != REQUESTED_MODEL
    assert response.stop_reason == "end_turn" and response.text == "Hello"
    assert response.request_id == "req_abc"
    assert (response.usage.input_tokens, response.usage.output_tokens) == (11, 7)
    assert response.latency_ms is not None and response.latency_ms > 0
    assert response.usage_scope == "single_attempt" and len(response.attempts) == 1
    assert provider.requests[0].headers["authorization"] == f"Bearer {CANARY_KEY}"


def test_mixed_content_order_and_provider_ids_are_preserved() -> None:
    client, _ = make_client(Provider(ok(body(MIXED_CONTENT, stop_reason="tool_use"))))
    response = client.complete(make_request())
    assert [b.type for b in response.content] == [
        "provider",
        "text",
        "tool_call",
        "text",
        "tool_call",
    ]
    assert [(c.call_id, c.name) for c in response.tool_calls] == [
        ("toolu_mock_A", "get_order"),
        ("toolu_mock_B", "request_refund"),
    ]
    assert response.tool_calls[1].arguments == {"order_id": "O-5001", "amount_cents": 1000}


@pytest.mark.parametrize(
    "bad_body",
    [
        {**body([]), "id": None},
        {**body([]), "model": ""},
        {k: v for k, v in body([]).items() if k != "stop_reason"},
        {**body([]), "content": "not a list"},
        body([{"type": "tool_use", "name": "get_order", "input": {}}]),  # no id
        body([{"type": "tool_use", "id": "toolu_1", "name": "", "input": {}}]),  # empty name
        body([{"type": "tool_use", "id": "toolu_1", "name": "get_order", "input": "{}"}]),
        body([{"type": "tool_use", "id": "toolu_1", "name": "get_order", "input": ["x"]}]),
        body([{"type": "server_tool_use", "id": "srvtoolu_1", "name": "web_search", "input": {}}]),
        body([{"type": "text", "text": 5}]),
        body([], usage={"input_tokens": "11"}),
    ],
)
def test_malformed_responses_are_rejected_not_repaired(bad_body: dict) -> None:
    provider = Provider(ok(bad_body))
    client, sleeps = make_client(provider)
    with pytest.raises(LLMResponseError) as caught:
        client.complete(make_request())
    assert len(provider.requests) == 1 and sleeps == []  # never retried
    (attempt,) = caught.value.attempts
    assert (attempt.category, attempt.decision, attempt.usage_reported) == (
        "malformed_response",
        "stop",
        False,
    )


def test_non_json_body_is_rejected() -> None:
    provider = Provider(lambda request: httpx2.Response(200, text="<html>oops</html>"))
    client, _ = make_client(provider)
    with pytest.raises(LLMResponseError):
        client.complete(make_request())


def test_partial_tool_use_keeps_the_actual_stop_reason() -> None:
    content = [{"type": "tool_use", "id": "toolu_1", "name": "request_refund", "input": {}}]
    client, _ = make_client(Provider(ok(body(content, stop_reason="max_tokens"))))
    response = client.complete(make_request())
    # Returned as given; M1.5 must not dispatch tool calls unless stop_reason == "tool_use".
    assert response.stop_reason == "max_tokens"
    assert response.tool_calls[0].arguments == {}


@pytest.mark.parametrize("stop_reason", ["end_turn", "tool_use", "max_tokens", "refusal"])
def test_stop_reasons_are_results_not_errors(stop_reason: str) -> None:
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    extra = {"stop_details": details} if stop_reason == "refusal" else {}
    tracer = Tracer()
    client, _ = make_client(
        Provider(ok(body([{"type": "text", "text": "x"}], stop_reason=stop_reason, **extra))),
        tracer=tracer,
    )
    with tracer.trace("t") as trace:
        response = client.complete(make_request())
    assert response.stop_reason == stop_reason
    assert response.stop_details == (details if stop_reason == "refusal" else None)
    assert trace.spans[0].status is ExecutionStatus.OK


def test_missing_usage_stays_unknown() -> None:
    tracer = Tracer()
    provider = Provider(ok(body([{"type": "text", "text": "x"}], usage={"input_tokens": 5})))
    client, _ = make_client(provider, tracer=tracer)
    with tracer.trace("t") as trace:
        response = client.complete(make_request())
    assert response.usage.input_tokens == 5
    assert response.usage.output_tokens is None  # not 0
    assert response.usage.cache_read_input_tokens is None
    (span,) = trace.spans
    assert span.attributes[attr.GEN_AI_USAGE_INPUT_TOKENS] == 5
    assert attr.GEN_AI_USAGE_OUTPUT_TOKENS not in span.attributes
    assert "agenttrace.usage.cache_read_input_tokens" not in span.attributes


def test_tool_use_response_executes_nothing() -> None:
    client, _ = make_client(Provider(ok(body(MIXED_CONTENT, stop_reason="tool_use"))))
    response = client.complete(make_request())
    assert len(response.tool_calls) == 2  # returned as data; no dispatcher exists in M1.4


def test_output_limit_is_checked_before_any_call() -> None:
    provider = Provider(ok(body([])))
    client, _ = make_client(provider, max_output_tokens_limit=500)
    with pytest.raises(LLMConfigurationError):
        client.complete(make_request(max_output_tokens=501))
    assert provider.requests == []


# --- failures and retries ---------------------------------------------------------------------


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_rejected_requests_are_not_retried(code: int) -> None:
    provider = Provider(fail(code, error_type="authentication_error"))
    client, sleeps = make_client(provider)
    with pytest.raises(LLMRequestRejected) as caught:
        client.complete(make_request())
    assert len(provider.requests) == 1 and sleeps == []
    (attempt,) = caught.value.attempts
    assert (attempt.status_code, attempt.category, attempt.decision) == (code, "rejected", "stop")
    assert attempt.request_id == f"req_mock_{code}"
    assert "provider_error_type=authentication_error" in str(caught.value)


def test_rate_limit_waits_as_asked_then_succeeds() -> None:
    provider = Provider(
        fail(429, {"retry-after": "2"}, "rate_limit_error"),
        ok(body([{"type": "text", "text": "ok"}])),
    )
    client, sleeps = make_client(provider)
    response = client.complete(make_request())
    assert sleeps == [2.0]
    assert [a.outcome for a in response.attempts] == ["error", "response"]
    assert response.attempts[0].wait_ms == 2000.0 and response.attempts[0].decision == "retry"
    assert response.usage_scope == "final_attempt_only"  # earlier attempt's usage is unknown


def test_retry_after_above_the_cap_stops_immediately() -> None:
    provider = Provider(fail(429, {"retry-after": "120"}))
    client, sleeps = make_client(provider)
    with pytest.raises(LLMRetriesExhausted) as caught:
        client.complete(make_request())
    assert len(provider.requests) == 1 and sleeps == []
    assert caught.value.attempts[0].decision == "stop"


def test_should_retry_false_is_respected() -> None:
    provider = Provider(fail(500, {"x-should-retry": "false"}))
    client, _ = make_client(provider)
    with pytest.raises(LLMRetriesExhausted):
        client.complete(make_request())
    assert len(provider.requests) == 1


def test_connection_error_then_timeout_then_success() -> None:
    provider = Provider(connect_error, read_timeout, ok(body([{"type": "text", "text": "ok"}])))
    client, sleeps = make_client(provider)
    response = client.complete(make_request())
    first, second, third = response.attempts
    assert (first.category, second.category, third.outcome) == ("connection", "timeout", "response")
    for failed in (first, second):
        assert (failed.status_code, failed.request_id, failed.usage_reported) == (None, None, False)
    assert len(sleeps) == 2


def test_exhausted_retries_keep_full_evidence_without_a_response() -> None:
    tracer = Tracer()
    provider = Provider(fail(529, error_type="overloaded_error"))
    client, sleeps = make_client(provider, tracer=tracer, max_attempts=4)
    recorded = []
    with pytest.raises(LLMRetriesExhausted) as caught:
        with tracer.trace("t") as trace:
            recorded.append(trace)
            client.complete(make_request())

    assert len(provider.requests) == 4  # exactly max_attempts: the SDK does not retry too
    attempts = caught.value.attempts
    assert [a.decision for a in attempts] == ["retry", "retry", "retry", "stop"]
    assert all(
        a.status_code == 529 and a.category == "overloaded_or_server_error" for a in attempts
    )
    assert all(a.duration_ms >= 0 and not a.usage_reported for a in attempts)
    assert [a.wait_ms for a in attempts[:3]] == [s * 1000 for s in sleeps]
    for n, wait in enumerate(sleeps, start=1):
        assert 0 <= wait <= min(8.0, 2 ** (n - 1))

    (span,) = recorded[0].spans
    assert span.kind is SpanKind.LLM and span.status is ExecutionStatus.ERROR
    assert span.output == {"attempts": [a.model_dump(mode="json") for a in attempts]}
    assert span.attributes["agenttrace.llm.attempt_count"] == 4
    assert span.attributes["agenttrace.llm.attempt_status_codes"] == [529] * 4
    assert span.attributes["agenttrace.llm.final_decision"] == "stop"
    assert attr.GEN_AI_RESPONSE_ID not in span.attributes  # nothing invented
    assert attr.GEN_AI_USAGE_INPUT_TOKENS not in span.attributes


def test_no_provider_message_or_key_leaks_into_errors_or_traces() -> None:
    tracer = Tracer()
    client, _ = make_client(Provider(fail(400, error_type="invalid_request_error")), tracer=tracer)
    recorded = []
    with pytest.raises(LLMRequestRejected) as caught:
        with tracer.trace("t") as trace:
            recorded.append(trace)
            client.complete(make_request())
    rendered = " ".join(
        [str(caught.value), recorded[0].model_dump_json(), repr(caught.value.attempts)]
    )
    assert ERROR_BODY_CANARY not in rendered
    assert CANARY_KEY not in rendered
    assert recorded[0].spans[0].error is not None
    assert "invalid_request_error" in recorded[0].spans[0].error.message  # safe type only


# --- tracing ---------------------------------------------------------------------------------


def test_llm_span_nests_under_the_agent_span_with_real_metadata() -> None:
    tracer = Tracer()
    client, _ = make_client(
        Provider(ok(body(MIXED_CONTENT, stop_reason="tool_use"))), tracer=tracer
    )
    with tracer.trace("t") as trace:
        with tracer.span("agent.run", SpanKind.AGENT) as agent_span:
            client.complete(make_request())
    _, llm = trace.spans
    assert llm.kind is SpanKind.LLM and llm.parent_span_id == agent_span.span_id
    assert llm.name == f"chat {REQUESTED_MODEL}"
    assert llm.attributes[attr.GEN_AI_REQUEST_MODEL] == REQUESTED_MODEL
    assert llm.attributes[attr.GEN_AI_RESPONSE_MODEL] == RESPONDING_MODEL
    assert llm.attributes[attr.GEN_AI_RESPONSE_ID] == "msg_mock_0001"
    assert llm.attributes[attr.GEN_AI_RESPONSE_FINISH_REASONS] == ["tool_use"]
    assert llm.attributes[attr.SERVER_ADDRESS] == "mock.anthropic.invalid"  # visibly a mock
    assert CANARY_KEY not in llm.model_dump_json()


def test_without_a_tracer_behavior_is_the_same() -> None:
    client, _ = make_client(Provider(ok(body([{"type": "text", "text": "ok"}]))))
    assert client.complete(make_request()).text == "ok"


# --- untrusted response headers --------------------------------------------------------------

REQUEST_ID_CANARY = "REQID-CANARY-secret-token-9f8e7d"


def rejected_with_request_id(request_id: str):
    payload = {"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}
    return lambda request: httpx2.Response(400, json=payload, headers={"request-id": request_id})


def test_normal_provider_request_ids_are_kept() -> None:
    tracer = Tracer()
    client, _ = make_client(
        Provider(rejected_with_request_id("req_011CSHoEeqs5C35K2UUqR7Fy")), tracer=tracer
    )
    with pytest.raises(LLMRequestRejected) as caught:
        with tracer.trace("t"):
            client.complete(make_request())
    assert caught.value.attempts[0].request_id == "req_011CSHoEeqs5C35K2UUqR7Fy"
    assert "request_id=req_011CSHoEeqs5C35K2UUqR7Fy" in str(caught.value)


@pytest.mark.parametrize(
    "bad_id",
    [
        "req_" + "A" * 5000,  # oversized
        "req_" + "A" * 65,  # just over the bound
        f"req_1 {REQUEST_ID_CANARY}",  # space
        f"req_1;password={REQUEST_ID_CANARY}",  # punctuation / secret-looking payload
        f"req_1/../{REQUEST_ID_CANARY}",  # path-like
        "",
    ],
)
def test_malformed_or_oversized_request_ids_never_reach_messages_or_traces(bad_id: str) -> None:
    tracer = Tracer()
    client, _ = make_client(Provider(rejected_with_request_id(bad_id)), tracer=tracer)
    recorded = []
    with pytest.raises(LLMRequestRejected) as caught:
        with tracer.trace("t") as trace:
            recorded.append(trace)
            client.complete(make_request())

    (attempt,) = caught.value.attempts
    assert attempt.request_id is None  # not echoed, and not fabricated
    assert "request_id=None" in str(caught.value)
    (span,) = recorded[0].spans
    assert span.error is not None and recorded[0].error is not None
    rendered = " ".join(
        [
            str(caught.value),
            repr(caught.value.attempts),
            span.model_dump_json(),
            recorded[0].model_dump_json(),
            span.error.model_dump_json(),
            recorded[0].error.model_dump_json(),
        ]
    )
    assert REQUEST_ID_CANARY not in rendered
    assert "A" * 65 not in rendered


def test_malformed_request_id_on_a_successful_response_is_dropped() -> None:
    tracer = Tracer()
    provider = Provider(
        ok(body([{"type": "text", "text": "x"}]), request_id=f"bad id {REQUEST_ID_CANARY}")
    )
    client, _ = make_client(provider, tracer=tracer)
    with tracer.trace("t") as trace:
        response = client.complete(make_request())
    assert response.request_id is None and response.attempts[0].request_id is None
    assert "agenttrace.llm.request_id" not in trace.spans[0].attributes
    assert REQUEST_ID_CANARY not in trace.model_dump_json()


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "1e999", "soon"])
def test_non_finite_retry_after_from_the_server_means_ordinary_backoff(value: str) -> None:
    provider = Provider(
        fail(429, {"retry-after": value}), ok(body([{"type": "text", "text": "ok"}]))
    )
    client, sleeps = make_client(provider)
    response = client.complete(make_request())
    assert response.text == "ok" and len(provider.requests) == 2
    (wait,) = sleeps
    assert math.isfinite(wait) and 0 <= wait <= 1.0  # first backoff step: base_delay 1.0
