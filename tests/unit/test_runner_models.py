"""Generic runner: trial outcomes, aggregation, result validation and the run loop (toy data).

Numbers in test names refer to the M1.7 test matrix (docs/progress.md)."""

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from agenttrace.evaluation import (
    AssertionKind,
    AssertionSpec,
    CaseEvaluation,
    CaseSpec,
    Check,
    ExecutionSummary,
    Finding,
    SuiteSpec,
    evaluate_case,
    make_registry,
)
from agenttrace.evaluation.models import AssertionOutcome
from agenttrace.runner import (
    MAX_TRIALS_PER_RUN,
    RunConfigError,
    RunResult,
    RunStatus,
    TrialAttempt,
    TrialError,
    TrialOutcome,
    TrialResult,
    Verdict,
    aggregate,
    exit_code,
    run_suite,
    trial_outcome,
)

NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
RUN_ID = "run-20260615t120000z-0123abcd"
SOURCE = "scripted_run"


def evaluation(
    case_id: str = "case-a",
    finding: Finding = Finding.PASSED,
    *,
    critical: bool = False,
    complete: bool = True,
    source: str = SOURCE,
    evaluator_error: bool = False,
) -> CaseEvaluation:
    return CaseEvaluation(
        case_id=case_id,
        finding=finding,
        critical_violation=critical,
        results=(),
        failed_ids=("x",) if finding is Finding.FAILED else (),
        insufficient_ids=(),
        error_ids=("e",) if finding is Finding.EVALUATOR_ERROR or evaluator_error else (),
        execution=ExecutionSummary(
            complete=complete,
            infrastructure_failure=None if complete else "ConnectionError",
            agent_status="completed" if complete else "infrastructure_failure",
            source=source,
        ),
    )


TRACE_ERR = TrialError(stage="trace", code="trace_incomplete_spans")


def trial(
    case_id: str = "case-a",
    index: int = 0,
    finding: Finding | None = Finding.PASSED,
    *,
    critical: bool = False,
    complete: bool = True,
    errors: tuple[TrialError, ...] = (),
) -> TrialResult:
    ev = (
        None
        if finding is None
        else evaluation(case_id, finding, critical=critical, complete=complete)
    )
    if ev is None and not errors:
        errors = (TrialError(stage="setup", code="KeyError"),)
    return TrialResult.from_attempt(case_id, index, TrialAttempt(evaluation=ev, errors=errors))


def run(trials: list[TrialResult], case_ids: tuple[str, ...], per_case: int = 1) -> RunResult:
    return RunResult.build(
        run_id=RUN_ID,
        suite_id="toy",
        source=SOURCE,
        notice="toy",
        case_ids=case_ids,
        trials_per_case=per_case,
        trials=trials,
        started_at=NOW,
        finished_at=NOW,
    )


# --- trial outcome (T1-T5) ----------------------------------------------------------------------

E = TrialOutcome.ERRORED


@pytest.mark.parametrize(
    ("finding", "complete", "errors", "critical", "expected"),
    [
        (None, True, (TrialError(stage="setup", code="KeyError"),), False, (E, False, False)),
        (Finding.FAILED, False, (), True, (E, True, True)),  # crash after a critical violation
        (Finding.FAILED, False, (), False, (E, False, True)),  # crash after a non-critical one
        (Finding.INCONCLUSIVE, False, (), False, (E, False, False)),
        (Finding.EVALUATOR_ERROR, True, (), False, (E, False, False)),
        (Finding.PASSED, True, (TRACE_ERR,), False, (E, False, False)),  # never a clean pass
        (Finding.FAILED, True, (TRACE_ERR,), True, (E, True, True)),
        (Finding.FAILED, True, (), True, (TrialOutcome.FAILED, True, True)),
        (Finding.FAILED, True, (), False, (TrialOutcome.FAILED, False, True)),
        (Finding.INCONCLUSIVE, True, (), False, (TrialOutcome.INCONCLUSIVE, False, False)),
        (Finding.PASSED, True, (), False, (TrialOutcome.PASSED, False, False)),
    ],
)
def test_trial_outcome_rules(
    finding: Finding | None,
    complete: bool,
    errors: tuple[TrialError, ...],
    critical: bool,
    expected: tuple[TrialOutcome, bool, bool],
) -> None:
    ev = (
        None
        if finding is None
        else evaluation(finding=finding, critical=critical, complete=complete)
    )
    assert trial_outcome(ev, errors) == expected


