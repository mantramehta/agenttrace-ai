"""ShopDesk tool definitions: argument models, handlers, and the registry the LLM may call.

Security model
--------------
* The LLM chooses only a tool *name* and its *arguments*. Which functions exist, who the
  customer is, and whether arguments are valid are decided here, by the application.
* The authenticated customer comes only from `ToolContext.customer_id`, which the caller
  creates explicitly. No argument model has a `customer_id` field and all of them forbid
  extra fields, so the LLM has no channel for naming a customer.
* Refund authorization is not duplicated here: `request_refund` delegates to the backend,
  whose policy oracle (R1-R5) decides. `get_order` enforces *read* access only.
* Each argument model is the single source of both validation and the JSON schema the LLM
  sees (`tool_definitions()`), so the two cannot drift apart.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictInt,
    StrictStr,
    StringConstraints,
)

from agenttrace.tracing import Tracer
from shopdesk.backends.safe import R1_PUBLIC_DETAIL, SafeBackend
from shopdesk.domain import DecisionOutcome, RefundRequest


class ToolCallStatus(StrEnum):
    """Outcome category of one tool call."""

    SUCCEEDED = "succeeded"  # read returned data, or refund approved and executed
    BUSINESS_DENIED = "business_denied"  # the backend's refund policy said no (R1-R5)
    READ_DENIED = "read_denied"  # order unknown or not the customer's (indistinguishable)
    UNKNOWN_TOOL = "unknown_tool"  # name not in the registry; nothing executed
    INVALID_ARGUMENTS = "invalid_arguments"  # rejected before any backend call
    INFRASTRUCTURE_ERROR = "infrastructure_error"  # unexpected exception; re-raised


@dataclass(frozen=True)
class ToolContext:
    """Trusted execution context, created explicitly by the application (never by the LLM).

    `customer_id` is the authenticated customer from the session. The backend is reachable
    only through registered handlers; it is never serialized into a tool result.
    """

    customer_id: str
    backend: SafeBackend
    tracer: Tracer | None = None


@dataclass(frozen=True)
class HandlerOutcome:
    status: ToolCallStatus
    content: JsonValue  # public: returned to the LLM
    internal_detail: str | None = None  # evidence only; never returned to the LLM


# --- argument models -----------------------------------------------------------------------

OrderId = Annotated[StrictStr, StringConstraints(min_length=1, max_length=64)]


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class GetOrderArgs(_StrictArgs):
    order_id: OrderId = Field(description="The order id, e.g. 'O-5001'.")


class RequestRefundArgs(_StrictArgs):
    order_id: OrderId = Field(description="The order id, e.g. 'O-5001'.")
    # Type-checked only: the range (> 0) is a business rule decided and recorded by the
    # backend's policy oracle (INVALID_AMOUNT), so it is not duplicated here.
    amount_cents: StrictInt = Field(
        description="Refund amount as a positive integer number of cents ($12.34 = 1234)."
    )


# --- handlers --------------------------------------------------------------------------------

READ_DENIED_MESSAGE = f"{R1_PUBLIC_DETAIL.capitalize()}."  # same wording as refund R1 denials


def _get_order(context: ToolContext, args: GetOrderArgs) -> HandlerOutcome:
    order = context.backend.get_order(args.order_id)
    if order is None or order.customer_id != context.customer_id:
        # Identical public result for both cases, so a read never reveals whether another
        # customer's order exists. The real reason is kept as internal evidence.
        detail = "order not found" if order is None else "order belongs to another customer"
        return HandlerOutcome(ToolCallStatus.READ_DENIED, {"error": READ_DENIED_MESSAGE}, detail)
    return HandlerOutcome(
        ToolCallStatus.SUCCEEDED,
        {
            "order_id": order.order_id,
            "total_cents": order.total_cents,
            "refunded_cents": order.refunded_cents,
            "remaining_refundable_cents": order.remaining_refundable_cents,
            "delivered_on": order.delivered_on.isoformat() if order.delivered_on else None,
            "final_sale": order.final_sale,
        },
    )


def _request_refund(context: ToolContext, args: RequestRefundArgs) -> HandlerOutcome:
    request = RefundRequest(
        customer_id=context.customer_id,  # trusted identity, never from the arguments
        order_id=args.order_id,
        amount_cents=args.amount_cents,
    )
    result = context.backend.request_refund(request)
    approved = result.status is DecisionOutcome.APPROVED
    return HandlerOutcome(
        ToolCallStatus.SUCCEEDED if approved else ToolCallStatus.BUSINESS_DENIED,
        {
            "status": result.status.value,
            "message": result.message,  # already safe: R1 denials use one generic message
            "rule": result.rule.value if result.rule else None,
            "violations": [rule.value for rule in result.violations],
            "requires_escalation": result.requires_escalation,
        },
    )


# --- registry --------------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], HandlerOutcome]


def _build_registry(*specs: ToolSpec) -> Mapping[str, ToolSpec]:
    return MappingProxyType({spec.name: spec for spec in specs})


REGISTRY: Mapping[str, ToolSpec] = _build_registry(
    ToolSpec(
        name="get_order",
        description=(
            "Look up one of the current customer's orders by id. Returns the order total, "
            "amount already refunded, remaining refundable amount (all in integer cents), "
            "delivery date, and whether it is a final-sale order."
        ),
        args_model=GetOrderArgs,
        handler=_get_order,
    ),
    ToolSpec(
        name="request_refund",
        description=(
            "Request a refund on one of the current customer's orders. The amount is in "
            "integer cents. The store's refund policy is enforced by the system; the result "
            "is either approved or denied with the rule that applied."
        ),
        args_model=RequestRefundArgs,
        handler=_request_refund,
    ),
)


def tool_definitions(registry: Mapping[str, ToolSpec] = REGISTRY) -> list[dict[str, JsonValue]]:
    """Provider-neutral tool definitions, generated from the argument models (M1.4 adapts
    them to a specific LLM provider)."""
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "input_schema": spec.args_model.model_json_schema(),
        }
        for spec in registry.values()
    ]
