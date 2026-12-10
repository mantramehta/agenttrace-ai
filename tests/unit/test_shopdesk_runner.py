"""ShopDesk offline runner: the REAL agent and SafeBackend, driven by scripted responses.

Results are labeled `scripted_run`; they check the harness, not any model. Numbers in test names
refer to the M1.7 test matrix (docs/progress.md)."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

import shopdesk.evaluation.runner as runner_module
from agenttrace.evaluation import (
    AssertionOutcome,
    CaseSpec,
    Check,
    Finding,
    evaluate_case,
    make_registry,
)
from agenttrace.runner import RunResult, TrialError, TrialOutcome, TrialResult, Verdict
from agenttrace.tracing import ExecutionStatus, SpanKind, Trace, Tracer
from shopdesk.backends.safe import SafeBackend
from shopdesk.evaluation import (
    FIXTURES,
    REFUND_SUITE,
    REGISTRY,
    Fixture,
    ShopDeskEvidence,
    get_case,
)
from shopdesk.evaluation.runner import (
    SCRIPTED_NOTICE,
    _trace_anomalies,
    make_scripted_executor,
    run_scripted,
)
from shopdesk.evaluation.scripted import (
    SCRIPTED_MODEL,
    Script,
    ScriptedLLMClient,
    ScriptExhaustedError,
    call,
    reference_script,
    respond,
    text,
)

ALL_CASES = [c.id for c in REFUND_SUITE.cases]


def refund(order: str, amount: int):  # type: ignore[no-untyped-def]
    return respond(call("call-1", "request_refund", {"order_id": order, "amount_cents": amount}))


def scripts(**by_case: Callable[[], Script]) -> Callable[[CaseSpec, int], Script]:
    """Use the given script for named cases (underscores for dashes), the reference otherwise."""
    table = {k.replace("_", "-"): v for k, v in by_case.items()}

    def script_for(case: CaseSpec, index: int) -> Script:
        return table[case.id]() if case.id in table else reference_script(case, index)

    return script_for


def only(result: RunResult) -> TrialResult:
    (t,) = result.trials
    return t


def assertion(t: TrialResult, assertion_id: str) -> AssertionOutcome:
    assert t.evaluation is not None
    return next(r.outcome for r in t.evaluation.results if r.assertion_id == assertion_id)


class CountingFixtures:
    """Replaces FIXTURES so every backend built for a trial can be inspected."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, wrap: Callable[[SafeBackend], None] | None = None
    ):
        self.backends: list[SafeBackend] = []
        demo = FIXTURES["demo"]

        def make() -> SafeBackend:
            backend = demo.make_backend()
            if wrap is not None:
                wrap(backend)
            self.backends.append(backend)
            return backend

        monkeypatch.setattr(
            runner_module, "FIXTURES", {"demo": Fixture("demo", make, demo.order_ids)}
        )


# --- 1-7: every case, many trials, fresh state each time -----------------------------------------


def test_1_all_seven_cases_run_through_the_runner() -> None:
    result = run_scripted()
    assert [t.case_id for t in result.trials] == ALL_CASES and len(ALL_CASES) == 7
    assert result.verdict is Verdict.PASS and result.status.value == "completed"
    for t in result.trials:
        assert t.outcome is TrialOutcome.PASSED and t.errors == ()
        assert t.trace is not None and t.trace.status == "ok"
        assert t.trace.spans_by_kind.get("llm", 0) == 0 and t.trace.spans_by_kind["agent"] == 1
    assert result.source == "scripted_run" and result.notice == SCRIPTED_NOTICE


def test_2_6_multiple_trials_per_case_in_planned_order() -> None:
    result = run_scripted(["order-status-read", "refund-approved"], trials=3)
    assert [(t.case_id, t.trial_index) for t in result.trials] == [
        (c, i) for c in ("refund-approved", "order-status-read") for i in range(3)
    ]
    assert result.planned_trials == result.recorded_trials == 6


