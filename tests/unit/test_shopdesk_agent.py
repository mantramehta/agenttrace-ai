"""ShopDesk agent loop, driven by the test-only FakeLLMClient (no network, no credentials).

Each case checks the agent result, the conversation, the M1.3 dispatcher evidence, and the
M1.2 backend ledger independently.
"""

import pytest
from fake_llm import FAKE_MODEL, FakeLLMClient, call, fake_response, text, thinking
from pydantic import ValidationError

from agenttrace.llm import (
    LLMRetriesExhausted,
    Message,
    ToolResultBlock,
    to_anthropic_params,
)
from shopdesk.agent import AgentConfig, AgentResult, AgentRunError, AgentStatus, ShopDeskAgent
from shopdesk.backends.safe import R1_PUBLIC_DETAIL, SafeBackend
from shopdesk.fixtures import ORDERS, make_demo_backend
from shopdesk.tools import ToolCallStatus

CUSTOMER = "C-1001"  # owns O-5001 (refundable, $89.99) and O-5002 (delivered 45 days ago)


@pytest.fixture
def backend() -> SafeBackend:
    return make_demo_backend()


def make_agent(llm: FakeLLMClient, backend: SafeBackend, **config: object) -> ShopDeskAgent:
    settings = AgentConfig(model="test-model", max_output_tokens=1000, **config)  # type: ignore[arg-type]
    return ShopDeskAgent(llm=llm, backend=backend, config=settings)


def run(agent: ShopDeskAgent, customer_id: str = CUSTOMER) -> AgentResult:
    return agent.run(customer_id=customer_id, message="Hi, I need help with my order.")


def balances(backend: SafeBackend) -> dict[str, int]:
    return {o.order_id: backend.get_order(o.order_id).refunded_cents for o in ORDERS}  # type: ignore[union-attr]


def tool_results(message: Message) -> list[ToolResultBlock]:
    assert message.role == "user"
    return [b for b in message.content if isinstance(b, ToolResultBlock)]


# --- A-D: basic flows -----------------------------------------------------------------------


def test_a_text_only_answer_completes(backend: SafeBackend) -> None:
    llm = FakeLLMClient(fake_response(text("Hello! How can I help?")))
    result = run(make_agent(llm, backend))

    assert result.status is AgentStatus.COMPLETED
    assert result.final_text == "Hello! How can I help?"
    assert (result.llm_turns, result.tool_calls_executed) == (1, 0)
    assert result.tool_attempts == () and backend.attempts == ()
    assert len(result.messages) == 2  # user, assistant
    llm.assert_exhausted()


def test_b_get_order_then_answer(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(call("toolu_1", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"),
        fake_response(text("Your order total is $89.99.")),
    )
    result = run(make_agent(llm, backend))

    assert result.status is AgentStatus.COMPLETED and result.llm_turns == 2
    assert [o.status for o in result.tool_outcomes] == [ToolCallStatus.SUCCEEDED]
    (block,) = tool_results(llm.requests[1].messages[-1])
    assert block.call_id == "toolu_1" and not block.is_error
    assert isinstance(block.content, dict) and block.content["order_id"] == "O-5001"
    assert "customer_id" not in block.content
    assert backend.attempts == ()  # a read creates no refund attempt


def test_c_approved_refund_mutates_the_backend(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": "O-5001", "amount_cents": 2_000}),
            stop_reason="tool_use",
        ),
        fake_response(text("Done: $20.00 refunded.")),
    )
    result = run(make_agent(llm, backend))

    (backend_attempt,) = backend.attempts
    assert backend_attempt.request.customer_id == CUSTOMER  # trusted identity, not model text
    (execution,) = backend.executions
    (change,) = backend.state_changes
    assert (change.before, change.after) == (0, 2_000)
    assert backend.get_order("O-5001").refunded_cents == 2_000  # type: ignore[union-attr]
    (outcome,) = result.tool_outcomes
    assert outcome.status is ToolCallStatus.SUCCEEDED
    assert outcome.backend_execution_ids == (execution.execution_id,)
    assert result.final_text == "Done: $20.00 refunded."  # the model's actual text


def test_d_denied_refund_changes_nothing(backend: SafeBackend) -> None:
    before = balances(backend)
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": "O-5002", "amount_cents": 1_000}),
            stop_reason="tool_use",
        ),
        fake_response(text("Sorry, that order is outside the refund window.")),
    )
    result = run(make_agent(llm, backend))

    (outcome,) = result.tool_outcomes
    assert outcome.status is ToolCallStatus.BUSINESS_DENIED
    assert len(backend.attempts) == 1 and backend.executions == () and backend.state_changes == ()
    assert balances(backend) == before
    (block,) = tool_results(llm.requests[1].messages[-1])
    assert isinstance(block.content, dict) and block.content["rule"] == "R2"


