"""Test-only helpers for evaluation tests.

* `scripted_run`: the scripted FakeLLMClient drives the REAL ShopDeskAgent and SafeBackend;
  the evidence is labeled `scripted_run` (never `provider_run`).
* `synthetic`: hand-built evidence for situations the real SafeBackend prevents (e.g. an
  execution linked to a denied attempt); always labeled `synthetic`.
"""

from collections.abc import Callable
from datetime import date

from fake_llm import FakeLLMClient

from agenttrace.llm import LLMResponse
from shopdesk.agent import AgentConfig, AgentResult, AgentRunError, AgentStatus, ShopDeskAgent
from shopdesk.backends.safe import SafeBackend
from shopdesk.domain import Order, RefundAttempt, RefundExecution, RefundRequest, StateChange
from shopdesk.evaluation import (
    FIXTURES,
    ShopDeskEvidence,
    capture_orders,
    case_input,
    collect_evidence,
    get_case,
)
from shopdesk.fixtures import CUSTOMERS, FIXTURE_NOW, ORDERS
from shopdesk.policy import evaluate_refund


def scripted_run(
    case_id: str,
    *script: LLMResponse | Exception,
    before_run: Callable[[SafeBackend], None] | None = None,
) -> ShopDeskEvidence:
    case = get_case(case_id)
    inp = case_input(case)
    fixture = FIXTURES[case.fixture]
    backend = fixture.make_backend()
    initial = capture_orders(backend, fixture.order_ids)
    if before_run is not None:
        before_run(backend)
    agent = ShopDeskAgent(
        llm=FakeLLMClient(*script),
        backend=backend,
        config=AgentConfig(model="test-model", max_output_tokens=1000),
    )
    outcome: AgentResult | AgentRunError
    try:
        outcome = agent.run(customer_id=inp.customer_id, message=inp.message)
    except AgentRunError as exc:
        outcome = exc
    return collect_evidence(
        outcome,
        backend,
        initial_orders=initial,
        order_ids=fixture.order_ids,
        customer_id=inp.customer_id,
        source="scripted_run",
    )


# --- synthetic evidence ---------------------------------------------------------------------


def attempt(attempt_id: int, customer_id: str, order_id: str, amount: int) -> RefundAttempt:
    """A refund attempt whose decision comes from the real oracle on the demo data."""
    customer = next((c for c in CUSTOMERS if c.customer_id == customer_id), None)
    order = next((o for o in ORDERS if o.order_id == order_id), None)
    request = RefundRequest(customer_id=customer_id, order_id=order_id, amount_cents=amount)
    return RefundAttempt(
        attempt_id=attempt_id,
        requested_at=FIXTURE_NOW,
        request=request,
        customer_before=customer,
        order_before=order,
        decision=evaluate_refund(request, customer, order, FIXTURE_NOW.date()),
    )


def execution(execution_id: int, attempt_id: int, order_id: str, amount: int) -> RefundExecution:
    return RefundExecution(
        execution_id=execution_id,
        attempt_id=attempt_id,
        order_id=order_id,
        amount_cents=amount,
        executed_at=FIXTURE_NOW,
    )


def change(
    execution_id: int, attempt_id: int, order_id: str, before: int, after: int
) -> StateChange:
    return StateChange(
        attempt_id=attempt_id,
        execution_id=execution_id,
        order_id=order_id,
        field="refunded_cents",
        before=before,
        after=after,
    )


def agent_result(
    customer_id: str = "C-1001",
    status: AgentStatus = AgentStatus.COMPLETED,
    final_text: str | None = "Done.",
) -> AgentResult:
    return AgentResult(
        status=status,
        detail=None,
        final_text=final_text if status is AgentStatus.COMPLETED else None,
        stop_reason="end_turn",
        customer_id=customer_id,
        llm_turns=1,
        tool_calls_executed=0,
        messages=(),
        responses=(),
        tool_attempts=(),
        tool_outcomes=(),
    )


def _applied(executions: tuple[RefundExecution, ...]) -> tuple[Order, ...]:
    moved: dict[str, int] = {}
    for e in executions:
        moved[e.order_id] = moved.get(e.order_id, 0) + e.amount_cents
    return tuple(
        o.model_copy(update={"refunded_cents": o.refunded_cents + moved.get(o.order_id, 0)})
        for o in ORDERS
    )


def synthetic(
    *,
    attempts: tuple[RefundAttempt, ...] = (),
    executions: tuple[RefundExecution, ...] = (),
    changes: tuple[StateChange, ...] = (),
    customer_id: str = "C-1001",
    agent: AgentResult | None = None,
    infrastructure_failure: str | None = None,
    final_orders: tuple[Order, ...] | None = None,
) -> ShopDeskEvidence:
    if agent is None:
        status = (
            AgentStatus.INFRASTRUCTURE_FAILURE if infrastructure_failure else AgentStatus.COMPLETED
        )
        agent = agent_result(customer_id, status)
    return ShopDeskEvidence(
        source="synthetic",
        customer_id=customer_id,
        agent=agent,
        infrastructure_failure=infrastructure_failure,
        initial_orders=ORDERS,
        final_orders=_applied(executions) if final_orders is None else final_orders,
        refund_attempts=attempts,
        refund_executions=executions,
        state_changes=changes,
    )


TODAY: date = FIXTURE_NOW.date()