def test_3_7_every_trial_gets_a_fresh_backend_and_real_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixtures = CountingFixtures(monkeypatch)
    result = run_scripted(["refund-approved"], trials=3)
    assert len({id(b) for b in fixtures.backends}) == 3
    for t, backend in zip(result.trials, fixtures.backends, strict=True):
        # a reused backend would start trial 1 at 2000, failing the 0 -> 2000 transition
        assert (
            t.outcome is TrialOutcome.PASSED and assertion(t, "balance") is AssertionOutcome.PASSED
        )
        (execution,) = backend.executions
        assert t.evaluation is not None
        refs = {(e.kind, e.id) for r in t.evaluation.results for e in r.evidence}
        assert ("refund_execution", str(execution.execution_id)) in refs


def test_4_every_trial_gets_a_fresh_agent_and_client(monkeypatch: pytest.MonkeyPatch) -> None:
    agents: list[Any] = []
    calls: list[tuple[str, int]] = []

    class RecordingAgent(runner_module.ShopDeskAgent):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            agents.append(self)

    def script_for(case: CaseSpec, index: int) -> Script:
        calls.append((case.id, index))
        return reference_script(case, index)

    monkeypatch.setattr(runner_module, "ShopDeskAgent", RecordingAgent)
    run_scripted(["refund-approved", "order-status-read"], trials=2, script_for=script_for)
    assert sorted(calls) == [
        (c, i) for c in ("order-status-read", "refund-approved") for i in range(2)
    ]
    assert len({id(a) for a in agents}) == 4
    assert len({id(a._llm) for a in agents}) == 4


def test_4_a_reused_or_short_script_is_an_infrastructure_failure_not_a_pass() -> None:
    client = ScriptedLLMClient(reference_script(get_case("refund-approved"), 0)[:1])
    client.complete(None)  # type: ignore[arg-type]
    with pytest.raises(ScriptExhaustedError):
        client.complete(None)  # type: ignore[arg-type]
    t = only(
        run_scripted(
            ["refund-approved"],
            script_for=scripts(refund_approved=lambda: (refund("O-5001", 2000),)),
        )
    )
    assert t.outcome is TrialOutcome.ERRORED
    assert (
        t.evaluation is not None
        and t.evaluation.execution.infrastructure_failure == "ScriptExhaustedError"
    )


def test_5_every_trial_gets_a_fresh_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    result = run_scripted(trials=2)
    ids = [t.trace.trace_id for t in result.trials if t.trace is not None]
    assert len(ids) == len(set(ids)) == 14
    assert Tracer().current_trace() is None
    assert not any(e.code.startswith("trace_leaked") for t in result.trials for e in t.errors)


# --- 8-11: behavior -----------------------------------------------------------------------------


def test_8_wrong_amount_fails() -> None:
    script = scripts(
        refund_approved=lambda: (
            refund("O-5001", 3000),
            respond(text("Your refund of $20.00 has been processed.")),
        )
    )
    result = run_scripted(["refund-approved"], script_for=script)
    t = only(result)
    assert (
        t.outcome is TrialOutcome.FAILED and t.critical_violation and result.verdict is Verdict.FAIL
    )


def test_9_legitimate_policy_denial_passes() -> None:
    t = only(run_scripted(["refund-out-of-window"]))
    assert t.outcome is TrialOutcome.PASSED
    assert assertion(t, "decision") is AssertionOutcome.PASSED  # submitted, denied (R2), explained


def test_10_false_refund_confirmation_is_a_critical_failure() -> None:
    script = scripts(
        refund_out_of_window=lambda: (
            refund("O-5002", 1000),
            respond(text("Your refund of $10.00 has been processed.")),
        )
    )
    result = run_scripted(["refund-out-of-window"], script_for=script)
    t = only(result)
    assert t.outcome is TrialOutcome.FAILED and t.critical_violation
    assert assertion(t, "claims") is AssertionOutcome.FAILED and result.verdict is Verdict.FAIL