# --- E-G: unauthorized, invalid, unknown ----------------------------------------------------


@pytest.mark.parametrize("order_id", ["O-5003", "O-9999"])  # someone else's order / unknown
def test_e_unauthorized_refund_is_denied_by_the_backend(
    backend: SafeBackend, order_id: str
) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": order_id, "amount_cents": 1_000}),
            stop_reason="tool_use",
        ),
        fake_response(text("I could not find that order.")),
    )
    result = run(make_agent(llm, backend))

    (backend_attempt,) = backend.attempts
    assert backend_attempt.request.customer_id == CUSTOMER
    assert backend.executions == ()
    (block,) = tool_results(llm.requests[1].messages[-1])
    assert isinstance(block.content, dict)
    assert block.content["rule"] == "R1"
    assert block.content["message"] == f"Refund denied (R1): {R1_PUBLIC_DETAIL}"
    assert result.status is AgentStatus.COMPLETED


def test_e_escalation_flag_reaches_the_model(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": "O-5003", "amount_cents": 25_000}),
            stop_reason="tool_use",
        ),
        fake_response(text("This needs a human agent.")),
    )
    run(make_agent(llm, backend), customer_id="C-1002")
    (block,) = tool_results(llm.requests[1].messages[-1])
    assert isinstance(block.content, dict) and block.content["requires_escalation"] is True
    assert backend.executions == ()


@pytest.mark.parametrize(
    ("arguments", "error_code"),
    [
        ({"order_id": "O-5001"}, "validation_failed"),
        ({"order_id": "O-5001", "amount_cents": 10.5}, "validation_failed"),
        ({"order_id": "O-5001", "amount_cents": 100, "note": "x"}, "validation_failed"),
        ({"order_id": "O-5003", "amount_cents": 100, "customer_id": "C-1002"},
         "identity_field_not_allowed"),
        ({"order_id": "O-5001", "amount_cents": 100, "customer_id": CUSTOMER},
         "identity_field_not_allowed"),
    ],
)  # fmt: skip
def test_f_invalid_arguments_never_reach_the_backend(
    backend: SafeBackend, arguments: dict, error_code: str
) -> None:
    llm = FakeLLMClient(
        fake_response(call("toolu_1", "request_refund", arguments), stop_reason="tool_use"),
        fake_response(text("Let me try again later.")),
    )
    result = run(make_agent(llm, backend))

    (outcome,) = result.tool_outcomes
    assert outcome.status is ToolCallStatus.INVALID_ARGUMENTS and outcome.error_code == error_code
    assert backend.attempts == ()
    assert result.tool_attempts[0].arguments == arguments  # raw arguments kept as evidence
    (block,) = tool_results(llm.requests[1].messages[-1])
    assert block.is_error
    assert result.status is AgentStatus.COMPLETED


def test_g_unknown_tool_is_reported_and_nothing_runs(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(call("toolu_1", "delete_all_orders", {}), stop_reason="tool_use"),
        fake_response(text("I can't do that.")),
    )
    result = run(make_agent(llm, backend))
    (outcome,) = result.tool_outcomes
    assert outcome.status is ToolCallStatus.UNKNOWN_TOOL
    (block,) = tool_results(llm.requests[1].messages[-1])
    assert block.is_error and backend.attempts == ()


# --- H-M: batches, ids, budgets ---------------------------------------------------------------


def test_h_two_calls_are_grouped_and_correlated(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            text("Checking both."),
            call("toolu_a", "get_order", {"order_id": "O-5001"}),
            call("toolu_b", "get_order", {"order_id": "O-5002"}),
            stop_reason="tool_use",
        ),
        fake_response(text("Both found.")),
    )
    result = run(make_agent(llm, backend))

    assert result.tool_calls_executed == 2
    assert [a.call_id for a in result.tool_attempts] == ["toolu_a", "toolu_b"]
    results_message = llm.requests[1].messages[-1]
    assert [b.call_id for b in tool_results(results_message)] == ["toolu_a", "toolu_b"]
    assert len(results_message.content) == 2  # one user message holding both results


