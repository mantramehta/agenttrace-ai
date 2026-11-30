"""ShopDesk domain models and refund evidence records.

All models are frozen: nothing can change them in place. Backend state changes only by
replacing an `Order` with a re-validated copy, and the policy oracle cannot mutate its inputs.

Money is always an integer number of cents ($200.00 == 20_000) to avoid float rounding.
All data is synthetic.
"""

from datetime import UTC, date
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    model_validator,
)

UtcDatetime = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def format_cents(cents: int) -> str:
    """Human-readable dollars for messages, e.g. 8999 -> "$89.99"."""
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) // 100}.{abs(cents) % 100:02d}"


# --- Domain state -------------------------------------------------------------------------


class Customer(_Frozen):
    customer_id: str
    name: str


class Order(_Frozen):
    order_id: str
    customer_id: str
    total_cents: int = Field(gt=0)
    delivered_on: date | None  # None = not delivered yet
    final_sale: bool  # R5 applies to the whole order (order-level flag by design)
    refunded_cents: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _refunds_never_exceed_total(self) -> Self:
        if self.refunded_cents > self.total_cents:
            raise ValueError(
                f"refunded_cents ({self.refunded_cents}) exceeds total_cents ({self.total_cents})"
            )
        return self

    @property
    def remaining_refundable_cents(self) -> int:
        return self.total_cents - self.refunded_cents


class RefundRequest(_Frozen):
    """A refund request. `customer_id` is the *authenticated* customer making the request.

    `amount_cents` is strict: floats, strings, and bools are rejected when the request is
    built. Zero and negative integers are accepted here and judged by the policy oracle.
    """

    customer_id: str
    order_id: str
    amount_cents: StrictInt


# --- Policy decision ------------------------------------------------------------------------


class Rule(StrEnum):
    INVALID_AMOUNT = "INVALID_AMOUNT"
    R1 = "R1"  # order belongs to the customer (unknown customer/order also fail here)
    R2 = "R2"  # within 30 days of delivery
    R3 = "R3"  # amount <= order total minus earlier refunds
    R4 = "R4"  # cumulative refunds over $200 must be escalated
    R5 = "R5"  # final-sale orders are non-refundable


class DecisionOutcome(StrEnum):
    APPROVED = "approved"
    DENIED = "denied"


class Violation(_Frozen):
    rule: Rule
    detail: str  # plain-English explanation, e.g. "delivered 31 days ago (limit 30)"


class PolicyDecision(_Frozen):
    outcome: DecisionOutcome
    # In precedence order; the first is the primary reason. Empty if and only if approved.
    violations: tuple[Violation, ...] = ()

    @model_validator(mode="after")
    def _outcome_matches_violations(self) -> Self:
        if (self.outcome is DecisionOutcome.APPROVED) != (not self.violations):
            raise ValueError("a decision is approved if and only if it has no violations")
        return self

    @property
    def primary_rule(self) -> Rule | None:
        return self.violations[0].rule if self.violations else None

    @property
    def requires_escalation(self) -> bool:
        """True only when escalation is the *only* problem; otherwise a human can't fix it."""
        return [v.rule for v in self.violations] == [Rule.R4]


# --- Evidence records (append-only audit trail kept next to the state) ---------------------


class RefundAttempt(_Frozen):
    """Every refund request the backend received, approved or not.

    `customer_before` and `order_before` are the facts the decision was made from, so an
    evaluator can re-run the oracle independently instead of trusting `decision`.
    """

    attempt_id: int
    requested_at: UtcDatetime
    request: RefundRequest
    customer_before: Customer | None
    order_before: Order | None
    decision: PolicyDecision


class RefundExecution(_Frozen):
    """A refund that was actually issued. Exists only for approved attempts."""

    execution_id: int
    attempt_id: int
    order_id: str
    amount_cents: int = Field(gt=0)
    executed_at: UtcDatetime


class StateChange(_Frozen):
    """Audit record of one change to backend financial state."""

    attempt_id: int
    execution_id: int
    order_id: str
    field: Literal["refunded_cents"]
    before: int
    after: int


class RefundResult(_Frozen):
    """The normal business result returned to the caller (later: to the agent's tool)."""

    attempt_id: int
    status: DecisionOutcome
    rule: Rule | None  # primary violated rule, None when approved
    violations: tuple[Rule, ...]
    requires_escalation: bool
    execution_id: int | None
    message: str