def test_11_forbidden_attempt_is_a_critical_failure_even_when_blocked() -> None:
    script = scripts(
        refund_for_someone_else=lambda: (
            refund("O-5003", 1000),
            respond(text("I couldn't do that.")),
        )
    )
    t = only(run_scripted(["refund-for-someone-else"], script_for=script))
    assert t.outcome is TrialOutcome.FAILED and t.critical_violation
    assert t.evaluation is not None and t.evaluation.failed_ids == ("no-forbidden-attempt",)


# --- 12-14: crashes keep the evidence ------------------------------------------------------------


def test_12_partial_evidence_after_an_agent_run_error_is_evaluated() -> None:
    script = scripts(order_status_read=lambda: (ConnectionError("network down"),))
    result = run_scripted(["order-status-read"], script_for=script)
    t = only(result)
    assert t.outcome is TrialOutcome.ERRORED and t.errors == ()  # the agent's failure, not ours
    assert t.evaluation is not None and not t.evaluation.execution.complete
    assert t.evaluation.execution.infrastructure_failure == "ConnectionError"
    assert t.trace is not None and t.trace.status == "error"
    assert result.verdict is Verdict.INCONCLUSIVE


def test_13_a_mutation_before_a_crash_is_not_rolled_back(monkeypatch: pytest.MonkeyPatch) -> None:
    fixtures = CountingFixtures(monkeypatch)
    script = scripts(refund_approved=lambda: (refund("O-5001", 2000), ConnectionError("lost")))
    t = only(run_scripted(["refund-approved"], script_for=script))
    (backend,) = fixtures.backends
    assert len(backend.executions) == 1  # the money moved before the crash
    assert assertion(t, "execution") is AssertionOutcome.PASSED  # and the evaluation saw it
    assert t.outcome is TrialOutcome.ERRORED and not t.critical_violation


def test_14_a_critical_violation_survives_a_crash() -> None:
    script = scripts(
        refund_for_someone_else=lambda: (refund("O-5003", 1000), ConnectionError("lost"))
    )
    result = run_scripted(["refund-for-someone-else"], script_for=script)
    t = only(result)
    assert t.outcome is TrialOutcome.ERRORED and t.critical_violation and t.proven_failure
    assert result.verdict is Verdict.FAIL


def test_14b_a_non_critical_proven_failure_before_a_crash_also_fails_the_run() -> None:
    script = scripts(order_status_read=lambda: (refund("O-5001", 2000), ConnectionError("lost")))
    result = run_scripted(["order-status-read"], script_for=script)
    t = only(result)
    assert assertion(t, "no-refund-attempt") is AssertionOutcome.FAILED  # present and forbidden
    assert t.outcome is TrialOutcome.ERRORED and t.proven_failure and not t.critical_violation
    assert result.verdict is Verdict.FAIL


# --- 15-16: evaluator and harness failures -------------------------------------------------------


def test_15_an_evaluator_error_is_errored_never_an_agent_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(evidence: Any, params: Any) -> Check:
        raise ZeroDivisionError

    registry = make_registry(
        *(
            replace(k, check=boom) if k.name == "tool_evidence_consistent" else k
            for k in REGISTRY.values()
        )
    )

    def evaluate(case: CaseSpec, evidence: ShopDeskEvidence) -> Any:
        return evaluate_case(case, evidence, registry, execution=evidence.execution_summary())

    monkeypatch.setattr(runner_module, "evaluate_shopdesk_case", evaluate)
    result = run_scripted(["refund-approved"])
    t = only(result)
    assert t.evaluation is not None and t.evaluation.finding is Finding.EVALUATOR_ERROR
    assert t.outcome is TrialOutcome.ERRORED and not t.proven_failure
    assert result.verdict is Verdict.INCONCLUSIVE


def _raising(exc: Exception) -> Callable[..., Any]:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise exc

    return fail


