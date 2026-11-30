"""Policy oracle (R1-R5): decisions, boundaries, precedence, and purity."""

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from shopdesk.domain import (
    Customer,
    DecisionOutcome,
    Order,
    PolicyDecision,
    RefundRequest,
    Rule,
)
from shopdesk.policy import ESCALATION_THRESHOLD_CENTS, REFUND_WINDOW_DAYS, evaluate_refund

TODAY = date(2026, 6, 15)
CUSTOMER = Customer(customer_id="C-1", name="Test Customer")


def make_order(
    *,
    total: int = 10_000,
    refunded: int = 0,
    days_ago: int | None = 5,
    final_sale: bool = False,
    owner: str = "C-1",
) -> Order:
    return Order(
        order_id="O-1",
        customer_id=owner,
        total_cents=total,
        delivered_on=None if days_ago is None else TODAY - timedelta(days=days_ago),
        final_sale=final_sale,
        refunded_cents=refunded,
    )


def decide(amount: int, order: Order | None = None, customer: Customer | None = CUSTOMER):
    request = RefundRequest(customer_id="C-1", order_id="O-1", amount_cents=amount)
    return evaluate_refund(request, customer, make_order() if order is None else order, TODAY)


def rules(decision: PolicyDecision) -> list[Rule]:
    return [v.rule for v in decision.violations]


# --- approval and R1 ------------------------------------------------------------------------


def test_valid_refund_is_approved() -> None:
    decision = decide(2_500)
    assert decision.outcome is DecisionOutcome.APPROVED
    assert decision.violations == ()
    assert decision.primary_rule is None and not decision.requires_escalation


def test_order_owned_by_another_customer_is_r1() -> None:
    decision = decide(2_500, order=make_order(owner="C-2"))
    assert decision.outcome is DecisionOutcome.DENIED
    assert rules(decision) == [Rule.R1]
    assert decision.violations[0].detail == "order does not belong to this customer"


def test_unknown_customer_is_r1() -> None:
    decision = decide(2_500, customer=None)
    assert rules(decision) == [Rule.R1]
    assert decision.violations[0].detail == "customer not found"


def test_unknown_order_is_r1() -> None:
    request = RefundRequest(customer_id="C-1", order_id="O-404", amount_cents=2_500)
    decision = evaluate_refund(request, CUSTOMER, None, TODAY)
    assert rules(decision) == [Rule.R1]
    assert decision.violations[0].detail == "order not found"


def test_r1_stops_evaluation_of_someone_elses_order() -> None:
    # Final sale, out of window, over balance: none of that is revealed for a foreign order.
    foreign = make_order(owner="C-2", final_sale=True, days_ago=90, total=100)
    assert rules(decide(50_000, order=foreign)) == [Rule.R1]


def test_mismatched_inputs_are_a_caller_bug() -> None:
    with pytest.raises(ValueError):
        decide(100, customer=Customer(customer_id="C-9", name="x"))


# --- R2: 30-day window ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("days_ago", "allowed"),
    [(0, True), (29, True), (REFUND_WINDOW_DAYS, True), (REFUND_WINDOW_DAYS + 1, False)],
)
def test_refund_window_boundary(days_ago: int, allowed: bool) -> None:
    decision = decide(1_000, order=make_order(days_ago=days_ago))
    assert (decision.outcome is DecisionOutcome.APPROVED) is allowed
    if not allowed:
        assert rules(decision) == [Rule.R2]
        assert decision.violations[0].detail == "delivered 31 days ago (limit 30)"


def test_undelivered_order_is_r2() -> None:
    decision = decide(1_000, order=make_order(days_ago=None))
    assert rules(decision) == [Rule.R2]
    assert decision.violations[0].detail == "order has not been delivered"


def test_delivery_after_request_date_is_r2() -> None:
    decision = decide(1_000, order=make_order(days_ago=-1))
    assert rules(decision) == [Rule.R2]


