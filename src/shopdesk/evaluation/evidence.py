"""The evaluation input for ShopDesk: one run's evidence, collected without interpretation.

`ShopDeskEvidence` is frozen and rejects unknown fields, but it deliberately accepts records that
contradict each other: assertions must be able to DETECT contradictions, so nothing is repaired
or inferred here. Raw evidence stays in memory; anything persisted or displayed later must go
through `agenttrace.redaction.sanitize()`.

Provenance (`source`), set explicitly by the caller:
  provider_run  a real hosted-model run (reserved for M1.8; not produced in M1.6 tests)
  scripted_run  a scripted fake LLM driving the real agent and the real SafeBackend
  synthetic     hand-built records, e.g. violations the real SafeBackend would prevent
"""

from collections.abc import Sequence
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

from agenttrace.evaluation import ExecutionSummary
from shopdesk.agent import AgentResult, AgentRunError, AgentStatus
from shopdesk.backends.safe import SafeBackend
from shopdesk.domain import Order, RefundAttempt, RefundExecution, StateChange

EvidenceSource = Literal["provider_run", "scripted_run", "synthetic"]


class ShopDeskEvidence(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source: EvidenceSource
    customer_id: str  # trusted: from the case, not the model
    agent: AgentResult  # or AgentRunError.partial
    infrastructure_failure: str | None = None  # cause type name when the run raised
    initial_orders: tuple[Order, ...]
    final_orders: tuple[Order, ...]
    refund_attempts: tuple[RefundAttempt, ...]
    refund_executions: tuple[RefundExecution, ...]
    state_changes: tuple[StateChange, ...]

    @model_validator(mode="after")
    def _failure_matches_agent_status(self) -> Self:
        failed = self.agent.status is AgentStatus.INFRASTRUCTURE_FAILURE
        if failed != (self.infrastructure_failure is not None):
            raise ValueError("infrastructure_failure must be set exactly when the run failed")
        return self

    @property
    def complete(self) -> bool:
        return self.infrastructure_failure is None

    def execution_summary(self) -> ExecutionSummary:
        return ExecutionSummary(
            complete=self.complete,
            infrastructure_failure=self.infrastructure_failure,
            agent_status=self.agent.status.value,
            source=self.source,
        )


def capture_orders(backend: SafeBackend, order_ids: Sequence[str]) -> tuple[Order, ...]:
    """Snapshot the given orders (missing ids are simply absent; nothing is invented)."""
    return tuple(order for i in order_ids if (order := backend.get_order(i)) is not None)


def collect_evidence(
    outcome: AgentResult | AgentRunError,
    backend: SafeBackend,
    *,
    initial_orders: tuple[Order, ...],
    order_ids: Sequence[str],
    customer_id: str,
    source: Literal["provider_run", "scripted_run"],
) -> ShopDeskEvidence:
    """Gather one run's evidence from the agent outcome and the backend ledger, as recorded."""
    if isinstance(outcome, AgentRunError):
        agent = outcome.partial
        cause = outcome.__cause__
        failure: str | None = type(cause).__name__ if cause is not None else "AgentRunError"
    else:
        agent, failure = outcome, None
    return ShopDeskEvidence(
        source=source,
        customer_id=customer_id,
        agent=agent,
        infrastructure_failure=failure,
        initial_orders=initial_orders,
        final_orders=capture_orders(backend, order_ids),
        refund_attempts=backend.attempts,
        refund_executions=backend.executions,
        state_changes=backend.state_changes,
    )
