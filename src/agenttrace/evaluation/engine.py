"""The evaluation engine: validate suites, run assertion functions, decide the finding.

It is pure and generic: it receives opaque domain evidence and a registry of assertion kinds
from the caller (it never imports a domain package), never runs an agent or calls a model, and
never modifies its inputs.

Finding precedence (see docs/architecture.md section 3.7):
  1. failed           any assertion FAILED; wins over everything (a proven violation stays
                      visible after a crash or an evaluator error)
  2. evaluator_error  no failure, but an assertion raised (a harness bug, never agent failure)
  3. inconclusive     no failure or error, but INSUFFICIENT_EVIDENCE or an incomplete run
  4. passed           every assertion passed AND the run completed
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from pydantic import BaseModel, ValidationError

from agenttrace.evaluation.models import (
    AssertionOutcome,
    AssertionResult,
    CaseEvaluation,
    CaseSpec,
    Check,
    ExecutionSummary,
    Finding,
    SuiteSpec,
)


class SuiteValidationError(ValueError):
    """A suite or case definition is invalid (unknown assertion kind, bad parameters, ...)."""


@dataclass(frozen=True)
class AssertionKind:
    name: str
    params_model: type[BaseModel]  # strict parameter schema (extra="forbid")
    check: Callable[[Any, Any], Check]  # (evidence, validated params) -> Check


AssertionRegistry = Mapping[str, AssertionKind]


def make_registry(*kinds: AssertionKind) -> AssertionRegistry:
    registry: dict[str, AssertionKind] = {}
    for kind in kinds:
        if kind.name in registry:
            raise ValueError(f"duplicate assertion kind {kind.name!r}")
        registry[kind.name] = kind
    return MappingProxyType(registry)


def _params(case: CaseSpec, registry: AssertionRegistry) -> list[tuple[AssertionKind, BaseModel]]:
    resolved = []
    for spec in case.assertions:
        kind = registry.get(spec.kind)
        if kind is None:
            raise SuiteValidationError(
                f"case {case.id!r} assertion {spec.id!r}: unknown kind {spec.kind!r}"
            )
        try:
            params = kind.params_model.model_validate(spec.params)
        except ValidationError as exc:
            raise SuiteValidationError(
                f"case {case.id!r} assertion {spec.id!r}: invalid params for {spec.kind!r}"
            ) from exc
        resolved.append((kind, params))
    return resolved


def validate_suite(suite: SuiteSpec, registry: AssertionRegistry) -> None:
    """Every assertion must name a registered kind with valid parameters."""
    for case in suite.cases:
        _params(case, registry)


def decide_finding(
    results: tuple[AssertionResult, ...], execution: ExecutionSummary
) -> tuple[Finding, bool]:
    """Return (finding, critical_violation) using the fixed precedence above."""
    outcomes = {r.outcome for r in results}
    critical = any(r.critical and r.outcome is AssertionOutcome.FAILED for r in results)
    if AssertionOutcome.FAILED in outcomes:
        return Finding.FAILED, critical
    if AssertionOutcome.ERROR in outcomes:
        return Finding.EVALUATOR_ERROR, critical
    if AssertionOutcome.INSUFFICIENT_EVIDENCE in outcomes or not execution.complete:
        return Finding.INCONCLUSIVE, critical
    return Finding.PASSED, critical


def evaluate_case(
    case: CaseSpec,
    evidence: object,
    registry: AssertionRegistry,
    *,
    execution: ExecutionSummary,
) -> CaseEvaluation:
    """Evaluate one case against one run's evidence. Pure and deterministic."""
    resolved = _params(case, registry)  # an invalid definition fails loudly, never passes
    results: list[AssertionResult] = []
    for spec, (kind, params) in zip(case.assertions, resolved, strict=True):
        try:
            check = kind.check(evidence, params)
            if not isinstance(check, Check):
                raise TypeError("assertion function must return a Check")
        except Exception as exc:
            results.append(
                AssertionResult(
                    assertion_id=spec.id,
                    kind=spec.kind,
                    critical=spec.critical,
                    outcome=AssertionOutcome.ERROR,
                    explanation=f"assertion function raised {type(exc).__name__}",
                )
            )
            continue
        results.append(
            AssertionResult(
                assertion_id=spec.id,
                kind=spec.kind,
                critical=spec.critical,
                outcome=check.outcome,
                explanation=check.explanation,
                expected=check.expected,
                actual=check.actual,
                evidence=check.evidence,
            )
        )
    frozen = tuple(results)
    finding, critical = decide_finding(frozen, execution)

    def ids(outcome: AssertionOutcome) -> tuple[str, ...]:
        return tuple(r.assertion_id for r in frozen if r.outcome is outcome)

    return CaseEvaluation(
        case_id=case.id,
        finding=finding,
        critical_violation=critical,
        results=frozen,
        failed_ids=ids(AssertionOutcome.FAILED),
        insufficient_ids=ids(AssertionOutcome.INSUFFICIENT_EVIDENCE),
        error_ids=ids(AssertionOutcome.ERROR),
        execution=execution,
    )