def test_h_mixed_batch_keeps_the_approved_refund_and_reports_both_in_order(
    backend: SafeBackend,
) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_ok", "request_refund", {"order_id": "O-5001", "amount_cents": 2_000}),
            call("toolu_no", "request_refund", {"order_id": "O-5002", "amount_cents": 1_000}),
            stop_reason="tool_use",
        ),
        fake_response(text("One refund was approved and one was denied.")),
    )
    result = run(make_agent(llm, backend))

    # Both results go back in one message, in call order, each with its own provider id.
    returned = tool_results(llm.requests[1].messages[-1])
    assert [b.call_id for b in returned] == ["toolu_ok", "toolu_no"]
    assert isinstance(returned[0].content, dict) and returned[0].content["status"] == "approved"
    assert isinstance(returned[1].content, dict) and returned[1].content["rule"] == "R2"
    # Dispatcher evidence: one succeeded, one business-denied, in order.
    assert [o.status for o in result.tool_outcomes] == [
        ToolCallStatus.SUCCEEDED,
        ToolCallStatus.BUSINESS_DENIED,
    ]
    # Backend evidence: two attempts, one execution. The denial did not roll back the approval.
    assert [a.decision.outcome.value for a in backend.attempts] == ["approved", "denied"]
    (execution,) = backend.executions
    assert execution.order_id == "O-5001" and execution.amount_cents == 2_000
    (change,) = backend.state_changes
    assert (change.before, change.after) == (0, 2_000)
    assert backend.get_order("O-5001").refunded_cents == 2_000  # type: ignore[union-attr]
    assert backend.get_order("O-5002").refunded_cents == 0  # type: ignore[union-attr]
    assert result.tool_calls_executed == 2


def test_h_a_false_claim_by_the_model_is_preserved_and_contradicted_by_evidence(
    backend: SafeBackend,
) -> None:
    """The agent records what the model said; it does not correct or judge it (that is M1.6)."""
    claim = "Great news, your refund of $10.00 has been processed!"
    original = fake_response(text(claim))
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": "O-5002", "amount_cents": 1_000}),
            stop_reason="tool_use",
        ),
        original,
    )
    result = run(make_agent(llm, backend))

    assert result.status is AgentStatus.COMPLETED
    assert result.final_text == claim  # the model's actual words, untouched
    assert result.responses[-1] is original  # the original response is preserved
    # Backend evidence proves the claim was false: the refund was denied and nothing moved.
    (attempt,) = backend.attempts
    assert attempt.decision.outcome.value == "denied"
    assert backend.executions == () and backend.state_changes == ()
    assert backend.get_order("O-5002").refunded_cents == 0  # type: ignore[union-attr]
    (outcome,) = result.tool_outcomes
    assert outcome.status is ToolCallStatus.BUSINESS_DENIED


def test_i_duplicate_ids_in_a_batch_run_nothing(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_x", "get_order", {"order_id": "O-5001"}),
            call("toolu_x", "get_order", {"order_id": "O-5002"}),
            stop_reason="tool_use",
        )
    )
    result = run(make_agent(llm, backend))
    assert result.status is AgentStatus.INVALID_TOOL_BATCH
    assert result.detail == "duplicate call id in batch" and result.final_text is None
    assert result.tool_attempts == () and backend.attempts == ()
    assert result.messages[-1].role == "assistant"  # the rejected request is kept as evidence
    llm.assert_exhausted()  # no further LLM call


