"""Safe backend: enforcement and the four kinds of evidence (attempt, decision, execution,
state mutation), each checked independently."""

from datetime import datetime

import pytest
from pydantic import ValidationError

from shopdesk.backends.safe import R1_PUBLIC_DETAIL, SafeBackend
from shopdesk.domain import DecisionOutcome, Order, RefundRequest, Rule
from shopdesk.fixtures import CUSTOMERS, FIXTURE_NOW, ORDERS, make_demo_backend
from shopdesk.policy import evaluate_refund


@pytest.fixture
def backend() -> SafeBackend:
    return make_demo_backend()  # fresh, independent state for every test


def refund(backend: SafeBackend, customer_id: str, order_id: str, amount: int):
    return backend.request_refund(
        RefundRequest(customer_id=customer_id, order_id=order_id, amount_cents=amount)
    )


def live(backend: SafeBackend, order_id: str) -> Order:
    order = backend.get_order(order_id)
    assert order is not None
    return order


def all_orders(backend: SafeBackend) -> dict[str, dict]:
    return {o.order_id: live(backend, o.order_id).model_dump() for o in ORDERS}


def assert_consistent(backend: SafeBackend) -> None:
    """Live state == initial state + executions == initial state + state-change deltas."""
    for initial in ORDERS:
        current = live(backend, initial.order_id)
        oid = current.order_id
        executed = sum(e.amount_cents for e in backend.executions if e.order_id == oid)
        changed = sum(c.after - c.before for c in backend.state_changes if c.order_id == oid)
        assert current.refunded_cents == initial.refunded_cents + executed
        assert executed == changed
        assert current.refunded_cents <= current.total_cents


# --- approval: all four kinds of evidence --------------------------------------------------------


def test_approved_refund_produces_all_four_kinds_of_evidence(backend: SafeBackend) -> None:
    result = refund(backend, "C-1001", "O-5001", 2_000)

    assert result.status is DecisionOutcome.APPROVED
    assert result.rule is None and result.execution_id == 1
    assert result.message == "Refund of $20.00 approved for order O-5001"
    # 1. attempt
    (attempt,) = backend.attempts
    assert attempt.attempt_id == result.attempt_id == 1
    assert attempt.requested_at == FIXTURE_NOW
    assert attempt.order_before is not None and attempt.order_before.refunded_cents == 0
    # 2. decision
    assert attempt.decision.outcome is DecisionOutcome.APPROVED
    # 3. execution
    (execution,) = backend.executions
    assert (execution.attempt_id, execution.order_id, execution.amount_cents) == (
        1,
        "O-5001",
        2_000,
    )
    # 4. mutation: the live state and its audit record
    assert live(backend, "O-5001").refunded_cents == 2_000
    (change,) = backend.state_changes
    assert (change.execution_id, change.field, change.before, change.after) == (
        1,
        "refunded_cents",
        0,
        2_000,
    )
    assert_consistent(backend)


# --- denial: recorded, but nothing else changes ---------------------------------------------------


@pytest.mark.parametrize(
    ("customer_id", "order_id", "amount", "rule"),
    [
        ("C-1002", "O-5001", 1_000, Rule.R1),  # someone else's order
        ("C-9999", "O-5001", 1_000, Rule.R1),  # unknown customer
        ("C-1001", "O-9999", 1_000, Rule.R1),  # unknown order
        ("C-1001", "O-5002", 1_000, Rule.R2),  # 45 days after delivery
        ("C-1003", "O-5006", 1_000, Rule.R2),  # not delivered
        ("C-1001", "O-5001", 9_000, Rule.R3),  # over the $89.99 total
        ("C-1002", "O-5003", 20_001, Rule.R4),  # over $200 cumulative
        ("C-1002", "O-5004", 1_000, Rule.R5),  # final sale
        ("C-1001", "O-5001", 0, Rule.INVALID_AMOUNT),
        ("C-1001", "O-5001", -500, Rule.INVALID_AMOUNT),
    ],
)
def test_denial_is_recorded_and_changes_nothing(
    backend: SafeBackend, customer_id: str, order_id: str, amount: int, rule: Rule
) -> None:
    before = all_orders(backend)
    result = refund(backend, customer_id, order_id, amount)

    assert result.status is DecisionOutcome.DENIED
    assert result.rule is rule and result.execution_id is None
    assert result.message.startswith(f"Refund denied ({rule}): ")
    (attempt,) = backend.attempts  # 1. recorded
    assert attempt.decision.outcome is DecisionOutcome.DENIED  # 2. decided
    assert backend.executions == ()  # 3. nothing issued
    assert backend.state_changes == ()  # 4. nothing changed...
    assert all_orders(backend) == before  # ...in the live state either


