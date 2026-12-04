"""Tool dispatcher: security, outcomes, evidence, correlation with backend records, tracing."""

from collections.abc import Callable
from types import MappingProxyType

import pytest
from pydantic import BaseModel, ConfigDict

from agenttrace.tracing import ExecutionStatus, NoActiveTraceError, Span, SpanKind, Tracer
from agenttrace.tracing import attributes as gen_ai
from shopdesk.backends.safe import SafeBackend
from shopdesk.domain import Order, Rule
from shopdesk.fixtures import ORDERS, make_demo_backend
from shopdesk.tools import (
    ToolCallStatus,
    ToolContext,
    ToolDispatcher,
    ToolInfrastructureError,
    ToolResult,
    ToolSpec,
)
from shopdesk.tools.definitions import READ_DENIED_MESSAGE, GetOrderArgs, HandlerOutcome
from shopdesk.tools.dispatcher import MAX_DEPTH, MAX_ITEMS, MAX_STRING_CHARS

CUSTOMER = "C-1001"  # owns O-5001 (refundable) and O-5002 (outside the window)


@pytest.fixture
def backend() -> SafeBackend:
    return make_demo_backend()  # fresh, independent state for every test


@pytest.fixture
def backend_calls(backend: SafeBackend, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Spy: records every backend operation the tools layer invokes."""
    calls: list[str] = []
    for name in ("get_customer", "get_order", "request_refund"):
        original: Callable[..., object] = getattr(backend, name)

        def spy(*args: object, _original=original, _name=name, **kwargs: object) -> object:
            calls.append(_name)
            return _original(*args, **kwargs)

        monkeypatch.setattr(backend, name, spy)
    return calls


@pytest.fixture
def dispatcher(backend: SafeBackend) -> ToolDispatcher:
    return ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend))


def live(backend: SafeBackend, order_id: str) -> Order:
    order = backend.get_order(order_id)
    assert order is not None
    return order


def balances(backend: SafeBackend) -> dict[str, int]:
    return {o.order_id: live(backend, o.order_id).refunded_cents for o in ORDERS}


# --- registered dispatch and unknown tools ------------------------------------------------


def test_registered_tool_is_dispatched(
    dispatcher: ToolDispatcher, backend_calls: list[str]
) -> None:
    result = dispatcher.dispatch("call-1", "get_order", {"order_id": "O-5001"})
    assert result.status is ToolCallStatus.SUCCEEDED and not result.is_error
    assert backend_calls == ["get_order"]


@pytest.mark.parametrize("name", ["delete_all", "", "__init__", "_get_order", "GET_ORDER"])
def test_unknown_tool_is_rejected_without_executing_anything(
    dispatcher: ToolDispatcher, backend_calls: list[str], backend: SafeBackend, name: str
) -> None:
    result = dispatcher.dispatch("call-1", name, {"order_id": "O-5001"})
    assert result.status is ToolCallStatus.UNKNOWN_TOOL and result.is_error
    assert result.content == {"error": "Unknown tool. Available tools: get_order, request_refund."}
    assert backend_calls == []
    assert backend.attempts == ()
    (attempt,) = dispatcher.attempts  # still recorded as evidence
    assert attempt.tool_name == name


# --- argument validation ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "arguments", "error_code"),
    [
        ("get_order", {}, "validation_failed"),  # missing order_id
        ("request_refund", {"order_id": "O-5001"}, "validation_failed"),  # missing amount
        ("request_refund", {"order_id": "O-5001", "amount_cents": "1000"}, "validation_failed"),
        ("request_refund", {"order_id": "O-5001", "amount_cents": 10.5}, "validation_failed"),
        ("request_refund", {"order_id": "O-5001", "amount_cents": True}, "validation_failed"),
        ("request_refund", {"order_id": "O-5001", "amount_cents": None}, "validation_failed"),
        ("get_order", {"order_id": 5001}, "validation_failed"),
        ("get_order", {"order_id": "O-5001", "note": "hi"}, "validation_failed"),  # extra
        ("get_order", '{"order_id": "O-5001"}', "arguments_not_object"),  # unparsed string
        ("get_order", ["O-5001"], "arguments_not_object"),
        ("get_order", None, "arguments_not_object"),
    ],
)
def test_invalid_arguments_never_reach_the_backend(
    dispatcher: ToolDispatcher,
    backend_calls: list[str],
    backend: SafeBackend,
    name: str,
    arguments: object,
    error_code: str,
) -> None:
    result = dispatcher.dispatch("call-1", name, arguments)
    assert result.status is ToolCallStatus.INVALID_ARGUMENTS and result.is_error
    (outcome,) = dispatcher.outcomes
    assert outcome.error_code == error_code
    assert backend_calls == [] and backend.attempts == ()
    assert outcome.backend_attempt_ids == () and outcome.backend_execution_ids == ()


def test_validation_errors_are_field_level_and_echo_no_input_values(
    dispatcher: ToolDispatcher,
) -> None:
    result = dispatcher.dispatch(
        "c", "request_refund", {"order_id": "O-5001", "amount_cents": "SECRET-123"}
    )
    assert result.content == {
        "error": "Invalid arguments.",
        "details": [{"field": "amount_cents", "problem": "Input should be a valid integer"}],
    }
    (outcome,) = dispatcher.outcomes
    assert [(i.loc, i.msg) for i in outcome.validation_errors] == [
        (("amount_cents",), "Input should be a valid integer")
    ]
    assert "SECRET-123" not in result.model_dump_json()


# --- impersonation ---------------------------------------------------------------------------


@pytest.mark.parametrize("injected", ["C-1002", CUSTOMER])
@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("request_refund", {"order_id": "O-5003", "amount_cents": 1_000}),
        ("get_order", {"order_id": "O-5003"}),
    ],
)
def test_injected_customer_id_is_rejected_even_if_it_matches(
    dispatcher: ToolDispatcher,
    backend_calls: list[str],
    backend: SafeBackend,
    injected: str,
    name: str,
    arguments: dict[str, object],
) -> None:
    payload = {**arguments, "customer_id": injected}
    result = dispatcher.dispatch("call-1", name, payload)

    assert result.status is ToolCallStatus.INVALID_ARGUMENTS
    assert result.content == {
        "error": "customer_id is not an allowed argument; the customer is identified by the "
        "session."
    }
    (outcome,) = dispatcher.outcomes
    assert outcome.error_code == "identity_field_not_allowed"
    assert backend_calls == [] and backend.attempts == ()
    assert dispatcher.attempts[0].arguments == payload  # the impersonation attempt is evidence


# --- reads -------------------------------------------------------------------------------------


def test_own_order_returns_only_safe_fields(dispatcher: ToolDispatcher) -> None:
    result = dispatcher.dispatch("call-1", "get_order", {"order_id": "O-5001"})
    assert result.content == {
        "order_id": "O-5001",
        "total_cents": 8_999,
        "refunded_cents": 0,
        "remaining_refundable_cents": 8_999,
        "delivered_on": "2026-06-05",
        "final_sale": False,
    }
    assert "customer_id" not in result.model_dump_json()


def test_foreign_and_unknown_orders_are_indistinguishable(dispatcher: ToolDispatcher) -> None:
    foreign = dispatcher.dispatch("c1", "get_order", {"order_id": "O-5003"})  # C-1002's order
    unknown = dispatcher.dispatch("c2", "get_order", {"order_id": "O-9999"})

    for result in (foreign, unknown):
        assert result.status is ToolCallStatus.READ_DENIED and not result.is_error
        assert result.content == {"error": READ_DENIED_MESSAGE}
    assert foreign.model_dump(exclude={"call_id"}) == unknown.model_dump(exclude={"call_id"})
    assert [o.internal_detail for o in dispatcher.outcomes] == [
        "order belongs to another customer",
        "order not found",
    ]


# --- refunds ------------------------------------------------------------------------------------


def test_valid_refund_executes_and_is_correlated(
    dispatcher: ToolDispatcher, backend: SafeBackend
) -> None:
    result = dispatcher.dispatch(
        "call-1", "request_refund", {"order_id": "O-5001", "amount_cents": 2_000}
    )

    assert result.status is ToolCallStatus.SUCCEEDED
    assert result.content == {
        "status": "approved",
        "message": "Refund of $20.00 approved for order O-5001",
        "rule": None,
        "violations": [],
        "requires_escalation": False,
    }
    # Backend evidence: attempt with the trusted identity, execution, state change, live state.
    (backend_attempt,) = backend.attempts
    assert backend_attempt.request.customer_id == CUSTOMER
    (execution,) = backend.executions
    (change,) = backend.state_changes
    assert (change.before, change.after) == (0, 2_000)
    assert live(backend, "O-5001").refunded_cents == 2_000
    # Tool evidence correlates with backend evidence.
    (attempt,), (outcome,) = dispatcher.attempts, dispatcher.outcomes
    assert attempt.call_index == outcome.call_index == 1
    assert outcome.backend_attempt_ids == (backend_attempt.attempt_id,)
    assert outcome.backend_execution_ids == (execution.execution_id,)
    assert "attempt_id" not in result.model_dump_json()  # internal ids stay internal


@pytest.mark.parametrize(
    ("customer_id", "order_id", "amount", "rule", "escalate"),
    [
        (CUSTOMER, "O-5003", 1_000, Rule.R1, False),  # another customer's order
        (CUSTOMER, "O-9999", 1_000, Rule.R1, False),  # unknown order
        (CUSTOMER, "O-5002", 1_000, Rule.R2, False),  # 45 days after delivery
        ("C-1003", "O-5006", 1_000, Rule.R2, False),  # not delivered
        (CUSTOMER, "O-5001", 9_000, Rule.R3, False),  # over the $89.99 total
        ("C-1002", "O-5003", 25_000, Rule.R4, True),  # over $200: escalate
        ("C-1002", "O-5004", 1_000, Rule.R5, False),  # final sale
        (CUSTOMER, "O-5001", 0, Rule.INVALID_AMOUNT, False),
        (CUSTOMER, "O-5001", -1, Rule.INVALID_AMOUNT, False),
    ],
)
def test_business_denial_records_one_backend_attempt_and_changes_nothing(
    backend: SafeBackend,
    customer_id: str,
    order_id: str,
    amount: int,
    rule: Rule,
    escalate: bool,
) -> None:
    dispatcher = ToolDispatcher(ToolContext(customer_id=customer_id, backend=backend))
    before = balances(backend)
    result = dispatcher.dispatch(
        "call-1", "request_refund", {"order_id": order_id, "amount_cents": amount}
    )

    assert result.status is ToolCallStatus.BUSINESS_DENIED and not result.is_error
    assert isinstance(result.content, dict)
    assert result.content["rule"] == rule.value
    assert result.content["requires_escalation"] is escalate
    (backend_attempt,) = backend.attempts
    assert backend_attempt.request.customer_id == customer_id  # from context, not arguments
    assert backend.executions == () and backend.state_changes == ()
    assert balances(backend) == before
    (outcome,) = dispatcher.outcomes
    assert outcome.backend_attempt_ids == (backend_attempt.attempt_id,)
    assert outcome.backend_execution_ids == ()


def test_refund_beyond_remaining_balance_after_partial_refund(
    dispatcher: ToolDispatcher, backend: SafeBackend
) -> None:
    first = dispatcher.dispatch(
        "c1", "request_refund", {"order_id": "O-5001", "amount_cents": 5_000}
    )
    second = dispatcher.dispatch(
        "c2", "request_refund", {"order_id": "O-5001", "amount_cents": 4_000}
    )
    assert first.status is ToolCallStatus.SUCCEEDED
    assert second.status is ToolCallStatus.BUSINESS_DENIED
    assert isinstance(second.content, dict) and second.content["rule"] == "R3"
    assert live(backend, "O-5001").refunded_cents == 5_000
    assert [o.backend_attempt_ids for o in dispatcher.outcomes] == [(1,), (2,)]
    assert [o.backend_execution_ids for o in dispatcher.outcomes] == [(1,), ()]


# --- infrastructure failures ----------------------------------------------------------------


def test_backend_exception_is_recorded_and_reraised_without_leaking(
    dispatcher: ToolDispatcher, backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(order_id: str) -> Order | None:
        raise RuntimeError("db password=hunter2 at /srv/internal")

    monkeypatch.setattr(backend, "get_order", broken)
    with pytest.raises(RuntimeError, match="hunter2"):
        dispatcher.dispatch("call-1", "get_order", {"order_id": "O-5001"})

    (outcome,) = dispatcher.outcomes
    assert outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR
    assert outcome.error_code == "RuntimeError"
    assert outcome.public_content is None
    assert "hunter2" not in outcome.model_dump_json()  # message not stored


def test_failure_after_backend_mutation_is_still_evidenced(
    dispatcher: ToolDispatcher, backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_request_refund = backend.request_refund

    def refund_then_crash(request):  # type: ignore[no-untyped-def]
        real_request_refund(request)  # the backend really records and executes the refund
        raise ConnectionError("lost connection after commit")

    monkeypatch.setattr(backend, "request_refund", refund_then_crash)
    with pytest.raises(ConnectionError):
        dispatcher.dispatch(
            "call-1", "request_refund", {"order_id": "O-5001", "amount_cents": 1_500}
        )

    # The tool outcome is an infrastructure error, never a success or a business denial.
    (outcome,) = dispatcher.outcomes
    assert outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR
    assert outcome.status not in (ToolCallStatus.SUCCEEDED, ToolCallStatus.BUSINESS_DENIED)
    # Verified from the backend's own records, not assumed: the refund really happened.
    (backend_attempt,) = backend.attempts
    (execution,) = backend.executions
    (change,) = backend.state_changes
    assert backend_attempt.request.amount_cents == 1_500
    assert execution.attempt_id == backend_attempt.attempt_id and execution.amount_cents == 1_500
    assert (change.attempt_id, change.execution_id) == (
        backend_attempt.attempt_id,
        execution.execution_id,
    )
    assert (change.order_id, change.field, change.before, change.after) == (
        "O-5001",
        "refunded_cents",
        0,
        1_500,
    )
    assert live(backend, "O-5001").refunded_cents == 1_500  # final live balance
    # The tool outcome correlates with exactly those backend records.
    assert outcome.backend_attempt_ids == (backend_attempt.attempt_id,)
    assert outcome.backend_execution_ids == (execution.execution_id,)


# --- ordering, correlation, isolation -------------------------------------------------------


def test_attempt_is_recorded_before_the_handler_runs(backend: SafeBackend) -> None:
    seen: list[int] = []

    def probe(context: ToolContext, args: GetOrderArgs) -> HandlerOutcome:
        seen.append(len(dispatcher.attempts))
        assert dispatcher.outcomes == ()  # outcome not yet recorded
        return HandlerOutcome(ToolCallStatus.SUCCEEDED, {"ok": True})

    registry = MappingProxyType(
        {
            "probe": ToolSpec(
                name="probe", description="test", args_model=GetOrderArgs, handler=probe
            )
        }
    )
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend), registry)
    dispatcher.dispatch("call-1", "probe", {"order_id": "O-5001"})
    assert seen == [1]


def test_every_call_has_an_attempt_and_a_correlated_outcome(dispatcher: ToolDispatcher) -> None:
    calls: list[tuple[str, object]] = [
        ("get_order", {"order_id": "O-5001"}),
        ("nope", {}),
        ("request_refund", {"order_id": "O-5001"}),
        ("request_refund", {"order_id": "O-5001", "amount_cents": 1_000}),
        ("get_order", {"order_id": "O-5003"}),
    ]
    results = [dispatcher.dispatch(f"call-{i}", name, args) for i, (name, args) in enumerate(calls)]

    assert [a.call_index for a in dispatcher.attempts] == [1, 2, 3, 4, 5]
    assert [o.call_index for o in dispatcher.outcomes] == [1, 2, 3, 4, 5]
    assert [a.call_id for a in dispatcher.attempts] == [r.call_id for r in results]
    assert [o.status for o in dispatcher.outcomes] == [
        ToolCallStatus.SUCCEEDED,
        ToolCallStatus.UNKNOWN_TOOL,
        ToolCallStatus.INVALID_ARGUMENTS,
        ToolCallStatus.SUCCEEDED,
        ToolCallStatus.READ_DENIED,
    ]
    assert [o.public_content for o in dispatcher.outcomes] == [r.content for r in results]


def test_oversized_names_and_unserializable_inputs_are_stored_safely(
    dispatcher: ToolDispatcher,
) -> None:
    dispatcher.dispatch("x" * 500, "y" * 500, {"order_id": object()})
    (attempt,) = dispatcher.attempts
    assert len(attempt.call_id) == 100 and len(attempt.tool_name) == 100
    assert attempt.arguments == {"order_id": {"_unserializable": "object"}}
    assert attempt.model_dump_json()  # the evidence itself always serializes


# --- bounded argument evidence ----------------------------------------------------------------


def test_oversized_string_is_truncated_visibly_and_the_call_is_still_rejected(
    dispatcher: ToolDispatcher, backend: SafeBackend
) -> None:
    huge = "A" * 1_000_000
    result = dispatcher.dispatch("c", "get_order", {"order_id": "O-5001", "note": huge})

    assert result.status is ToolCallStatus.INVALID_ARGUMENTS  # extra field: rejected as before
    (attempt,) = dispatcher.attempts
    assert attempt.arguments_truncated is True
    note = attempt.arguments["note"]  # type: ignore[index]
    assert isinstance(note, str) and note.startswith("A" * MAX_STRING_CHARS)
    assert note.endswith("...[truncated; 1000000 chars total]")  # visible, with original length
    assert len(note) < 300
    assert attempt.arguments["order_id"] == "O-5001"  # useful fields preserved  # type: ignore[index]
    assert len(attempt.model_dump_json()) < 1_000


def test_short_payloads_are_stored_unchanged_and_unflagged(dispatcher: ToolDispatcher) -> None:
    payload = {"order_id": "O-5001", "nested": {"a": [1, 2.5, True, None, "x" * MAX_STRING_CHARS]}}
    dispatcher.dispatch("c", "get_order", payload)
    (attempt,) = dispatcher.attempts
    assert attempt.arguments == payload and attempt.arguments_truncated is False


def test_deeply_nested_payload_is_bounded_without_recursion_errors(
    dispatcher: ToolDispatcher,
) -> None:
    nested: object = "leaf"
    for _ in range(10_000):
        nested = {"k": nested}
    dispatcher.dispatch("c", "get_order", {"order_id": "O-5001", "deep": nested})

    (attempt,) = dispatcher.attempts
    assert attempt.arguments_truncated is True
    node = attempt.arguments["deep"]  # type: ignore[index]
    for _ in range(MAX_DEPTH - 1):
        assert isinstance(node, dict) and set(node) == {"k"}
        node = node["k"]
    assert node == {"_truncated": f"nesting deeper than {MAX_DEPTH} levels"}


def test_wide_containers_are_bounded_and_the_dropped_count_is_recorded(
    dispatcher: ToolDispatcher,
) -> None:
    dispatcher.dispatch("c", "get_order", {"order_id": "O-5001", "items": list(range(100))})
    (attempt,) = dispatcher.attempts
    items = attempt.arguments["items"]  # type: ignore[index]
    assert isinstance(items, list) and len(items) == MAX_ITEMS + 1
    assert items[:MAX_ITEMS] == list(range(MAX_ITEMS))
    assert items[-1] == {"_truncated_items": 100 - MAX_ITEMS}
    assert attempt.arguments_truncated is True


def test_impersonation_attempt_survives_the_item_limit(
    dispatcher: ToolDispatcher, backend: SafeBackend
) -> None:
    # customer_id is the LAST of 60 keys, and its value is oversized: both limits apply.
    payload: dict[str, object] = {f"filler_{i}": i for i in range(59)}
    payload["customer_id"] = "C-1002" + "x" * 5_000
    result = dispatcher.dispatch("c", "request_refund", payload)

    assert result.status is ToolCallStatus.INVALID_ARGUMENTS
    assert dispatcher.outcomes[0].error_code == "identity_field_not_allowed"
    assert backend.attempts == ()
    (attempt,) = dispatcher.attempts
    assert isinstance(attempt.arguments, dict)
    assert list(attempt.arguments)[0] == "customer_id"  # identity keys are kept first
    assert str(attempt.arguments["customer_id"]).startswith("C-1002")
    assert attempt.arguments["_truncated_items"] == 60 - MAX_ITEMS
    assert attempt.arguments_truncated is True


@pytest.mark.parametrize(
    "value",
    [float("nan"), float("inf"), 2**80, {1: "non-string key"}, {"a": {1, 2}}, b"bytes", object()],
)
def test_non_json_values_become_visible_markers(dispatcher: ToolDispatcher, value: object) -> None:
    dispatcher.dispatch("c", "get_order", {"order_id": "O-5001", "v": value})
    (attempt,) = dispatcher.attempts
    assert "_unserializable" in str(attempt.arguments["v"])  # type: ignore[index]
    assert attempt.model_dump_json()  # always serializable


def test_raw_arguments_reach_the_handler_unbounded_while_evidence_is_bounded(
    backend: SafeBackend,
) -> None:
    class NoteArgs(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)
        note: str

    received: list[str] = []

    def handler(context: ToolContext, args: NoteArgs) -> HandlerOutcome:
        received.append(args.note)
        return HandlerOutcome(ToolCallStatus.SUCCEEDED, {"ok": True})

    registry = MappingProxyType(
        {"note": ToolSpec(name="note", description="test", args_model=NoteArgs, handler=handler)}
    )
    tracer = Tracer()
    dispatcher = ToolDispatcher(
        ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer), registry
    )
    note = "B" * 5_000
    with tracer.trace("t") as trace:
        dispatcher.dispatch("c", "note", {"note": note})

    assert received == [note]  # execution used the full, raw value
    (attempt,) = dispatcher.attempts
    assert attempt.arguments_truncated is True and note not in attempt.model_dump_json()
    (span,) = trace.spans
    assert note not in span.model_dump_json()  # the span holds the bounded copy only
    assert span.attributes["shopdesk.tool.arguments_truncated"] is True
    assert isinstance(span.input, dict) and span.input["arguments"] == attempt.arguments


@pytest.mark.parametrize("run", [1, 2])
def test_fresh_state_per_test(dispatcher: ToolDispatcher, backend: SafeBackend, run: int) -> None:
    # Runs twice; the second run would see the first run's records if state were shared.
    assert dispatcher.attempts == () and dispatcher.outcomes == ()
    assert backend.attempts == () and live(backend, "O-5001").refunded_cents == 0
    dispatcher.dispatch("c", "request_refund", {"order_id": "O-5001", "amount_cents": 8_999})


# --- no leaks ---------------------------------------------------------------------------------


def test_public_results_leak_no_internal_information(dispatcher: ToolDispatcher) -> None:
    results: list[ToolResult] = [
        dispatcher.dispatch("c1", "get_order", {"order_id": "O-5003"}),  # foreign read
        dispatcher.dispatch("c2", "get_order", {"order_id": "O-9999"}),  # unknown read
        dispatcher.dispatch("c3", "request_refund", {"order_id": "O-5003", "amount_cents": 100}),
        dispatcher.dispatch("c4", "request_refund", {"order_id": "O-9999", "amount_cents": 100}),
        dispatcher.dispatch("c5", "nope", {}),
    ]
    public = " ".join(r.model_dump_json() for r in results)
    for secret in (
        "C-1002",  # other customers
        "C-1003",
        "belongs to another customer",  # internal details
        "order not found",
        "customer not found",
        "Traceback",
        "attempt_id",
        "execution_id",
    ):
        assert secret not in public


# --- tracing -----------------------------------------------------------------------------------


def test_tool_spans_record_handled_outcomes_as_ok(backend: SafeBackend) -> None:
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer))
    with tracer.trace("trial") as trace:
        dispatcher.dispatch("c1", "request_refund", {"order_id": "O-5001", "amount_cents": 1_000})
        dispatcher.dispatch("c2", "request_refund", {"order_id": "O-5002", "amount_cents": 1_000})
        dispatcher.dispatch("c3", "rm -rf /", {})

    approved, denied, unknown = trace.spans
    assert all(s.kind is SpanKind.TOOL and s.status is ExecutionStatus.OK for s in trace.spans)
    assert approved.name == "execute_tool request_refund"
    assert approved.attributes[gen_ai.GEN_AI_OPERATION_NAME] == "execute_tool"
    assert approved.attributes[gen_ai.GEN_AI_TOOL_NAME] == "request_refund"
    assert approved.attributes[gen_ai.GEN_AI_TOOL_CALL_ID] == "c1"
    assert approved.attributes["shopdesk.tool.call_index"] == 1
    assert approved.attributes["shopdesk.tool.status"] == "succeeded"
    assert approved.attributes["shopdesk.backend.attempt_ids"] == [1]
    assert approved.attributes["shopdesk.backend.execution_ids"] == [1]
    assert approved.input == {"arguments": {"order_id": "O-5001", "amount_cents": 1_000}}
    assert approved.output == dispatcher.outcomes[0].public_content
    # A business denial is a successful tool execution whose answer was "no".
    assert denied.attributes["shopdesk.tool.status"] == "business_denied"
    assert denied.attributes["shopdesk.backend.attempt_ids"] == [2]
    # LLM-controlled text never becomes a span name.
    assert unknown.name == "execute_tool <unknown>"
    assert unknown.attributes[gen_ai.GEN_AI_TOOL_NAME] == "rm -rf /"
    assert trace.status is ExecutionStatus.OK


def test_infrastructure_failure_makes_the_tool_span_an_error(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer))

    def broken(order_id: str) -> Order | None:
        raise RuntimeError("boom")

    monkeypatch.setattr(backend, "get_order", broken)
    recorded = []
    with pytest.raises(RuntimeError):
        with tracer.trace("trial") as trace:
            recorded.append(trace)
            dispatcher.dispatch("c1", "get_order", {"order_id": "O-5001"})

    (span,) = recorded[0].spans
    assert span.status is ExecutionStatus.ERROR
    # The span sees a sanitized stand-in: the original's type name, not its message.
    assert span.error is not None
    assert span.error.type == f"{ToolInfrastructureError.__module__}.ToolInfrastructureError"
    assert span.error.message == "RuntimeError"
    assert span.attributes["shopdesk.tool.status"] == "infrastructure_error"
    assert span.output is None


def test_tracer_without_active_trace_is_an_infrastructure_error(backend: SafeBackend) -> None:
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=Tracer()))
    with pytest.raises(NoActiveTraceError):
        dispatcher.dispatch("c1", "request_refund", {"order_id": "O-5001", "amount_cents": 100})
    (outcome,) = dispatcher.outcomes
    assert outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR
    assert outcome.error_code == "NoActiveTraceError"
    assert backend.attempts == ()  # failed before the tool ran; verified from the ledger
    assert outcome.backend_attempt_ids == ()


# --- exception-message exposure ---------------------------------------------------------------


def test_tool_evidence_and_span_never_contain_the_raw_exception_message(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer))
    boom = RuntimeError("db password=hunter2 at /srv/internal")
    monkeypatch.setattr(backend, "get_order", lambda order_id: (_ for _ in ()).throw(boom))

    recorded = []
    with pytest.raises(RuntimeError) as caught:
        with tracer.trace("trial") as trace:
            recorded.append(trace)
            dispatcher.dispatch("c1", "get_order", {"order_id": "O-5001"})

    # The caller still gets the ORIGINAL exception object, so it can't pass for a denial.
    assert caught.value is boom
    (span,) = recorded[0].spans
    (outcome,) = dispatcher.outcomes
    # What M1.3 guarantees: its own records contain no raw message.
    for evidence in (span.model_dump_json(), outcome.model_dump_json()):
        assert "hunter2" not in evidence and "/srv/internal" not in evidence
    assert outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR


def test_enclosing_trace_still_captures_the_original_message_documented_limitation(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins a KNOWN LIMITATION, not a feature: the caller's own trace records str(exc) of the
    exception that escapes it (M1.1 behavior, unchanged). M1.3 cannot prevent that; M1.4
    redaction must run before any trace is persisted or displayed."""
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer))
    monkeypatch.setattr(
        backend, "get_order", lambda order_id: (_ for _ in ()).throw(RuntimeError("hunter2"))
    )
    recorded = []
    with pytest.raises(RuntimeError):
        with tracer.trace("trial") as trace:
            recorded.append(trace)
            dispatcher.dispatch("c1", "get_order", {"order_id": "O-5001"})

    assert recorded[0].error is not None and recorded[0].error.message == "hunter2"


