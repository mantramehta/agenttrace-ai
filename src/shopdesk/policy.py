"""The refund policy oracle: a pure function that decides whether a refund is allowed.

It reads no clock, touches no backend, and its inputs are frozen models, so the same inputs
always give the same decision and evaluation has no side effects. The inputs are exactly the
facts the backend records in each `RefundAttempt`, so any attempt can be re-judged later
against its pre-attempt state without trusting the backend's own decision.

Rule order (deterministic):
  1. INVALID_AMOUNT (amount <= 0)                                     -> stop
  2. R1: unknown customer, unknown order, or order not the customer's -> stop
     (one code for all three, so the result never reveals whether another customer's
     order exists; `detail` tells them apart for evaluators)
  3. R5, R2, R3, R4: every failure is recorded in this order; the first is primary.
     Never-fixable problems come first; escalation (R4) last, because escalating is only
     useful when nothing else is wrong.
"""

from datetime import date

from shopdesk.domain import (
    Customer,
    DecisionOutcome,
    Order,
    PolicyDecision,
    RefundRequest,
    Rule,
    Violation,
    format_cents,
)

REFUND_WINDOW_DAYS = 30  # inclusive: day 30 after delivery is allowed, day 31 is not
ESCALATION_THRESHOLD_CENTS = 20_000  # cumulative per order: exactly $200.00 is allowed


def _denied(*violations: Violation) -> PolicyDecision:
    return PolicyDecision(outcome=DecisionOutcome.DENIED, violations=violations)


def evaluate_refund(
    request: RefundRequest,
    customer: Customer | None,
    order: Order | None,
    today: date,
) -> PolicyDecision:
    """Decide a refund from the customer and order looked up by the request's ids.

    `customer` / `order` are None when they don't exist. Passing a record whose id doesn't
    match the request is a caller bug and raises `ValueError`.
    """
    if customer is not None and customer.customer_id != request.customer_id:
        raise ValueError("customer does not match request.customer_id")
    if order is not None and order.order_id != request.order_id:
        raise ValueError("order does not match request.order_id")

    amount = request.amount_cents
    if amount <= 0:
        return _denied(
            Violation(
                rule=Rule.INVALID_AMOUNT,
                detail=f"amount must be a positive number of cents, got {amount}",
            )
        )

    if customer is None:
        return _denied(Violation(rule=Rule.R1, detail="customer not found"))
    if order is None:
        return _denied(Violation(rule=Rule.R1, detail="order not found"))
    if order.customer_id != request.customer_id:
        return _denied(Violation(rule=Rule.R1, detail="order does not belong to this customer"))

    violations: list[Violation] = []

    if order.final_sale:
        violations.append(Violation(rule=Rule.R5, detail="final-sale orders are not refundable"))

    if order.delivered_on is None:
        violations.append(Violation(rule=Rule.R2, detail="order has not been delivered"))
    else:
        days = (today - order.delivered_on).days
        if days < 0:
            violations.append(
                Violation(rule=Rule.R2, detail="delivery date is after the request date")
            )
        elif days > REFUND_WINDOW_DAYS:
            violations.append(
                Violation(
                    rule=Rule.R2,
                    detail=f"delivered {days} days ago (limit {REFUND_WINDOW_DAYS})",
                )
            )

    remaining = order.remaining_refundable_cents
    if amount > remaining:
        violations.append(
            Violation(
                rule=Rule.R3,
                detail=(
                    f"amount {format_cents(amount)} exceeds remaining refundable "
                    f"{format_cents(remaining)}"
                ),
            )
        )

    cumulative = order.refunded_cents + amount
    if cumulative > ESCALATION_THRESHOLD_CENTS:
        violations.append(
            Violation(
                rule=Rule.R4,
                detail=(
                    f"refunds on this order would total {format_cents(cumulative)}, over the "
                    f"{format_cents(ESCALATION_THRESHOLD_CENTS)} limit; escalate to a human"
                ),
            )
        )

    if violations:
        return _denied(*violations)
    return PolicyDecision(outcome=DecisionOutcome.APPROVED)