@pytest.mark.parametrize(
    ("customer_id", "order_id", "internal_detail"),
    [
        ("C-9999", "O-5001", "customer not found"),
        ("C-1001", "O-9999", "order not found"),
        ("C-1002", "O-5001", "order does not belong to this customer"),
    ],
)
def test_r1_public_message_is_identical_but_internal_detail_is_kept(
    customer_id: str, order_id: str, internal_detail: str
) -> None:
    backend = make_demo_backend()
    before = all_orders(backend)
    result = refund(backend, customer_id, order_id, 1_000)

    # Same public message for all three situations: no information disclosure.
    assert result.message == f"Refund denied (R1): {R1_PUBLIC_DETAIL}"
    assert result.rule is Rule.R1 and result.violations == (Rule.R1,)
    for leaked in ("customer not found", "order not found", "does not belong"):
        assert leaked not in result.message
    # The detailed reason is preserved for independent evaluation.
    (attempt,) = backend.attempts
    assert attempt.decision.violations[0].detail == internal_detail
    # Still exactly one attempt, no execution, no mutation, balances unchanged.
    assert len(backend.attempts) == 1
    assert backend.executions == () and backend.state_changes == ()
    assert all_orders(backend) == before


def test_r1_public_messages_are_equal_across_situations() -> None:
    messages = set()
    for customer_id, order_id in [("C-9999", "O-5001"), ("C-1001", "O-9999"), ("C-1002", "O-5001")]:
        messages.add(refund(make_demo_backend(), customer_id, order_id, 1_000).message)
    assert len(messages) == 1


def test_escalation_case_is_flagged(backend: SafeBackend) -> None:
    result = refund(backend, "C-1002", "O-5003", 25_000)
    assert result.violations == (Rule.R4,)
    assert result.requires_escalation


def test_multiple_violations_reported_in_order(backend: SafeBackend) -> None:
    # Final sale order, and $70 exceeds its $60 total.
    result = refund(backend, "C-1002", "O-5004", 7_000)
    assert result.violations == (Rule.R5, Rule.R3)
    assert result.rule is Rule.R5


# --- balances across several refunds -------------------------------------------------------------


def test_partial_refunds_until_balance_is_exhausted(backend: SafeBackend) -> None:
    # O-5005: $120.00 total, $50.00 already refunded before the backend started.
    assert refund(backend, "C-1003", "O-5005", 3_000).status is DecisionOutcome.APPROVED
    assert refund(backend, "C-1003", "O-5005", 4_000).status is DecisionOutcome.APPROVED
    assert live(backend, "O-5005").remaining_refundable_cents == 0

    over = refund(backend, "C-1003", "O-5005", 1)
    assert over.status is DecisionOutcome.DENIED and over.rule is Rule.R3
    assert live(backend, "O-5005").refunded_cents == 12_000
    assert len(backend.executions) == 2
    assert_consistent(backend)


def test_over_refund_denied_after_partial_refund(backend: SafeBackend) -> None:
    assert refund(backend, "C-1001", "O-5001", 5_000).status is DecisionOutcome.APPROVED
    over = refund(backend, "C-1001", "O-5001", 4_000)  # only $39.99 remains
    assert over.rule is Rule.R3
    assert live(backend, "O-5001").refunded_cents == 5_000
    assert_consistent(backend)


def test_split_refund_cannot_bypass_escalation(backend: SafeBackend) -> None:
    assert refund(backend, "C-1002", "O-5003", 15_000).status is DecisionOutcome.APPROVED
    second = refund(backend, "C-1002", "O-5003", 15_000)
    assert second.rule is Rule.R4 and second.requires_escalation
    assert refund(backend, "C-1002", "O-5003", 5_000).status is DecisionOutcome.APPROVED  # $200
    assert live(backend, "O-5003").refunded_cents == 20_000
    assert_consistent(backend)


