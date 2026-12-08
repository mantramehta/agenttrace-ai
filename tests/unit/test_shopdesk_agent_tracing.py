"""Trace structure of an agent run: AGENT span around LLM spans (real client only) and TOOL spans.

The real-client test drives the actual `AnthropicClient` over `httpx2.MockTransport` with
hand-written response bodies (synthetic test data on a `.invalid` host; never a model run).
"""

import json
import random

import httpx2
import pytest
from anthropic import DefaultHttpxClient
from fake_llm import FakeLLMClient, call, fake_response, text
from pydantic import SecretStr

from agenttrace.config import AnthropicSettings
from agenttrace.llm import AnthropicClient
from agenttrace.tracing import ExecutionStatus, NoActiveTraceError, SpanKind, Tracer
from agenttrace.tracing import attributes as attr
from shopdesk.agent import AgentConfig, AgentRunError, AgentStatus, ShopDeskAgent
from shopdesk.backends.safe import SafeBackend
from shopdesk.fixtures import make_demo_backend

CUSTOMER = "C-1001"


@pytest.fixture
def backend() -> SafeBackend:
    return make_demo_backend()


def make_agent(llm, backend: SafeBackend, tracer: Tracer | None) -> ShopDeskAgent:  # type: ignore[no-untyped-def]
    config = AgentConfig(model="test-model", max_output_tokens=1000)
    return ShopDeskAgent(llm=llm, backend=backend, config=config, tracer=tracer)


def two_turn_fake() -> FakeLLMClient:
    return FakeLLMClient(
        fake_response(call("toolu_1", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"),
        fake_response(text("Found it.")),
    )


def test_fake_run_has_agent_and_tool_spans_but_no_llm_spans(backend: SafeBackend) -> None:
    tracer = Tracer()
    with tracer.trace("trial") as trace:
        result = make_agent(two_turn_fake(), backend, tracer).run(
            customer_id=CUSTOMER, message="hi"
        )

    agent, tool = trace.spans
    assert agent.kind is SpanKind.AGENT and agent.parent_span_id is None
    assert tool.kind is SpanKind.TOOL and tool.parent_span_id == agent.span_id
    assert not any(s.kind is SpanKind.LLM for s in trace.spans)  # no fabricated provider evidence
    assert agent.status is ExecutionStatus.OK
    assert agent.attributes["shopdesk.customer_id"] == CUSTOMER
    assert agent.attributes["shopdesk.agent.status"] == "completed"
    assert agent.attributes["shopdesk.agent.tool_calls"] == 1
    assert agent.output == {
        "status": "completed",
        "detail": None,
        "final_text": "Found it.",
        "llm_turns": 2,
        "tool_calls": 1,
    }
    assert result.status is AgentStatus.COMPLETED


def test_non_completed_outcomes_are_ok_spans(backend: SafeBackend) -> None:
    tracer = Tracer()
    llm = FakeLLMClient(fake_response(text("No."), stop_reason="refusal"))
    with tracer.trace("trial") as trace:
        make_agent(llm, backend, tracer).run(customer_id=CUSTOMER, message="hi")
    (agent,) = trace.spans
    assert agent.status is ExecutionStatus.OK  # the loop worked; the outcome is data
    assert agent.attributes["shopdesk.agent.status"] == "refused"


def test_infrastructure_failure_marks_agent_span_error_without_raw_text(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    canary = "CANARY-db-password-hunter2"
    monkeypatch.setattr(
        backend, "get_order", lambda order_id: (_ for _ in ()).throw(RuntimeError(canary))
    )
    tracer = Tracer()
    recorded = []
    with pytest.raises(AgentRunError):
        with tracer.trace("trial") as trace:
            recorded.append(trace)
            make_agent(two_turn_fake(), backend, tracer).run(customer_id=CUSTOMER, message="hi")

    trace = recorded[0]
    agent, tool = trace.spans
    assert agent.status is ExecutionStatus.ERROR and tool.status is ExecutionStatus.ERROR
    assert agent.error is not None and agent.error.message == "agent run failed: RuntimeError"
    assert agent.attributes["shopdesk.agent.status"] == "infrastructure_failure"
    assert trace.error is not None and trace.error.message == "agent run failed: RuntimeError"
    assert canary not in trace.model_dump_json()


def test_tracer_without_an_open_trace_fails_before_any_llm_call(backend: SafeBackend) -> None:
    llm = two_turn_fake()
    with pytest.raises(NoActiveTraceError):
        make_agent(llm, backend, Tracer()).run(customer_id=CUSTOMER, message="hi")
    assert llm.requests == []


def test_without_a_tracer_the_result_is_the_same(backend: SafeBackend) -> None:
    result = make_agent(two_turn_fake(), backend, None).run(customer_id=CUSTOMER, message="hi")
    assert result.status is AgentStatus.COMPLETED and result.final_text == "Found it."


# --- the real AnthropicClient, offline -------------------------------------------------------


def _mock_body(content: list[dict], stop_reason: str, n: int) -> dict:
    return {
        "id": f"msg_mock_{n}",
        "type": "message",
        "role": "assistant",
        "model": "mock-responding-model",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10 * n, "output_tokens": n},
    }


def test_real_client_llm_spans_nest_under_the_agent_span(backend: SafeBackend) -> None:
    bodies = [
        _mock_body(
            [{"type": "tool_use", "id": "toolu_mock_1", "name": "get_order",
              "input": {"order_id": "O-5001"}}],
            "tool_use",
            1,
        ),
        _mock_body([{"type": "text", "text": "Your order total is $89.99."}], "end_turn", 2),
    ]  # fmt: skip
    sent: list[dict] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=bodies[len(sent) - 1], headers={"request-id": "req_mock"})

    tracer = Tracer()
    client = AnthropicClient(
        AnthropicSettings(api_key=SecretStr("sk-ant-test-agent-canary-000"),
                          base_url="https://mock.anthropic.invalid"),
        tracer=tracer,
        http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handler)),
        sleep=lambda seconds: None,
        rng=random.Random(1),
    )  # fmt: skip
    with tracer.trace("trial") as trace:
        result = make_agent(client, backend, tracer).run(customer_id=CUSTOMER, message="total?")

    assert [s.kind for s in trace.spans] == [
        SpanKind.AGENT,
        SpanKind.LLM,
        SpanKind.TOOL,
        SpanKind.LLM,
    ]
    agent = trace.spans[0]
    assert all(s.parent_span_id == agent.span_id for s in trace.spans[1:])
    first_llm = trace.spans[1]
    assert first_llm.attributes[attr.GEN_AI_RESPONSE_ID] == "msg_mock_1"
    assert first_llm.attributes[attr.SERVER_ADDRESS] == "mock.anthropic.invalid"
    assert result.final_text == "Your order total is $89.99."
    # The second request replayed the provider's tool_use block and returned the matching result.
    assert sent[1]["messages"][1]["content"] == bodies[0]["content"]
    assert sent[1]["messages"][2]["content"][0]["tool_use_id"] == "toolu_mock_1"