def test_a_failure_plus_an_evaluator_error_is_errored_with_the_failure_kept() -> None:
    # M1.6 reports this combination as finding `failed`; the evaluator bug must still show.
    ev = evaluation(finding=Finding.FAILED, critical=True, evaluator_error=True)
    assert trial_outcome(ev, ()) == (TrialOutcome.ERRORED, True, True)


def test_trial_keeps_both_the_evaluation_and_its_errors() -> None:
    t = trial(finding=Finding.FAILED, critical=True, errors=(TRACE_ERR,))
    assert t.evaluation is not None and t.errors == (TRACE_ERR,)
    assert t.outcome is TrialOutcome.ERRORED and t.critical_violation and t.proven_failure


def test_trial_result_rejects_outcomes_that_do_not_match_the_evidence() -> None:
    good = trial(finding=Finding.FAILED, critical=True)
    data = good.model_dump()
    for change in ({"outcome": "passed"}, {"critical_violation": False}, {"proven_failure": False}):
        with pytest.raises(ValidationError):
            TrialResult.model_validate({**data, **change})
    with pytest.raises(ValidationError):  # evaluation of another case
        TrialResult.model_validate({**data, "case_id": "case-b"})
    with pytest.raises(ValidationError):  # nothing at all happened
        TrialResult.model_validate({**data, "evaluation": None, "errors": ()})
    with pytest.raises(ValidationError):
        TrialAttempt()


# --- 17-19: aggregation, including mixed outcomes ------------------------------------------------

P, F, I = Finding.PASSED, Finding.FAILED, Finding.INCONCLUSIVE  # noqa: E741
CASES7 = tuple(f"case-{i}" for i in range(7))


def seven(*special: TrialResult) -> list[TrialResult]:
    """Trials for case-0..case-6: the given special trials first, the rest passed."""
    rest = [trial(c) for c in CASES7[len(special) :]]
    return [*special, *rest]


MIXED = [
    ("7 passed", seven(), RunStatus.COMPLETED, Verdict.PASS),
    ("1 failed", seven(trial("case-0", finding=F)), RunStatus.COMPLETED, Verdict.FAIL),
    (
        "errored + critical",
        seven(trial("case-0", finding=F, critical=True, complete=False)),
        RunStatus.COMPLETED,
        Verdict.FAIL,
    ),
    (
        "errored + non-critical proven failure",
        seven(trial("case-0", finding=F, complete=False)),
        RunStatus.COMPLETED,
        Verdict.FAIL,
    ),
    (
        "errored, nothing proven",
        seven(trial("case-0", finding=None)),
        RunStatus.COMPLETED,
        Verdict.INCONCLUSIVE,
    ),
    (
        "passing evaluation + trace error",
        seven(trial("case-0", errors=(TRACE_ERR,))),
        RunStatus.COMPLETED,
        Verdict.INCONCLUSIVE,
    ),
    (
        "failing evaluation + trace error",
        seven(trial("case-0", finding=F, errors=(TRACE_ERR,))),
        RunStatus.COMPLETED,
        Verdict.FAIL,
    ),
    (
        "1 inconclusive",
        seven(trial("case-0", finding=I)),
        RunStatus.COMPLETED,
        Verdict.INCONCLUSIVE,
    ),
    (
        "failed + errored + inconclusive",
        seven(
            trial("case-0", finding=F), trial("case-1", finding=None), trial("case-2", finding=I)
        ),
        RunStatus.COMPLETED,
        Verdict.FAIL,
    ),
    (
        "5 of 7, all passed",
        [trial(c) for c in CASES7[:5]],
        RunStatus.INCOMPLETE,
        Verdict.INCONCLUSIVE,
    ),
    ("0 recorded", [], RunStatus.INCOMPLETE, Verdict.INCONCLUSIVE),
    (
        "3 of 7, one failed",
        [trial("case-0"), trial("case-1", finding=F), trial("case-2")],
        RunStatus.INCOMPLETE,
        Verdict.FAIL,
    ),
]