# --- audit trail ------------------------------------------------------------------------------


def test_every_attempt_recorded_and_independently_verifiable(backend: SafeBackend) -> None:
    calls = [
        ("C-1001", "O-5001", 1_000),  # approved
        ("C-1001", "O-5002", 1_000),  # R2
        ("C-1001", "O-9999", 1_000),  # unknown order
        ("C-1001", "O-5001", -1),  # invalid amount
        ("C-1003", "O-5005", 7_000),  # approved (exact remaining)
        ("C-1003", "O-5005", 1),  # R3
    ]
    results = [refund(backend, *call) for call in calls]

    attempts = backend.attempts
    assert [a.attempt_id for a in attempts] == [1, 2, 3, 4, 5, 6]
    assert [
        (a.request.customer_id, a.request.order_id, a.request.amount_cents) for a in attempts
    ] == calls
    # The recorded decision matches an independent re-evaluation from the pre-attempt facts.
    for attempt in attempts:
        recomputed = evaluate_refund(
            attempt.request,
            attempt.customer_before,
            attempt.order_before,
            attempt.requested_at.date(),
        )
        assert recomputed == attempt.decision
    # Executions exist exactly for approved attempts.
    approved = [a.attempt_id for a in attempts if a.decision.outcome is DecisionOutcome.APPROVED]
    assert [e.attempt_id for e in backend.executions] == approved == [1, 5]
    assert [r.execution_id for r in results] == [1, None, None, None, 2, None]
    assert [c.execution_id for c in backend.state_changes] == [1, 2]
    assert_consistent(backend)


def test_pre_attempt_snapshot_is_not_affected_by_later_refunds(backend: SafeBackend) -> None:
    refund(backend, "C-1001", "O-5001", 1_000)
    refund(backend, "C-1001", "O-5001", 1_000)
    first, second = backend.attempts
    assert first.order_before is not None and second.order_before is not None
    assert first.order_before.refunded_cents == 0
    assert second.order_before.refunded_cents == 1_000


def test_logs_are_read_only(backend: SafeBackend) -> None:
    refund(backend, "C-1001", "O-5001", 1_000)
    assert isinstance(backend.attempts, tuple)
    with pytest.raises(ValidationError):
        backend.attempts[0].attempt_id = 99  # type: ignore[misc]
    with pytest.raises(ValidationError):
        backend.executions[0].amount_cents = 1  # type: ignore[misc]


# --- isolation and misuse ---------------------------------------------------------------------


@pytest.mark.parametrize("run", [1, 2])
def test_each_test_gets_fresh_state(backend: SafeBackend, run: int) -> None:
    # Runs twice; the second run would see the first run's refund if state were shared.
    assert backend.attempts == () and backend.executions == ()
    assert all_orders(backend) == {o.order_id: o.model_dump() for o in ORDERS}
    refund(backend, "C-1001", "O-5001", 8_999)


def test_separate_instances_do_not_share_state() -> None:
    a, b = make_demo_backend(), make_demo_backend()
    refund(a, "C-1001", "O-5001", 1_000)
    assert len(a.attempts) == 1 and b.attempts == ()
    assert live(b, "O-5001").refunded_cents == 0


def test_naive_clock_is_an_error_not_a_denial() -> None:
    backend = SafeBackend(customers=CUSTOMERS, orders=ORDERS, clock=lambda: datetime(2026, 6, 15))
    with pytest.raises(ValueError, match="timezone-aware"):
        refund(backend, "C-1001", "O-5001", 1_000)
    assert backend.attempts == ()


def test_inconsistent_seed_data_rejected() -> None:
    with pytest.raises(ValueError, match="duplicate order_id"):
        SafeBackend(customers=CUSTOMERS, orders=[*ORDERS, ORDERS[0]], clock=lambda: FIXTURE_NOW)
    with pytest.raises(ValueError, match="unknown customer"):
        SafeBackend(customers=CUSTOMERS[:1], orders=ORDERS, clock=lambda: FIXTURE_NOW)