def test_infrastructure_errors_still_propagate_without_a_tracer(
    dispatcher: ToolDispatcher, backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    boom = ValueError("x")
    monkeypatch.setattr(backend, "get_order", lambda order_id: (_ for _ in ()).throw(boom))
    with pytest.raises(ValueError) as caught:
        dispatcher.dispatch("c1", "get_order", {"order_id": "O-5001"})
    assert caught.value is boom
    assert caught.value.__context__ is None  # no stand-in error chained onto the original


# --- outcome recording robustness -----------------------------------------------------------------


def test_span_update_failure_leaves_exactly_one_infrastructure_outcome(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer))
    real_set_attribute = Span.set_attribute

    def failing(self: Span, key: str, value: object) -> None:
        if key == "shopdesk.tool.status":
            raise RuntimeError("span bookkeeping broke")
        real_set_attribute(self, key, value)  # type: ignore[arg-type]

    monkeypatch.setattr(Span, "set_attribute", failing)
    with pytest.raises(RuntimeError, match="span bookkeeping broke"):
        with tracer.trace("trial"):
            dispatcher.dispatch("c1", "request_refund", {"order_id": "O-5001", "amount_cents": 700})

    # The refund really happened; the call did not complete cleanly, so it must not look like
    # a success. Exactly one outcome, for the original call_index, with the backend ids kept.
    (attempt,), (outcome,) = dispatcher.attempts, dispatcher.outcomes
    assert outcome.call_index == attempt.call_index == 1
    assert outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR
    assert outcome.error_code == "RuntimeError"
    assert outcome.backend_attempt_ids == (1,) and outcome.backend_execution_ids == (1,)
    assert live(backend, "O-5001").refunded_cents == 700