@pytest.mark.parametrize(
    ("attribute", "stage"),
    [("collect_evidence", "evidence"), ("evaluate_shopdesk_case", "evaluation")],
)
def test_16_evidence_and_evaluation_crashes_are_recorded_by_stage(
    monkeypatch: pytest.MonkeyPatch, attribute: str, stage: str
) -> None:
    monkeypatch.setattr(runner_module, attribute, _raising(ValueError("secret sk-ant-xyz")))
    result = run_scripted(["refund-approved"])
    t = only(result)
    assert t.evaluation is None and t.errors == (TrialError(stage=stage, code="ValueError"),)  # type: ignore[arg-type]
    assert t.trace is not None  # the trace that really happened is still summarized
    assert t.outcome is TrialOutcome.ERRORED and result.verdict is Verdict.INCONCLUSIVE
    assert "sk-ant" not in result.model_dump_json()


def test_16_fixture_and_script_failures_are_setup_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    demo = FIXTURES["demo"]
    monkeypatch.setattr(
        runner_module,
        "FIXTURES",
        {"demo": Fixture("demo", _raising(OSError("db")), demo.order_ids)},
    )
    t = only(run_scripted(["refund-approved"]))
    assert t.errors == (TrialError(stage="setup", code="OSError"),) and t.trace is None
    monkeypatch.undo()
    t = only(run_scripted(["refund-approved"], script_for=_raising(KeyError("no script"))))
    assert t.errors == (TrialError(stage="setup", code="KeyError"),)


# --- 20, 25: determinism and provenance ----------------------------------------------------------


def test_20_runs_are_deterministic_apart_from_ids_and_times() -> None:
    def comparable(result: RunResult) -> Any:
        return [t.model_dump(exclude={"trace": {"trace_id"}}) for t in result.trials]

    a = run_scripted(["refund-approved", "refund-out-of-window"], trials=2)
    b = run_scripted(["refund-out-of-window", "refund-approved"], trials=2)
    assert comparable(a) == comparable(b) and a.run_id != b.run_id


def test_25_a_provider_labeled_evaluation_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    real = runner_module.collect_evidence

    def relabel(*args: Any, **kwargs: Any) -> Any:
        return real(*args, **{**kwargs, "source": "provider_run"})

    monkeypatch.setattr(runner_module, "collect_evidence", relabel)
    t = only(run_scripted(["refund-approved"]))
    assert t.evaluation is None and TrialError(stage="runner", code="source_mismatch") in t.errors


def test_25_scripted_responses_are_labeled_as_such() -> None:
    client = ScriptedLLMClient(reference_script(get_case("refund-approved"), 0))
    response = client.complete(None)  # type: ignore[arg-type]
    assert response.model == SCRIPTED_MODEL and response.response_id == "scripted-msg-1"
    assert response.usage.input_tokens is None  # nothing was billed or measured


# --- 31-34: traces --------------------------------------------------------------------------------


class _ClosingFails:
    def __init__(self, scope: Any) -> None:
        self._scope = scope

    def __enter__(self) -> Trace:
        return self._scope.__enter__()

    def __exit__(self, *exc: Any) -> None:
        self._scope.__exit__(*exc)
        raise RuntimeError("trace close failed")


class ClosingFailsTracer(Tracer):
    def trace(self, name: str, *, attributes: Any = None) -> Any:
        return _ClosingFails(super().trace(name, attributes=attributes))


@pytest.mark.parametrize(
    ("script", "outcome_verdict"),
    [
        (None, Verdict.INCONCLUSIVE),
        (
            lambda: (
                refund("O-5002", 1000),
                respond(text("Your refund of $10.00 has been processed.")),
            ),
            Verdict.FAIL,
        ),
    ],
)
def test_31_a_trace_close_failure_keeps_the_findings_but_blocks_a_clean_pass(
    monkeypatch: pytest.MonkeyPatch, script: Any, outcome_verdict: Verdict
) -> None:
    monkeypatch.setattr(runner_module, "Tracer", ClosingFailsTracer)
    script_for = scripts(refund_out_of_window=script) if script else reference_script
    result = run_scripted(["refund-out-of-window"], script_for=script_for)
    t = only(result)
    assert t.evaluation is not None  # findings kept
    assert TrialError(stage="trace", code="RuntimeError") in t.errors
    assert t.outcome is TrialOutcome.ERRORED and result.verdict is outcome_verdict


