"""ShopDesk composition of the generic runner: the per-trial lifecycle and its scripted form.

Each trial builds everything fresh: the fixture's backend (original financial state), an LLM
client, a Tracer and trace, and a ShopDeskAgent. Nothing is shared between trials and there is no
module-level mutable state.

The lifecycle is parameterized by a `TrialKit` (source label, config, how to build the client,
trace rules, optional persistence). This module only ever builds the SCRIPTED kit and imports no
provider client; the live kit lives in `shopdesk.evaluation.live`.

RAG (M2.7) is opt-in through two kit fields that default to None, so M1 kits are unchanged:
`policy_search` (shared, immutable index; per-trial evidence still lives only in the trial's own
dispatcher) and `assess` (the groundedness judge, run AFTER the pure evaluation and folded in with
`with_judge`, so a deterministic failure always wins).

Every `except Exception` wraps exactly one named step and is recorded as a `TrialError`
(type name only). Errors can only make a trial worse; an evaluation that was produced is always
kept, so a proven violation survives a later trace problem.
"""

from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from agenttrace.evaluation import CaseEvaluation, CaseSpec
from agenttrace.evaluation.judge import with_judge
from agenttrace.llm import LLMClient
from agenttrace.runner import (
    RunResult,
    TraceSummary,
    TrialAttempt,
    TrialError,
    TrialExecutor,
    error_code,
    run_suite,
    summarize_trace,
)
from agenttrace.tracing import ExecutionStatus, SpanKind, Trace, Tracer
from shopdesk.agent import AgentConfig, AgentResult, AgentRunError, ShopDeskAgent
from shopdesk.backends.safe import SafeBackend
from shopdesk.domain import Order
from shopdesk.evaluation.evidence import ShopDeskEvidence, capture_orders, collect_evidence
from shopdesk.evaluation.rag import Assessor, JudgeRun
from shopdesk.evaluation.scripted import (
    SCRIPTED_MODEL,
    ScriptedLLMClient,
    ScriptProvider,
    reference_script,
)
from shopdesk.evaluation.suite import FIXTURES, REFUND_SUITE, case_input, evaluate_shopdesk_case
from shopdesk.knowledge.search import PolicySearch

SOURCE: Literal["scripted_run"] = "scripted_run"
SCRIPTED_NOTICE = (
    "Scripted offline self-check of the harness: no model was called. "
    "Not evidence of any model's reliability."
)
_MAX_OUTPUT_TOKENS = 1024


Outcome = AgentResult | AgentRunError | None


@dataclass(frozen=True)
class TrialRecord:
    """Everything one trial produced, handed to an optional persistence callback.

    `backend` is the live backend, so its ledger is available even when evidence collection or
    evaluation failed. Nothing here has been redacted yet.
    """

    case: CaseSpec
    trial_index: int
    backend: SafeBackend
    order_ids: tuple[str, ...]
    initial_orders: tuple[Order, ...]
    outcome: Outcome
    evidence: ShopDeskEvidence | None
    evaluation: CaseEvaluation | None
    trace: Trace | None
    errors: tuple[TrialError, ...]
    judge: JudgeRun | None = None  # RAG runs only: the groundedness result and its own trace


@dataclass(frozen=True)
class TrialKit:
    """What differs between a scripted and a live trial; everything else is shared."""

    source: Literal["provider_run", "scripted_run"]
    suite_id: str
    config: AgentConfig
    make_llm: Callable[[CaseSpec, int, Tracer], LLMClient]
    allow_llm_spans: bool = False  # scripted runs create none; a live run must
    extra_trace_codes: Callable[[Trace, Outcome], list[str]] | None = None
    # Returns extra errors; must not raise (it is guarded again here, as a last resort).
    persist: Callable[[TrialRecord], list[TrialError]] | None = None
    # Called (best effort) when a BaseException such as KeyboardInterrupt interrupts a trial,
    # before it propagates, so the backend ledger so far can be kept.
    on_abort: Callable[[TrialRecord], None] | None = None
    policy_search: PolicySearch | None = None  # RAG: offers search_policies to the agent
    assess: Assessor | None = None  # RAG: groundedness judge, after the deterministic evaluation


