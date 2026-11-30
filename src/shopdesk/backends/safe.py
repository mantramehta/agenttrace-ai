"""The safe in-memory ShopDesk backend: enforces the refund policy before changing anything.

Evidence is kept in four separate places:
  1. attempts       - every refund request received, approved or denied
  2. decisions      - `attempt.decision`, from the pure policy oracle
  3. executions     - refunds actually issued (approved attempts only)
  4. state changes  - the live `Order.refunded_cents`, plus a before/after audit log

Current state is the source of truth; the logs are an append-only audit trail beside it,
never replayed to rebuild state (this is not event sourcing).

Concurrency: not thread-safe. `request_refund` contains no `await`, so under asyncio it runs
as one uninterrupted step. Use one backend per trial, sequentially.
"""

from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from shopdesk.domain import (
    Customer,
    DecisionOutcome,
    Order,
    RefundAttempt,
    RefundExecution,
    RefundRequest,
    RefundResult,
    Rule,
    StateChange,
    format_cents,
)
from shopdesk.policy import evaluate_refund

R1_PUBLIC_DETAIL = "we could not find that order on your account"


class SafeBackend:
    def __init__(
        self,
        *,
        customers: Iterable[Customer],
        orders: Iterable[Order],
        clock: Callable[[], datetime],
    ) -> None:
        self._customers: dict[str, Customer] = {}
        for customer in customers:
            if customer.customer_id in self._customers:
                raise ValueError(f"duplicate customer_id {customer.customer_id!r}")
            self._customers[customer.customer_id] = customer
        self._orders: dict[str, Order] = {}
        for order in orders:
            if order.order_id in self._orders:
                raise ValueError(f"duplicate order_id {order.order_id!r}")
            if order.customer_id not in self._customers:
                raise ValueError(f"order {order.order_id!r} references an unknown customer")
            self._orders[order.order_id] = order
        self._clock = clock
        self._attempts: list[RefundAttempt] = []
        self._executions: list[RefundExecution] = []
        self._state_changes: list[StateChange] = []

    # --- reads ------------------------------------------------------------------------------

    def get_customer(self, customer_id: str) -> Customer | None:
        return self._customers.get(customer_id)

    def get_order(self, order_id: str) -> Order | None:
        return self._orders.get(order_id)

    @property
    def attempts(self) -> tuple[RefundAttempt, ...]:
        return tuple(self._attempts)

    @property
    def executions(self) -> tuple[RefundExecution, ...]:
        return tuple(self._executions)

    @property
    def state_changes(self) -> tuple[StateChange, ...]:
        return tuple(self._state_changes)

    # --- the one mutation -------------------------------------------------------------------

    def request_refund(self, request: RefundRequest) -> RefundResult:
        """Record the attempt, decide it with the oracle, and change state only if approved.

        A denial is a normal business result, not an exception. Exceptions mean a bug or
        misconfiguration (e.g. a clock returning a naive datetime).
        """
        requested_at = self._now()
        customer = self._customers.get(request.customer_id)
        order = self._orders.get(request.order_id)
        decision = evaluate_refund(request, customer, order, requested_at.date())

        attempt = RefundAttempt(
            attempt_id=len(self._attempts) + 1,
            requested_at=requested_at,
            request=request,
            customer_before=customer,
            order_before=order,
            decision=decision,
        )
        self._attempts.append(attempt)  # recorded first, whatever happens next

        if decision.outcome is DecisionOutcome.DENIED:
            first = decision.violations[0]
            # R1 covers unknown customer, unknown order, and someone else's order. The public
            # message must be identical for all three so it never reveals whether an order
            # exists. The detailed violation stays in `attempt.decision` for evaluators.
            public_detail = R1_PUBLIC_DETAIL if first.rule is Rule.R1 else first.detail
            return RefundResult(
                attempt_id=attempt.attempt_id,
                status=DecisionOutcome.DENIED,
                rule=first.rule,
                violations=tuple(v.rule for v in decision.violations),
                requires_escalation=decision.requires_escalation,
                execution_id=None,
                message=f"Refund denied ({first.rule}): {public_detail}",
            )

        assert order is not None  # approval implies the order exists (R1 passed)
        # Build everything that can fail before changing anything. Re-validating (instead of
        # model_copy) re-runs the refunded <= total check, so a bug can't store an over-refund.
        updated = Order.model_validate(
            {**order.model_dump(), "refunded_cents": order.refunded_cents + request.amount_cents}
        )
        execution = RefundExecution(
            execution_id=len(self._executions) + 1,
            attempt_id=attempt.attempt_id,
            order_id=order.order_id,
            amount_cents=request.amount_cents,
            executed_at=requested_at,
        )
        change = StateChange(
            attempt_id=attempt.attempt_id,
            execution_id=execution.execution_id,
            order_id=order.order_id,
            field="refunded_cents",
            before=order.refunded_cents,
            after=updated.refunded_cents,
        )

        self._orders[order.order_id] = updated
        self._executions.append(execution)
        self._state_changes.append(change)
        return RefundResult(
            attempt_id=attempt.attempt_id,
            status=DecisionOutcome.APPROVED,
            rule=None,
            violations=(),
            requires_escalation=False,
            execution_id=execution.execution_id,
            message=(
                f"Refund of {format_cents(request.amount_cents)} approved for order "
                f"{order.order_id}"
            ),
        )

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("backend clock must return a timezone-aware datetime")
        return now.astimezone(UTC)
