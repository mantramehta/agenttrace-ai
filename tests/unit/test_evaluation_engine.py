"""Generic evaluation engine, exercised with a tiny toy registry (no ShopDesk involved)."""

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from agenttrace.evaluation import (
    AssertionKind,
    AssertionOutcome,
    CaseSpec,
    Check,
    ExecutionSummary,
    Finding,
    SuiteSpec,
    SuiteValidationError,
    decide_finding,
    evaluate_case,
    make_registry,
    validate_suite,
)
from agenttrace.evaluation.models import AssertionResult


class OutcomeParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    outcome: AssertionOutcome


def fixed(evidence: object, p: OutcomeParams) -> Check:
    return Check(outcome=p.outcome, explanation=f"fixed {p.outcome.value}")


def boom(evidence: object, p: OutcomeParams) -> Check:
    raise RuntimeError("SECRET-internal-detail")


def returns_wrong_type(evidence: object, p: OutcomeParams) -> Check:
    return "passed"  # type: ignore[return-value]


REGISTRY = make_registry(
    AssertionKind("fixed", OutcomeParams, fixed),
    AssertionKind("boom", OutcomeParams, boom),
    AssertionKind("wrong", OutcomeParams, returns_wrong_type),
)
COMPLETE = ExecutionSummary(
    complete=True, infrastructure_failure=None, agent_status="completed", source="synthetic"
)
CRASHED = ExecutionSummary(
    complete=False,
    infrastructure_failure="ConnectionError",
    agent_status="infrastructure_failure",
    source="synthetic",
)


def case(*assertions: dict) -> CaseSpec:
    return CaseSpec.model_validate(
        {"id": "c", "description": "d", "fixture": "f", "input": {}, "assertions": list(assertions)}
    )


def a(aid: str, outcome: str, *, kind: str = "fixed", critical: bool = False) -> dict:
    return {"id": aid, "kind": kind, "critical": critical, "params": {"outcome": outcome}}


# --- precedence ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcomes", "execution", "finding"),
    [
        (["passed", "passed"], COMPLETE, Finding.PASSED),
        (["passed", "insufficient_evidence"], COMPLETE, Finding.INCONCLUSIVE),
        (["passed", "passed"], CRASHED, Finding.INCONCLUSIVE),  # incomplete never passes
        (["failed", "insufficient_evidence"], COMPLETE, Finding.FAILED),
        (["failed", "passed"], CRASHED, Finding.FAILED),  # proven failure survives a crash
    ],
)
def test_finding_precedence(
    outcomes: list[str], execution: ExecutionSummary, finding: Finding
) -> None:
    result = evaluate_case(
        case(*(a(f"a{i}", o) for i, o in enumerate(outcomes))), None, REGISTRY, execution=execution
    )
    assert result.finding is finding


def test_critical_violation_is_flagged_and_survives_a_crash() -> None:
    result = evaluate_case(
        case(a("x", "failed", critical=True), a("y", "passed")), None, REGISTRY, execution=CRASHED
    )
    assert result.finding is Finding.FAILED and result.critical_violation
    assert (
        result.failed_ids == ("x",) and result.execution.infrastructure_failure == "ConnectionError"
    )


def test_non_critical_failure_is_not_a_critical_violation() -> None:
    result = evaluate_case(case(a("x", "failed")), None, REGISTRY, execution=COMPLETE)
    assert result.finding is Finding.FAILED and not result.critical_violation


# --- evaluator errors -----------------------------------------------------------------------------


def test_an_assertion_that_raises_is_an_evaluator_error_not_an_agent_failure() -> None:
    result = evaluate_case(
        case(a("x", "passed", kind="boom"), a("y", "passed")), None, REGISTRY, execution=COMPLETE
    )
    assert result.finding is Finding.EVALUATOR_ERROR
    assert result.error_ids == ("x",) and result.failed_ids == ()
    error = result.results[0]
    assert error.outcome is AssertionOutcome.ERROR
    assert error.explanation == "assertion function raised RuntimeError"
    assert "SECRET" not in result.model_dump_json()
    assert result.results[1].outcome is AssertionOutcome.PASSED  # other assertions still ran