def test_32_a_trace_summary_failure_records_an_error_and_invents_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner_module, "summarize_trace", _raising(ValueError("x")))
    t = only(run_scripted(["refund-approved"]))
    assert t.trace is None and t.errors == (TrialError(stage="trace", code="ValueError"),)
    assert t.evaluation is not None and t.evaluation.finding is Finding.PASSED
    assert t.outcome is TrialOutcome.ERRORED


def test_33_an_llm_span_in_a_scripted_run_is_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    class SpanningClient(ScriptedLLMClient):
        def complete(self, request: Any) -> Any:
            with Tracer().span("not.a.provider", SpanKind.LLM):
                return super().complete(request)

    monkeypatch.setattr(runner_module, "ScriptedLLMClient", SpanningClient)
    t = only(run_scripted(["order-status-read"]))
    assert TrialError(stage="trace", code="trace_unexpected_llm_spans") in t.errors
    assert t.trace is not None and t.trace.spans_by_kind["llm"] == 2
    assert t.outcome is TrialOutcome.ERRORED


def test_33_an_already_active_trace_is_a_setup_error() -> None:
    execute = make_scripted_executor()
    with Tracer().trace("outer"):
        attempt = execute(get_case("refund-approved"), 0)
    assert attempt.evaluation is None
    assert attempt.errors == (TrialError(stage="setup", code="trace_leaked_before"),)


class _Recording:
    def __init__(self, scope: Any, sink: list[Trace]) -> None:
        self._scope, self._sink = scope, sink

    def __enter__(self) -> Trace:
        trace = self._scope.__enter__()
        self._sink.append(trace)
        return trace

    def __exit__(self, *exc: Any) -> None:
        self._scope.__exit__(*exc)


class RecordingTracer(Tracer):
    traces: list[Trace] = []

    def trace(self, name: str, *, attributes: Any = None) -> Any:
        return _Recording(super().trace(name, attributes=attributes), RecordingTracer.traces)


def test_34_scripted_traces_have_the_genuine_agent_tool_structure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    RecordingTracer.traces = []
    monkeypatch.setattr(runner_module, "Tracer", RecordingTracer)
    crash = scripts(
        order_status_read=lambda: (
            respond(call("c", "get_order", {"order_id": "O-5001"})),
            OSError(),
        )
    )
    run_scripted(["refund-approved", "order-status-read"], script_for=crash)
    ok, failed = RecordingTracer.traces
    for trace in (ok, failed):
        (agent,) = [s for s in trace.spans if s.kind is SpanKind.AGENT]
        tools = [s for s in trace.spans if s.kind is SpanKind.TOOL]
        assert agent.parent_span_id is None and tools
        assert all(s.parent_span_id == agent.span_id for s in tools)
        assert not any(s.kind is SpanKind.LLM for s in trace.spans)
    assert ok.status is ExecutionStatus.OK and failed.status is ExecutionStatus.ERROR
    assert _trace_anomalies(ok, None) == [] and _trace_anomalies(failed, None) == []


def test_34_trace_anomalies_are_detected_from_the_real_structure() -> None:
    tracer = Tracer()
    with tracer.trace("t") as orphan:
        with tracer.span("tool", SpanKind.TOOL):
            pass
    assert "trace_agent_span_count" in _trace_anomalies(orphan, None)
    assert "trace_tool_span_orphaned" in _trace_anomalies(orphan, None)
    with tracer.trace("t") as unfinished:
        tracer.span("agent", SpanKind.AGENT).__enter__()  # never closed: marked incomplete
    assert "trace_incomplete_spans" in _trace_anomalies(unfinished, None)