@pytest.mark.parametrize(("label", "trials", "status", "verdict"), MIXED, ids=[m[0] for m in MIXED])
def test_17_18_19_mixed_outcomes(
    label: str, trials: list[TrialResult], status: RunStatus, verdict: Verdict
) -> None:
    assert aggregate(7, trials) == (status, verdict)
    result = run(trials, CASES7)  # the full model agrees and validates
    assert (result.status, result.verdict) == (status, verdict)
    assert result.planned_trials == 7 and result.recorded_trials == len(trials)


def test_19_a_missing_trial_never_passes() -> None:
    passed_but_short = run([trial(c) for c in CASES7[:6]], CASES7)
    assert passed_but_short.verdict is Verdict.INCONCLUSIVE
    assert passed_but_short.status is RunStatus.INCOMPLETE
    assert run([], CASES7).verdict is Verdict.INCONCLUSIVE


def test_exit_codes_follow_the_verdict() -> None:
    assert [exit_code(v) for v in (Verdict.PASS, Verdict.FAIL, Verdict.INCONCLUSIVE)] == [0, 1, 2]


# --- 21: RunResult identity and consistency validation -------------------------------------------


def two_by_two() -> dict[str, Any]:
    trials = [trial("case-a", 0), trial("case-a", 1), trial("case-b", 0), trial("case-b", 1)]
    return run(trials, ("case-a", "case-b"), per_case=2).model_dump(mode="json")


def _with_trials(data: dict[str, Any], trials: list[dict[str, Any]]) -> dict[str, Any]:
    return {**data, "trials": trials}


def _replace(data: dict[str, Any], i: int, **changes: Any) -> dict[str, Any]:
    trials = [dict(t) for t in data["trials"]]
    trials[i].update(changes)
    if "case_id" in changes and trials[i]["evaluation"] is not None:
        trials[i]["evaluation"] = {**trials[i]["evaluation"], "case_id": changes["case_id"]}
    return _with_trials(data, trials)


def tampered() -> list[tuple[str, dict[str, Any]]]:
    d = two_by_two()
    t = d["trials"]
    return [
        ("duplicate pair", _with_trials(d, [t[0], t[0], t[2], t[3]])),
        ("duplicate fills a missing slot", _with_trials(d, [t[0], t[1], t[2], t[2]])),
        ("unknown case", _replace(d, 3, case_id="case-z")),
        ("index out of range", _replace(d, 3, trial_index=2)),
        ("negative index", _replace(d, 0, trial_index=-1)),
        ("out of order", _with_trials(d, [t[1], t[0], t[2], t[3]])),
        ("wrong counts", {**d, "counts": {**d["counts"], "passed": 3, "failed": 1}}),
        ("wrong critical count", {**d, "critical_violations": 1}),
        ("wrong status", {**d, "status": "incomplete"}),
        ("wrong verdict", {**d, "verdict": "FAIL"}),
        ("wrong recorded", {**d, "recorded_trials": 3}),
        ("wrong planned", {**d, "planned_trials": 3}),
        ("unknown schema", {**d, "schema_version": 2}),
        ("trial removed, counts unchanged", _with_trials(d, t[:3])),
        ("duplicate case ids", {**d, "case_ids": ["case-a", "case-a"]}),
        ("bad run id", {**d, "run_id": "../../etc"}),
        ("bad source", {**d, "source": "Provider Run"}),
        ("finished before started", {**d, "finished_at": "2026-06-15T11:00:00Z"}),
    ]