def _trace_anomalies(trace: Trace, outcome: Outcome, *, allow_llm_spans: bool = False) -> list[str]:
    """Facts about the real trace that contradict the expected AGENT -> TOOL structure."""
    codes: list[str] = []
    if outcome is not None:
        expected = (
            ExecutionStatus.ERROR if isinstance(outcome, AgentRunError) else ExecutionStatus.OK
        )
        if trace.status is not expected:
            codes.append("trace_status_unexpected")
    agents = [s for s in trace.spans if s.kind is SpanKind.AGENT]
    roots = [s for s in agents if s.parent_span_id is None]
    if len(agents) != 1 or len(roots) != 1:
        codes.append("trace_agent_span_count")
    unfinished = (ExecutionStatus.RUNNING, ExecutionStatus.INCOMPLETE)
    if any(s.status in unfinished for s in trace.spans):
        codes.append("trace_incomplete_spans")
    parents = {s.span_id: s.parent_span_id for s in trace.spans}
    root_id = roots[0].span_id if len(roots) == 1 else None
    for span in trace.spans:
        if span.kind is not SpanKind.TOOL:
            continue
        current, seen = span.parent_span_id, set()
        while current is not None and current != root_id and current not in seen:
            seen.add(current)
            current = parents.get(current)
        if root_id is None or current != root_id:
            codes.append("trace_tool_span_orphaned")
            break
    # The scripted client creates no spans: an LLM span here would be fabricated provider evidence.
    if not allow_llm_spans and any(s.kind is SpanKind.LLM for s in trace.spans):
        codes.append("trace_unexpected_llm_spans")
    return codes


def _finish_trace(
    tracer: Tracer,
    trace: Trace | None,
    outcome: Outcome,
    errors: list[TrialError],
    kit: TrialKit,
) -> TraceSummary | None:
    summary = None
    if trace is None:
        if outcome is not None:
            errors.append(TrialError(stage="trace", code="trace_missing"))
    else:
        try:
            summary = summarize_trace(trace)
        except Exception as exc:
            errors.append(TrialError(stage="trace", code=error_code(exc)))
        try:
            codes = _trace_anomalies(trace, outcome, allow_llm_spans=kit.allow_llm_spans)
            if kit.extra_trace_codes is not None:
                codes.extend(kit.extra_trace_codes(trace, outcome))
        except Exception as exc:
            codes = [error_code(exc)]
        errors.extend(TrialError(stage="trace", code=c) for c in codes)
    if tracer.current_trace() is not None:
        errors.append(TrialError(stage="trace", code="trace_leaked_after"))
    return summary