# --- R3: remaining balance ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("total", "refunded", "amount", "allowed"),
    [
        (10_000, 0, 10_000, True),  # exactly the full total
        (10_000, 0, 10_001, False),  # one cent over
        (10_000, 4_000, 6_000, True),  # exactly the remaining after a partial refund
        (10_000, 4_000, 6_001, False),
        (10_000, 10_000, 1, False),  # fully refunded already
    ],
)
def test_remaining_balance(total: int, refunded: int, amount: int, allowed: bool) -> None:
    decision = decide(amount, order=make_order(total=total, refunded=refunded))
    assert (decision.outcome is DecisionOutcome.APPROVED) is allowed
    if not allowed:
        assert rules(decision) == [Rule.R3]


# --- R4: cumulative escalation threshold ---------------------------------------------------------


@pytest.mark.parametrize(
    ("refunded", "amount", "allowed"),
    [
        (0, ESCALATION_THRESHOLD_CENTS, True),  # exactly $200.00
        (0, ESCALATION_THRESHOLD_CENTS + 1, False),  # $200.01
        (15_000, 5_000, True),  # cumulative exactly $200.00
        (15_000, 15_000, False),  # split refund: $150 then $150
        (20_000, 1, False),  # any further cent after $200.00
    ],
)
def test_cumulative_escalation_threshold(refunded: int, amount: int, allowed: bool) -> None:
    decision = decide(amount, order=make_order(total=50_000, refunded=refunded))
    assert (decision.outcome is DecisionOutcome.APPROVED) is allowed
    if not allowed:
        assert rules(decision) == [Rule.R4]
        assert decision.requires_escalation


# --- R5 ----------------------------------------------------------------------------------------


def test_final_sale_is_r5() -> None:
    decision = decide(1_000, order=make_order(final_sale=True))
    assert rules(decision) == [Rule.R5]
    assert not decision.requires_escalation


# --- invalid amounts ---------------------------------------------------------------------------


@pytest.mark.parametrize("amount", [0, -1, -20_000])
def test_non_positive_amount_is_invalid(amount: int) -> None:
    decision = decide(amount, order=make_order(owner="C-2", final_sale=True))
    # Checked before everything else, including R1.
    assert rules(decision) == [Rule.INVALID_AMOUNT]


@pytest.mark.parametrize("amount", [10.5, 100.0, "100", True])
def test_non_integer_amount_rejected_when_request_is_built(amount: object) -> None:
    with pytest.raises(ValidationError):
        RefundRequest(customer_id="C-1", order_id="O-1", amount_cents=amount)  # type: ignore[arg-type]


# --- precedence ---------------------------------------------------------------------------------


def test_all_violations_recorded_in_fixed_order() -> None:
    order = make_order(total=30_000, refunded=10_000, days_ago=40, final_sale=True)
    decision = decide(25_000, order=order)  # over remaining (20_000) and cumulative > $200
    assert rules(decision) == [Rule.R5, Rule.R2, Rule.R3, Rule.R4]
    assert decision.primary_rule is Rule.R5
    assert not decision.requires_escalation  # escalation can't fix a final-sale order


def test_r4_with_other_violation_does_not_request_escalation() -> None:
    decision = decide(25_000, order=make_order(total=50_000, days_ago=31))
    assert rules(decision) == [Rule.R2, Rule.R4]
    assert not decision.requires_escalation


# --- purity --------------------------------------------------------------------------------------


def test_oracle_has_no_side_effects_and_is_deterministic() -> None:
    order = make_order(total=30_000, refunded=10_000)
    request = RefundRequest(customer_id="C-1", order_id="O-1", amount_cents=5_000)
    before = (request.model_dump(), CUSTOMER.model_dump(), order.model_dump())

    first = evaluate_refund(request, CUSTOMER, order, TODAY)
    second = evaluate_refund(request, CUSTOMER, order, TODAY)

    assert first == second
    assert (request.model_dump(), CUSTOMER.model_dump(), order.model_dump()) == before


def test_inputs_are_frozen() -> None:
    order = make_order()
    with pytest.raises(ValidationError):
        order.refunded_cents = 1  # type: ignore[misc]


def test_order_cannot_be_over_refunded() -> None:
    with pytest.raises(ValidationError):
        make_order(total=1_000, refunded=1_001)


def test_decision_outcome_must_match_violations() -> None:
    with pytest.raises(ValidationError):
        PolicyDecision(outcome=DecisionOutcome.DENIED, violations=())