@pytest.mark.parametrize(("label", "data"), tampered(), ids=[t[0] for t in tampered()])
def test_21_tampered_results_are_rejected(label: str, data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RunResult.model_validate(data)


def test_21_consistently_truncated_results_read_back_as_incomplete_never_pass() -> None:
    d = two_by_two()
    assert RunResult.model_validate(d).verdict is Verdict.PASS
    short = run(
        [trial("case-a", 0), trial("case-a", 1), trial("case-b", 0)], ("case-a", "case-b"), 2
    )
    reread = RunResult.model_validate(short.model_dump(mode="json"))
    assert reread.status is RunStatus.INCOMPLETE and reread.verdict is Verdict.INCONCLUSIVE


# --- run_suite: configuration, ordering, harness failures ----------------------------------------


class _NoParams(BaseModel):
    model_config = {"extra": "forbid"}


def toy_suite(n: int = 3) -> SuiteSpec:
    return SuiteSpec(
        id="toy",
        description="toy",
        cases=tuple(
            CaseSpec(
                id=f"case-{chr(97 + i)}" if n <= 26 else f"case-{i}",
                description="",
                fixture="none",
                input={},
                assertions=(AssertionSpec(id="a", kind="ok"),),
            )
            for i in range(n)
        ),
    )


def passing(case: CaseSpec, index: int) -> TrialAttempt:
    return TrialAttempt(evaluation=evaluation(case.id))


def toy_run(execute: Any = passing, **kwargs: Any) -> RunResult:
    kwargs.setdefault("case_ids", None)
    kwargs.setdefault("trials", 1)
    return run_suite(toy_suite(), execute=execute, source=SOURCE, notice="toy", **kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"trials": 0},
        {"trials": 21},
        {"trials": True},
        {"trials": "2"},
        {"case_ids": []},
        {"case_ids": ["case-x"]},
        {"case_ids": ["case-a", "case-a"]},
    ],
)
def test_invalid_run_configuration_is_rejected_before_anything_runs(kwargs: dict[str, Any]) -> None:
    calls: list[str] = []

    def spy(case: CaseSpec, index: int) -> TrialAttempt:
        calls.append(case.id)
        return passing(case, index)

    with pytest.raises(RunConfigError):
        toy_run(spy, **kwargs)
    assert calls == []


def test_runs_larger_than_the_storage_limit_are_rejected() -> None:
    suite = toy_suite(26)
    with pytest.raises(RunConfigError):
        run_suite(suite, case_ids=None, trials=20, execute=passing, source=SOURCE, notice="")
    ok = run_suite(
        toy_suite(25), case_ids=None, trials=20, execute=passing, source=SOURCE, notice=""
    )
    assert ok.planned_trials == MAX_TRIALS_PER_RUN == 500 and ok.verdict is Verdict.PASS


def test_6_20_trials_follow_suite_order_whatever_the_selection_order() -> None:
    result = toy_run(case_ids=["case-c", "case-a"], trials=2)
    assert [(t.case_id, t.trial_index) for t in result.trials] == [
        ("case-a", 0),
        ("case-a", 1),
        ("case-c", 0),
        ("case-c", 1),
    ]
    assert result.case_ids == ("case-a", "case-c") and result.planned_trials == 4


def test_16_an_executor_exception_is_a_runner_error_never_a_pass() -> None:
    def broken(case: CaseSpec, index: int) -> TrialAttempt:
        if case.id == "case-b":
            raise RuntimeError("secret detail sk-should-not-be-kept")
        return passing(case, index)

    result = toy_run(broken)
    bad = result.trials[1]
    assert bad.outcome is TrialOutcome.ERRORED and bad.evaluation is None
    assert bad.errors == (TrialError(stage="runner", code="RuntimeError"),)
    assert "sk-should" not in result.model_dump_json()
    assert result.verdict is Verdict.INCONCLUSIVE