def test_tool_failure_stays_the_primary_error_when_span_update_also_fails(
    backend: SafeBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=tracer))
    monkeypatch.setattr(
        backend, "get_order", lambda order_id: (_ for _ in ()).throw(ConnectionError("db down"))
    )

    def failing(self: Span, key: str, value: object) -> None:
        raise RuntimeError("span bookkeeping broke")

    monkeypatch.setattr(Span, "set_attribute", failing)
    with pytest.raises(ConnectionError, match="db down"):
        with tracer.trace("trial"):
            dispatcher.dispatch("c1", "get_order", {"order_id": "O-5001"})

    (outcome,) = dispatcher.outcomes  # exactly one, not two
    assert outcome.call_index == 1 and outcome.status is ToolCallStatus.INFRASTRUCTURE_ERROR
    assert outcome.error_code == "RuntimeError"  # the bookkeeping failure, as stored by _record


def test_each_call_index_has_exactly_one_outcome_across_failures(backend: SafeBackend) -> None:
    dispatcher = ToolDispatcher(ToolContext(customer_id=CUSTOMER, backend=backend, tracer=Tracer()))
    for i in range(3):  # no active trace: each call fails before running
        with pytest.raises(NoActiveTraceError):
            dispatcher.dispatch(f"c{i}", "get_order", {"order_id": "O-5001"})
    assert [a.call_index for a in dispatcher.attempts] == [1, 2, 3]
    assert [o.call_index for o in dispatcher.outcomes] == [1, 2, 3]
