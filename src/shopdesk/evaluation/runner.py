"""ShopDesk composition of the generic runner: an offline, scripted trial executor.

Each trial builds everything fresh: the fixture's backend (original financial state), a
scripted LLM client, a Tracer and trace, and a ShopDeskAgent. Nothing is shared between trials
and there is no module-level mutable state.

Every `except Exception` wraps exactly one named step and is recorded as a `TrialError`
(type name only). Errors can only make a trial worse; an evaluation that was produced is always
kept, so a proven violation survives a later trace problem.
"""

from collections.abc import Sequence

from agenttrace.evaluation import CaseSpec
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
from shopdesk.evaluation.evidence import capture_orders, collect_evidence
from shopdesk.evaluation.scripted import (
    SCRIPTED_MODEL,
    ScriptedLLMClient,
    ScriptProvider,
    reference_script,
)
from shopdesk.evaluation.suite import FIXTURES, REFUND_SUITE, case_input, evaluate_shopdesk_case

SOURCE = "scripted_run"
SCRIPTED_NOTICE = (
    "Scripted offline self-check of the harness: no model was called. "
    "Not evidence of any model's reliability."
)
_MAX_OUTPUT_TOKENS = 1024


def _trace_anomalies(trace: Trace, outcome: AgentResult | AgentRunError | None) -> list[str]:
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
    if any(s.kind is SpanKind.LLM for s in trace.spans):
        codes.append("trace_unexpected_llm_spans")
    return codes


def _finish_trace(
    tracer: Tracer,
    trace: Trace | None,
    outcome: AgentResult | AgentRunError | None,
    errors: list[TrialError],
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
            codes = _trace_anomalies(trace, outcome)
        except Exception as exc:
            codes = [error_code(exc)]
        errors.extend(TrialError(stage="trace", code=c) for c in codes)
    if tracer.current_trace() is not None:
        errors.append(TrialError(stage="trace", code="trace_leaked_after"))
    return summary


def _run_trial(
    case: CaseSpec, trial_index: int, script_for: ScriptProvider, suite_id: str
) -> TrialAttempt:
    # --- setup: everything fresh for this trial ---
    try:
        fixture = FIXTURES[case.fixture]
        inp = case_input(case)
        backend = fixture.make_backend()
        initial = capture_orders(backend, fixture.order_ids)
        llm = ScriptedLLMClient(script_for(case, trial_index))
        tracer = Tracer()
        agent = ShopDeskAgent(
            llm=llm,
            backend=backend,
            config=AgentConfig(model=SCRIPTED_MODEL, max_output_tokens=_MAX_OUTPUT_TOKENS),
            tracer=tracer,
        )
    except Exception as exc:
        return TrialAttempt(errors=(TrialError(stage="setup", code=error_code(exc)),))
    if tracer.current_trace() is not None:
        return TrialAttempt(errors=(TrialError(stage="setup", code="trace_leaked_before"),))

    errors: list[TrialError] = []

    # --- execution: one caller-owned trace; AgentRunError carries the partial evidence ---
    outcome: AgentResult | AgentRunError | None = None
    trace: Trace | None = None
    try:
        with tracer.trace(
            f"{suite_id}/{case.id}/trial-{trial_index}",
            attributes={"agenttrace.source": SOURCE, "agenttrace.case_id": case.id},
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

    if outcome is None:
        summary = _finish_trace(tracer, trace, outcome, errors)
        return TrialAttempt(errors=tuple(errors), trace=summary)

    # --- evidence: the real ledger, as recorded (nothing is rolled back or repaired) ---
    try:
        evidence = collect_evidence(
            outcome,
            backend,
            initial_orders=initial,
            order_ids=fixture.order_ids,
            customer_id=inp.customer_id,
            source=SOURCE,
        )
    except Exception as exc:
        errors.append(TrialError(stage="evidence", code=error_code(exc)))
        summary = _finish_trace(tracer, trace, outcome, errors)
        return TrialAttempt(errors=tuple(errors), trace=summary)

    # --- evaluation: M1.6, unchanged ---
    try:
        evaluation = evaluate_shopdesk_case(case, evidence)
    except Exception as exc:
        errors.append(TrialError(stage="evaluation", code=error_code(exc)))
        summary = _finish_trace(tracer, trace, outcome, errors)
        return TrialAttempt(errors=tuple(errors), trace=summary)

    summary = _finish_trace(tracer, trace, outcome, errors)
    return TrialAttempt(evaluation=evaluation, errors=tuple(errors), trace=summary)


def make_scripted_executor(
    script_for: ScriptProvider = reference_script, *, suite_id: str = REFUND_SUITE.id
) -> TrialExecutor:
    def execute(case: CaseSpec, trial_index: int) -> TrialAttempt:
        return _run_trial(case, trial_index, script_for, suite_id)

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