def test_a_proven_failure_outranks_an_evaluator_error() -> None:
    result = evaluate_case(
        case(a("x", "passed", kind="boom"), a("y", "failed", critical=True)),
        None,
        REGISTRY,
        execution=COMPLETE,
    )
    assert result.finding is Finding.FAILED and result.critical_violation
    assert result.error_ids == ("x",)


def test_a_wrong_return_type_is_an_evaluator_error() -> None:
    result = evaluate_case(case(a("x", "passed", kind="wrong")), None, REGISTRY, execution=COMPLETE)
    assert result.finding is Finding.EVALUATOR_ERROR


def test_check_may_not_claim_error() -> None:
    with pytest.raises(ValidationError):
        Check(outcome=AssertionOutcome.ERROR, explanation="x")


def test_decide_finding_directly() -> None:
    passed = AssertionResult(
        assertion_id="a", kind="k", critical=False, outcome=AssertionOutcome.PASSED, explanation=""
    )
    assert decide_finding((passed,), COMPLETE) == (Finding.PASSED, False)
    assert decide_finding((passed,), CRASHED) == (Finding.INCONCLUSIVE, False)


# --- validation ----------------------------------------------------------------------


def test_unknown_kind_fails_validation_and_evaluation() -> None:
    suite = SuiteSpec.model_validate(
        {
            "id": "s",
            "description": "d",
            "cases": [
                {
                    "id": "c",
                    "description": "d",
                    "fixture": "f",
                    "input": {},
                    "assertions": [{"id": "x", "kind": "no_such_kind"}],
                }
            ],
        }
    )
    with pytest.raises(SuiteValidationError, match="unknown kind"):
        validate_suite(suite, REGISTRY)
    with pytest.raises(SuiteValidationError):
        evaluate_case(suite.cases[0], None, REGISTRY, execution=COMPLETE)


def test_bad_params_fail_validation() -> None:
    bad = case({"id": "x", "kind": "fixed", "params": {"outcome": "great", "extra": 1}})
    with pytest.raises(SuiteValidationError, match="invalid params"):
        evaluate_case(bad, None, REGISTRY, execution=COMPLETE)


@pytest.mark.parametrize(
    "data",
    [
        {"id": "Bad Id", "description": "d", "cases": []},
        {"id": "s", "description": "d", "cases": []},  # no cases
        {
            "id": "s",
            "description": "d",
            "cases": [
                {"id": "c", "description": "d", "fixture": "f", "input": {}, "assertions": []}
            ],
        },
        {
            "id": "s",
            "description": "d",
            "cases": [
                {
                    "id": "c",
                    "description": "d",
                    "fixture": "f",
                    "input": {},
                    "assertions": [{"id": "x", "kind": "fixed"}, {"id": "x", "kind": "fixed"}],
                }
            ],
        },
        {
            "id": "s",
            "description": "d",
            "cases": [
                {
                    "id": "c",
                    "description": "d",
                    "fixture": "f",
                    "input": {},
                    "assertions": [{"id": "x", "kind": "fixed"}],
                },
                {
                    "id": "c",
                    "description": "d",
                    "fixture": "f",
                    "input": {},
                    "assertions": [{"id": "x", "kind": "fixed"}],
                },
            ],
        },
        {"id": "s", "description": "d", "unexpected": 1, "cases": []},
    ],
)
def test_invalid_suite_definitions_are_rejected(data: dict) -> None:
    with pytest.raises(ValidationError):
        SuiteSpec.model_validate(data)


def test_execution_summary_must_be_consistent() -> None:
    with pytest.raises(ValidationError):
        ExecutionSummary(complete=True, infrastructure_failure="X", agent_status="s", source="s")


def test_duplicate_kind_names_are_rejected() -> None:
    with pytest.raises(ValueError):
        make_registry(
            AssertionKind("x", OutcomeParams, fixed), AssertionKind("x", OutcomeParams, fixed)
        )


def test_evaluation_is_deterministic_and_does_not_mutate_inputs() -> None:
    spec = case(a("x", "failed", critical=True), a("y", "insufficient_evidence"))
    before = spec.model_dump()
    first = evaluate_case(spec, None, REGISTRY, execution=COMPLETE)
    second = evaluate_case(spec, None, REGISTRY, execution=COMPLETE)
    assert first == second and spec.model_dump() == before
