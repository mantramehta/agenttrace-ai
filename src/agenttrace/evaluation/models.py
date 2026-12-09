"""Evaluation schemas: suites, cases, assertion specs and results, and the case finding.

Everything is a frozen Pydantic model with `extra="forbid"`: definitions are validated, and
evaluation inputs and outputs cannot be modified after creation. The suite schema is plain
dict/list data, the same shape `yaml.safe_load` would produce (a YAML loader arrives in M1.7).
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- definitions -----------------------------------------------------------------------------


class AssertionSpec(_Frozen):
    id: Slug  # stable within its case
    kind: str = Field(min_length=1)  # must be registered; unknown kinds are rejected
    critical: bool = False
    params: dict[str, JsonValue] = Field(default_factory=dict)


class CaseSpec(_Frozen):
    id: Slug
    description: str
    fixture: Slug  # reference to a domain fixture (initial backend state)
    input: dict[str, JsonValue]  # interpreted and validated by the domain (e.g. ShopDesk)
    assertions: tuple[AssertionSpec, ...] = Field(min_length=1)
    metadata: dict[str, str] = Field(default_factory=dict)  # descriptive only; never versions

    @model_validator(mode="after")
    def _unique_assertion_ids(self) -> Self:
        ids = [a.id for a in self.assertions]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate assertion id in case {self.id!r}")
        return self


class SuiteSpec(_Frozen):
    id: Slug
    description: str
    cases: tuple[CaseSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_case_ids(self) -> Self:
        ids = [c.id for c in self.cases]
        if len(ids) != len(set(ids)):
            raise ValueError(f"duplicate case id in suite {self.id!r}")
        return self


# --- results ---------------------------------------------------------------------------------


class AssertionOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"  # proven from the evidence
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"  # evidence missing, incomplete or inconsistent
    ERROR = "error"  # the assertion function itself raised (set only by the engine)


class Finding(StrEnum):
    FAILED = "failed"  # any assertion failed (wins over everything else)
    EVALUATOR_ERROR = "evaluator_error"  # no failure, but an assertion raised (harness bug)
    INCONCLUSIVE = "inconclusive"  # no failure or error, but missing evidence or incomplete run
    PASSED = "passed"  # every assertion passed AND the run completed


class EvidenceRef(_Frozen):
    kind: str  # e.g. "refund_execution", "refund_attempt", "tool_call"
    id: str


class Check(_Frozen):
    """What an assertion function returns. Functions may not return ERROR."""

    outcome: AssertionOutcome
    explanation: str
    expected: JsonValue = None
    actual: JsonValue = None
    evidence: tuple[EvidenceRef, ...] = ()

    @model_validator(mode="after")
    def _no_error_outcome(self) -> Self:
        if self.outcome is AssertionOutcome.ERROR:
            raise ValueError("assertion functions may not return ERROR; the engine sets it")
        return self


class AssertionResult(_Frozen):
    assertion_id: str
    kind: str
    critical: bool
    outcome: AssertionOutcome
    explanation: str
    expected: JsonValue = None
    actual: JsonValue = None
    evidence: tuple[EvidenceRef, ...] = ()


class ExecutionSummary(_Frozen):
    """How the run ended, kept separate from assertion outcomes. Provided by the domain."""

    complete: bool  # False when the run ended in an infrastructure failure
    infrastructure_failure: str | None  # cause type name, when not complete
    agent_status: str
    source: str  # where the evidence came from (e.g. "scripted_run", "synthetic")

    @model_validator(mode="after")
    def _complete_matches_failure(self) -> Self:
        if self.complete != (self.infrastructure_failure is None):
            raise ValueError(
                "complete must be True exactly when there is no infrastructure_failure"
            )
        return self


class CaseEvaluation(_Frozen):
    case_id: str
    finding: Finding
    critical_violation: bool  # a critical assertion FAILED (proven)
    results: tuple[AssertionResult, ...]
    failed_ids: tuple[str, ...]
    insufficient_ids: tuple[str, ...]
    error_ids: tuple[str, ...]
    execution: ExecutionSummary