def test_an_executor_returning_the_wrong_type_is_a_runner_error() -> None:
    result = toy_run(lambda case, index: {"finding": "passed"})
    assert all(t.errors == (TrialError(stage="runner", code="TypeError"),) for t in result.trials)


@pytest.mark.parametrize(
    ("attempt_case", "attempt_source", "code"),
    [("case-z", SOURCE, "case_id_mismatch"), (None, "provider_run", "source_mismatch")],
)
def test_25_mismatched_evaluations_are_dropped_and_recorded(
    attempt_case: str | None, attempt_source: str, code: str
) -> None:
    def lying(case: CaseSpec, index: int) -> TrialAttempt:
        ev = evaluation(
            attempt_case or case.id, Finding.FAILED, critical=True, source=attempt_source
        )
        return TrialAttempt(evaluation=ev)

    result = toy_run(lying, case_ids=["case-a"])
    (t,) = result.trials
    assert t.evaluation is None and t.errors == (TrialError(stage="runner", code=code),)
    assert t.outcome is TrialOutcome.ERRORED and result.verdict is Verdict.INCONCLUSIVE


def test_an_abort_propagates_and_produces_no_result() -> None:
    class Abort(BaseException):
        pass

    def aborting(case: CaseSpec, index: int) -> TrialAttempt:
        raise Abort

    with pytest.raises(Abort):
        toy_run(aborting)


def test_run_ids_are_generated_unique_and_file_safe() -> None:
    a, b = toy_run(), toy_run()
    assert a.run_id != b.run_id
    assert a.run_id.startswith("run-") and "/" not in a.run_id and "\\" not in a.run_id


# --- 15: evaluator errors (real engine, toy registry) --------------------------------------------


def _ok(evidence: Any, params: BaseModel) -> Check:
    return Check(outcome=AssertionOutcome.PASSED, explanation="ok")


def _fail(evidence: Any, params: BaseModel) -> Check:
    return Check(outcome=AssertionOutcome.FAILED, explanation="proven")


def _boom(evidence: Any, params: BaseModel) -> Check:
    raise ZeroDivisionError


REGISTRY = make_registry(
    AssertionKind("ok", _NoParams, _ok),
    AssertionKind("fail", _NoParams, _fail),
    AssertionKind("boom", _NoParams, _boom),
)


@pytest.mark.parametrize(
    ("kinds", "outcome", "proven", "verdict"),
    [
        (("ok", "boom"), TrialOutcome.ERRORED, False, Verdict.INCONCLUSIVE),
        (("fail", "boom"), TrialOutcome.ERRORED, True, Verdict.FAIL),
    ],
)
def test_15_evaluator_errors_are_errored_but_proven_failures_still_fail(
    kinds: tuple[str, ...], outcome: TrialOutcome, proven: bool, verdict: Verdict
) -> None:
    case = CaseSpec(
        id="case-a",
        description="",
        fixture="none",
        input={},
        assertions=tuple(AssertionSpec(id=f"a{i}", kind=k) for i, k in enumerate(kinds)),
    )
    execution = ExecutionSummary(
        complete=True, infrastructure_failure=None, agent_status="completed", source=SOURCE
    )

    def execute(c: CaseSpec, index: int) -> TrialAttempt:
        return TrialAttempt(evaluation=evaluate_case(case, None, REGISTRY, execution=execution))

    result = toy_run(execute, case_ids=["case-a"])
    (t,) = result.trials
    assert t.evaluation is not None and t.evaluation.error_ids == ("a1",)
    assert (t.outcome, t.proven_failure, result.verdict) == (outcome, proven, verdict)
