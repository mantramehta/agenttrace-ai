"""Live (provider) trial execution for ShopDesk: the real AnthropicClient behind a cost meter.

This is the ONLY module in `shopdesk.evaluation` that imports the provider client. The scripted
runner and the offline CLI never import it (pinned by tests).

Per trial: check the budget, then run the shared trial lifecycle (`shopdesk.evaluation.runner`)
with a live `TrialKit`: a fresh backend, tracer and agent; a `MeteredLLMClient` around the real
client; real LLM spans; and a persistence step that writes one redacted, atomic evidence file per
trial. Nothing here weakens the backend or changes the evaluation.

Failing safely:
* A budget refusal happens BEFORE any request; the trial is `errored` (partial evidence kept).
* If the trial's evidence cannot be saved (redaction, validation or disk error), the error is
  recorded, the meter is halted so no more money is spent without evidence, and a minimal
  fallback record (ledger and costs only, still redacted) is attempted. The in-memory evaluation,
  including the backend facts the assertions checked, still reaches the run result.
* An interrupt keeps the backend ledger so far (best effort) before it propagates.
* The label `provider_run` is given only to the real client factory. An injected factory (tests)
  produces `scripted_run`, which may never be written under `runs/`.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import SecretStr

from agenttrace.config import AnthropicSettings
from agenttrace.evaluation import CaseSpec
from agenttrace.llm import AnthropicClient, LLMClient
from agenttrace.llm.metering import CostMeter, MeteredLLMClient
from agenttrace.runner import (
    StoragePolicyError,
    TrialAttempt,
    TrialError,
    TrialExecutor,
    check_destination,
    write_sanitized_json,
)
from agenttrace.tracing import SpanKind, Trace, Tracer
from shopdesk.agent import AgentResult, AgentRunError
from shopdesk.evaluation.evidence import capture_orders
from shopdesk.evaluation.runner import (
    Outcome,
    TrialKit,
    TrialRecord,
    run_trial,
)
from shopdesk.evaluation.suite import REFUND_SUITE
from shopdesk.versions import LoadedVersion

PROVIDER_SOURCE: Literal["provider_run"] = "provider_run"
SCRIPTED_SOURCE: Literal["scripted_run"] = "scripted_run"
SCHEMA_VERSION = 1

ClientFactory = Callable[[AnthropicSettings, Tracer], LLMClient]


def anthropic_client_factory(settings: AnthropicSettings, tracer: Tracer) -> LLMClient:
    """The real provider client (retries owned by the client, LLM spans in the caller's trace)."""
    return AnthropicClient(settings, tracer=tracer)


def live_source(client_factory: ClientFactory | None) -> Literal["provider_run", "scripted_run"]:
    """`provider_run` only for the real provider client; an injected factory is never one."""
    return PROVIDER_SOURCE if client_factory is None else SCRIPTED_SOURCE


def trial_key(case_id: str, trial_index: int) -> str:
    return f"{case_id}--t{trial_index}"


def _agent_result(outcome: Outcome) -> AgentResult | None:
    if isinstance(outcome, AgentRunError):
        return outcome.partial
    return outcome


def _dump(value: Any) -> Any:
    return None if value is None else value.model_dump(mode="json")


@dataclass(frozen=True)
class LiveSettings:
    """What the live executor needs besides the version and the meter."""

    run_id: str
    run_dir: Path
    known_secrets: tuple[str | SecretStr, ...]


def _ledger(record: TrialRecord) -> dict[str, Any]:
    """The backend's own record: available even if evidence collection or evaluation failed."""
    backend = record.backend
    return {
        "refund_attempts": [a.model_dump(mode="json") for a in backend.attempts],
        "refund_executions": [e.model_dump(mode="json") for e in backend.executions],
        "state_changes": [c.model_dump(mode="json") for c in backend.state_changes],
        "initial_orders": [o.model_dump(mode="json") for o in record.initial_orders],
        "final_orders": [
            o.model_dump(mode="json") for o in capture_orders(backend, record.order_ids)
        ],
    }


def make_live_executor(
    *,
    loaded: LoadedVersion,
    settings: AnthropicSettings,
    meter: CostMeter,
    live: LiveSettings,
    client_factory: ClientFactory | None = None,
) -> TrialExecutor:
    """Build the trial executor for a live run. `client_factory=None` means the real provider."""
    config = loaded.config
    if meter.model != config.model:
        raise ValueError("the cost meter is budgeted for a different model than the version")
    source = live_source(client_factory)
    factory = client_factory if client_factory is not None else anthropic_client_factory
    check_destination(source, live.run_dir)  # raises StoragePolicyError for a non-provider source
    trials_dir = live.run_dir / "trials"

    def write(name: str, payload: dict[str, Any]) -> bool:
        return write_sanitized_json(
            payload,
            trials_dir / name,
            known_secrets=live.known_secrets,
            truncation_key="truncated",
        )

    def base(case: CaseSpec, index: int, key: str) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "run_id": live.run_id,
            "source": source,
            "case_id": case.id,
            "trial_index": index,
            "version": loaded.version,
            "config_sha256": loaded.config_sha256,
            "model": config.model,
            "requests_sent": meter.requests_for(key),
            "calls": [c.model_dump(mode="json") for c in meter.calls_for(key)],
        }

    def response_model_errors(record: TrialRecord) -> list[TrialError]:
        agent = _agent_result(record.outcome)
        if agent is not None and any(r.model != config.model for r in agent.responses):
            # Never a silent fallback: the model that answered is not the model that was configured.
            return [TrialError(stage="evidence", code="response_model_mismatch")]
        return []

    def trace_codes(key: str) -> Callable[[Trace, Outcome], list[str]]:
        def check(trace: Trace, outcome: Outcome) -> list[str]:
            codes: list[str] = []
            agents = [
                s for s in trace.spans if s.kind is SpanKind.AGENT and s.parent_span_id is None
            ]
            root = agents[0].span_id if len(agents) == 1 else None
            llm_spans = [s for s in trace.spans if s.kind is SpanKind.LLM]
            if any(s.parent_span_id != root for s in llm_spans):
                codes.append("trace_llm_span_orphaned")
            if len(llm_spans) != meter.requests_for(key):
                codes.append("trace_llm_span_count_mismatch")
            return codes

        return check

    def persist(key: str) -> Callable[[TrialRecord], list[TrialError]]:
        def run(record: TrialRecord) -> list[TrialError]:
            extra = response_model_errors(record)
            errors = [*record.errors, *extra]
            name = f"{key}.json"
            try:
                agent_partial = _agent_result(record.outcome)
                payload = {
                    **base(record.case, record.trial_index, key),
                    "errors": [e.model_dump(mode="json") for e in errors],
                    "evaluation": _dump(record.evaluation),
                    "evidence": _dump(record.evidence),
                    "agent_partial": None if record.evidence is not None else _dump(agent_partial),
                    "ledger": _ledger(record),
                    "trace": _dump(record.trace),
                }
                write(name, payload)
                return extra
            except Exception:
                # Evidence could not be kept: stop spending, then try a minimal record.
                meter.halt("evidence_persist_failed")
                extra.append(TrialError(stage="evidence", code="evidence_persist_failed"))
                try:
                    write(
                        f"{key}.fallback.json",
                        {**base(record.case, record.trial_index, key), "ledger": _ledger(record)},
                    )
                except Exception:
                    pass  # nothing more can be saved safely; the failure is already recorded
                return extra

        return run

    def abort(key: str) -> Callable[[TrialRecord], None]:
        def run(record: TrialRecord) -> None:
            write(
                f"{key}.interrupted.json",
                {**base(record.case, record.trial_index, key), "ledger": _ledger(record)},
            )

        return run

    def execute(case: CaseSpec, trial_index: int) -> TrialAttempt:
        key = trial_key(case.id, trial_index)
        if meter.refusal_reason() is not None:  # not even one more request fits: spend nothing
            return TrialAttempt(errors=(TrialError(stage="setup", code="budget_exhausted"),))

        def make_llm(case: CaseSpec, index: int, tracer: Tracer) -> LLMClient:
            return MeteredLLMClient(factory(settings, tracer), meter, key)

        kit = TrialKit(
            source=source,
            suite_id=REFUND_SUITE.id,
            config=config,
            make_llm=make_llm,
            allow_llm_spans=True,
            extra_trace_codes=trace_codes(key),
            persist=persist(key),
            on_abort=abort(key),
        )
        return run_trial(case, trial_index, kit)

    return execute


__all__ = [
    "PROVIDER_SOURCE",
    "SCRIPTED_SOURCE",
    "ClientFactory",
    "LiveSettings",
    "StoragePolicyError",
    "anthropic_client_factory",
    "live_source",
    "make_live_executor",
    "trial_key",
]