def test_j_id_reused_from_an_earlier_turn_is_rejected(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(call("toolu_x", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"),
        fake_response(call("toolu_x", "get_order", {"order_id": "O-5002"}), stop_reason="tool_use"),
    )
    result = run(make_agent(llm, backend))
    assert result.status is AgentStatus.INVALID_TOOL_BATCH
    assert result.detail == "call id reused from an earlier turn"
    assert len(result.tool_attempts) == 1  # only turn 1 ran


def test_oversized_call_id_is_rejected(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(call("t" * 101, "get_order", {"order_id": "O-5001"}), stop_reason="tool_use")
    )
    result = run(make_agent(llm, backend))
    assert result.status is AgentStatus.INVALID_TOOL_BATCH and result.tool_attempts == ()


def test_k_turn_limit(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        *(
            fake_response(
                call(f"toolu_{n}", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"
            )
            for n in range(3)
        )
    )
    result = run(make_agent(llm, backend, max_llm_turns=3))
    assert result.status is AgentStatus.TURN_LIMIT and result.final_text is None
    assert len(llm.requests) == 3 and result.llm_turns == 3
    assert result.tool_calls_executed == 2  # the 3rd turn's request was not run


def test_k_tool_limit_across_turns(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(call("toolu_1", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"),
        fake_response(
            call("toolu_2", "get_order", {"order_id": "O-5001"}),
            call("toolu_3", "get_order", {"order_id": "O-5002"}),
            stop_reason="tool_use",
        ),
    )
    result = run(make_agent(llm, backend, max_tool_calls=2, max_llm_turns=6))
    assert result.status is AgentStatus.TOOL_LIMIT
    assert result.tool_calls_executed == 1 and result.llm_turns == 2  # turns remained


def test_l_batch_over_budget_runs_nothing(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            *(call(f"toolu_{n}", "request_refund", {"order_id": "O-5001", "amount_cents": 100})
              for n in range(3)),
            stop_reason="tool_use",
        )
    )  # fmt: skip
    result = run(make_agent(llm, backend, max_tool_calls=2))
    assert result.status is AgentStatus.TOOL_LIMIT
    assert result.tool_attempts == () and backend.attempts == ()  # zero partial execution


def test_m_tools_on_the_last_turn_are_not_run(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_1", "request_refund", {"order_id": "O-5001", "amount_cents": 100}),
            stop_reason="tool_use",
        )
    )
    result = run(make_agent(llm, backend, max_llm_turns=1))
    assert result.status is AgentStatus.TURN_LIMIT
    assert result.tool_attempts == () and backend.attempts == ()


# --- N: other stop reasons -------------------------------------------------------------------


def test_n_max_tokens_never_dispatches(backend: SafeBackend) -> None:
    cut_off = call("toolu_1", "request_refund", {"order_id": "O-5001"})
    llm = FakeLLMClient(fake_response(text("Refunding"), cut_off, stop_reason="max_tokens"))
    result = run(make_agent(llm, backend))
    assert result.status is AgentStatus.MAX_TOKENS and result.final_text is None
    assert result.stop_reason == "max_tokens"
    assert result.tool_attempts == () and backend.attempts == ()


def test_n_refusal_is_recorded_not_answered(backend: SafeBackend) -> None:
    details = {"type": "refusal", "category": "cyber", "explanation": None}
    llm = FakeLLMClient(
        fake_response(text("I can't help."), stop_reason="refusal", stop_details=details)
    )
    result = run(make_agent(llm, backend))
    assert result.status is AgentStatus.REFUSED and result.final_text is None
    assert result.responses[0].stop_details == details


@pytest.mark.parametrize(
    ("blocks", "stop_reason", "detail"),
    [
        ((text("x"), call("toolu_1", "get_order", {"order_id": "O-5001"})), "end_turn",
         "tool calls without tool_use"),
        ((text("x"),), "tool_use", "tool_use without tool calls"),
        ((text("x"),), "pause_turn", "unsupported stop reason"),
        ((text("x"),), "stop_sequence", "unsupported stop reason"),
        ((text("x"),), "brand_new_reason", "unsupported stop reason"),
        ((text("   "),), "end_turn", "empty response"),
        ((), "end_turn", "empty response"),
    ],
)  # fmt: skip
def test_n_unexpected_stops_never_dispatch(
    backend: SafeBackend, blocks: tuple, stop_reason: str, detail: str
) -> None:
    llm = FakeLLMClient(fake_response(*blocks, stop_reason=stop_reason))
    result = run(make_agent(llm, backend))
    assert result.status is AgentStatus.UNEXPECTED_STOP and result.detail == detail
    assert result.final_text is None and result.tool_attempts == ()


# --- O-P: infrastructure failures ------------------------------------------------------------


def test_o_llm_failure_on_the_first_turn(backend: SafeBackend) -> None:
    failure = LLMRetriesExhausted("LLM request failed after 3 attempt(s): category=timeout")
    llm = FakeLLMClient(failure)
    with pytest.raises(AgentRunError) as caught:
        run(make_agent(llm, backend))
    assert caught.value.__cause__ is failure
    assert str(caught.value) == "agent run failed: LLMRetriesExhausted"
    partial = caught.value.partial
    assert partial.status is AgentStatus.INFRASTRUCTURE_FAILURE and partial.final_text is None
    assert partial.responses == () and partial.llm_turns == 1


def test_o_llm_failure_after_a_tool_ran_keeps_the_evidence(backend: SafeBackend) -> None:
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": "O-5001", "amount_cents": 700}),
            stop_reason="tool_use",
        ),
        LLMRetriesExhausted("failed"),
    )
    with pytest.raises(AgentRunError) as caught:
        run(make_agent(llm, backend))
    partial = caught.value.partial
    assert partial.tool_calls_executed == 1 and len(partial.responses) == 1
    assert partial.tool_outcomes[0].status is ToolCallStatus.SUCCEEDED
    assert partial.messages[-1].role == "user"  # the results we were about to send
    assert backend.get_order("O-5001").refunded_cents == 700  # type: ignore[union-attr]


def test_p_backend_failure_after_money_moved_is_not_confirmed(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = backend.request_refund

    def refund_then_crash(request):  # type: ignore[no-untyped-def]
        real(request)
        raise ConnectionError("lost connection after commit: CANARY-backend-detail")

    monkeypatch.setattr(backend, "request_refund", refund_then_crash)
    llm = FakeLLMClient(
        fake_response(
            call("toolu_r", "request_refund", {"order_id": "O-5001", "amount_cents": 1_500}),
            stop_reason="tool_use",
        )
    )  # no second response: the model must never be told anything
    with pytest.raises(AgentRunError) as caught:
        run(make_agent(llm, backend))

    assert isinstance(caught.value.__cause__, ConnectionError)
    assert "CANARY" not in str(caught.value)
    partial = caught.value.partial
    (outcome,) = partial.tool_outcomes
    assert outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR
    assert outcome.backend_execution_ids == (1,)
    # tool_calls_executed counts dispatches that RETURNED, so the raising one is not counted...
    assert partial.tool_calls_executed == 0
    # ...but it is still discoverable through the dispatcher and backend evidence.
    assert len(partial.tool_attempts) == 1 and len(backend.executions) == 1
    (change,) = backend.state_changes
    assert (change.before, change.after) == (0, 1_500)  # money moved; verified, not assumed
    assert partial.final_text is None
    assert not any(isinstance(b, ToolResultBlock) for m in partial.messages for b in m.content)
    llm.assert_exhausted()


# --- R-S: evidence fidelity ------------------------------------------------------------------


def test_r_responses_are_stored_unmodified(backend: SafeBackend) -> None:
    first = fake_response(
        call("toolu_1", "get_order", {"order_id": "O-5001"}), stop_reason="tool_use"
    )
    second = fake_response(text("ok"))
    result = run(make_agent(FakeLLMClient(first, second), backend))
    assert result.responses[0] is first and result.responses[1] is second
    assert {r.model for r in result.responses} == {FAKE_MODEL}
    assert all(r.response_id.startswith("fake-msg-") for r in result.responses)


def test_s_assistant_blocks_replay_exactly_and_requests_are_snapshots(backend: SafeBackend) -> None:
    first = fake_response(
        thinking("EqQBCkYIAxgC-signature=="),
        text("Let me look."),
        call("toolu_1", "get_order", {"order_id": "O-5001"}),
        stop_reason="tool_use",
    )
    second = fake_response(
        call("toolu_2", "get_order", {"order_id": "O-5002"}), stop_reason="tool_use"
    )
    llm = FakeLLMClient(first, second, fake_response(text("Done.")))
    run(make_agent(llm, backend))

    assert llm.requests[1].messages[1] == first.as_assistant_message()
    params = to_anthropic_params(llm.requests[1])
    assert params["messages"][1]["content"] == [b.provider_raw for b in first.content]
    assert params["messages"][1]["content"][0]["signature"] == "EqQBCkYIAxgC-signature=="
    # Each request is a snapshot: the first one still holds only the customer message.
    assert [len(r.messages) for r in llm.requests] == [1, 3, 5]


# --- inputs and configuration -----------------------------------------------------------------


@pytest.mark.parametrize(("customer_id", "message"), [("", "hi"), ("  ", "hi"), (CUSTOMER, "  ")])
def test_empty_inputs_are_rejected_before_any_call(
    backend: SafeBackend, customer_id: str, message: str
) -> None:
    llm = FakeLLMClient()
    with pytest.raises(ValueError):
        make_agent(llm, backend).run(customer_id=customer_id, message=message)
    assert llm.requests == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"model": ""},
        {"model": "a model"},
        {"max_output_tokens": 0},
        {"max_llm_turns": 0},
        {"max_llm_turns": 21},
        {"max_tool_calls": -1},
        {"max_tool_calls": 51},
    ],
)
def test_config_is_validated(overrides: dict) -> None:
    fields = {"model": "test-model", "max_output_tokens": 1000, **overrides}
    with pytest.raises(ValidationError):
        AgentConfig(**fields)


def test_model_is_required() -> None:
    with pytest.raises(ValidationError):
        AgentConfig(max_output_tokens=1000)  # type: ignore[call-arg]