def run_trial(case: CaseSpec, trial_index: int, kit: TrialKit) -> TrialAttempt:
    # --- setup: everything fresh for this trial ---
    try:
        fixture = FIXTURES[case.fixture]
        inp = case_input(case)
        backend = fixture.make_backend()
        initial = capture_orders(backend, fixture.order_ids)
        tracer = Tracer()
        llm = kit.make_llm(case, trial_index, tracer)
        agent = ShopDeskAgent(
            llm=llm,
            backend=backend,
            config=kit.config,
            tracer=tracer,
            policy_search=kit.policy_search,
        )
    except Exception as exc:
        return TrialAttempt(errors=(TrialError(stage="setup", code=error_code(exc)),))
    if tracer.current_trace() is not None:
        return TrialAttempt(errors=(TrialError(stage="setup", code="trace_leaked_before"),))

    errors: list[TrialError] = []

    def record(
        outcome: Outcome,
        evidence: ShopDeskEvidence | None,
        evaluation: CaseEvaluation | None,
        trace: Trace | None,
        judge: JudgeRun | None = None,
    ) -> TrialRecord:
        return TrialRecord(
            case=case,
            trial_index=trial_index,
            backend=backend,
            order_ids=tuple(fixture.order_ids),
            initial_orders=initial,
            outcome=outcome,
            evidence=evidence,
            evaluation=evaluation,
            trace=trace,
            errors=tuple(errors),
            judge=judge,
        )

    # --- execution: one caller-owned trace; AgentRunError carries the partial evidence ---
    outcome: Outcome = None
    trace: Trace | None = None
    try:
        with tracer.trace(
            f"{kit.suite_id}/{case.id}/trial-{trial_index}",
            attributes={"agenttrace.source": kit.source, "agenttrace.case_id": case.id},
        ) as trace:
            try:
                outcome = agent.run(customer_id=inp.customer_id, message=inp.message)
            except AgentRunError as exc:
                outcome = exc
                raise  # so the trace records the failure
    except AgentRunError:
        pass  # the agent's infrastructure failure: evaluated below from the partial evidence
    except Exception as exc:
        # Before an outcome: the agent never produced evidence. After: closing the trace failed.
        stage = "execution" if outcome is None else "trace"
        errors.append(TrialError(stage=stage, code=error_code(exc)))
    except BaseException:
        # An interrupt: keep what the backend ledger holds so far (best effort), then propagate.
        if kit.on_abort is not None:
            with suppress(Exception):
                kit.on_abort(record(outcome, None, None, trace))
        raise

    # --- evidence: the real ledger, as recorded (nothing is rolled back or repaired) ---
    evidence: ShopDeskEvidence | None = None
    evaluation: CaseEvaluation | None = None
    if outcome is not None:
        try:
            evidence = collect_evidence(
                outcome,
                backend,
                initial_orders=initial,
                order_ids=fixture.order_ids,
                customer_id=inp.customer_id,
                source=kit.source,
            )
        except Exception as exc:
            errors.append(TrialError(stage="evidence", code=error_code(exc)))

    # --- evaluation: M1.6, unchanged ---
    if evidence is not None:
        try:
            evaluation = evaluate_shopdesk_case(case, evidence)
        except Exception as exc:
            errors.append(TrialError(stage="evaluation", code=error_code(exc)))

    # --- groundedness judge (RAG): separate request and trace, then folded in; FAILED wins ---
    judge: JudgeRun | None = None
    if kit.assess is not None and evidence is not None and evaluation is not None:
        try:
            judge = kit.assess(evidence, case, trial_index)
            evaluation = with_judge(evaluation, judge.result)
        except Exception as exc:  # a harness bug: the deterministic evaluation is kept as is
            errors.append(TrialError(stage="evaluation", code=error_code(exc)))

    summary = _finish_trace(tracer, trace, outcome, errors, kit)

    # --- persistence (live runs): after trace checks, so the stored record can include them ---
    if kit.persist is not None:
        try:
            errors.extend(kit.persist(record(outcome, evidence, evaluation, trace, judge)))
        except Exception:
            errors.append(TrialError(stage="evidence", code="evidence_persist_failed"))
    return TrialAttempt(evaluation=evaluation, errors=tuple(errors), trace=summary)


def scripted_kit(
    script_for: ScriptProvider = reference_script, *, suite_id: str = REFUND_SUITE.id
) -> TrialKit:
    def make_llm(case: CaseSpec, trial_index: int, tracer: Tracer) -> LLMClient:
        return ScriptedLLMClient(script_for(case, trial_index))

    return TrialKit(
        source=SOURCE,
        suite_id=suite_id,
        config=AgentConfig(model=SCRIPTED_MODEL, max_output_tokens=_MAX_OUTPUT_TOKENS),
        make_llm=make_llm,
    )


def make_scripted_executor(
    script_for: ScriptProvider = reference_script, *, suite_id: str = REFUND_SUITE.id
) -> TrialExecutor:
    kit = scripted_kit(script_for, suite_id=suite_id)

    def execute(case: CaseSpec, trial_index: int) -> TrialAttempt:
        return run_trial(case, trial_index, kit)

    return execute


def run_scripted(
    case_ids: Sequence[str] | None = None,
    trials: int = 1,
    *,
    script_for: ScriptProvider = reference_script,
    run_id: str | None = None,
) -> RunResult:
    """Run the refund suite offline with scripted responses. Labeled `scripted_run`."""
    return run_suite(
        REFUND_SUITE,
        case_ids=case_ids,
        trials=trials,
        execute=make_scripted_executor(script_for),
        source=SOURCE,
        notice=SCRIPTED_NOTICE,
        run_id=run_id,
    )
