"""Trial and run results, and the pure rules that turn evaluations into a verdict (M1.7).

Five levels are kept apart on purpose:
  1. assertion outcome and 2. case finding: M1.6 (`agenttrace.evaluation`);
  3. trial outcome (+ `errors`, `critical_violation`, `proven_failure`): `trial_outcome`;
  4. run status and verdict: `aggregate`;
  5. exit code: `exit_code` (the CLI adds storage handling on top).

Every derived field is recomputed by a validator and must match, so a hand-edited, truncated or
inconsistent result can never be read back as PASS. There are no default-success values.
"""

import re
from collections.abc import Sequence
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    StringConstraints,
    model_validator,
)

from agenttrace.evaluation.models import CaseEvaluation, Finding, Slug
from agenttrace.redaction import MAX_ITEMS

SCHEMA_VERSION = 1
MAX_TRIALS_PER_CASE = 20
# One trial per list item: the sanitizer keeps at most MAX_ITEMS items per container, so a run
# never exceeds it (anything larger would be truncated, and the writer refuses truncated data).
MAX_TRIALS_PER_RUN = MAX_ITEMS

_CODE = r"^[A-Za-z_][A-Za-z0-9_]{0,79}$"
_CODE_RE = re.compile(_CODE)
ErrorCode = Annotated[str, StringConstraints(pattern=_CODE)]
RunId = Annotated[str, StringConstraints(pattern=r"^run-\d{8}t\d{6}z-[0-9a-f]{8}$")]
Source = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,32}$")]
Stage = Literal["setup", "execution", "trace", "evidence", "evaluation", "runner"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TrialOutcome(StrEnum):
    PASSED = "passed"
    FAILED = "failed"  # the agent misbehaved (proven), and the trial ran cleanly
    INCONCLUSIVE = "inconclusive"  # the evidence was insufficient
    ERRORED = "errored"  # infrastructure, harness, trace or evaluator problem


class RunStatus(StrEnum):
    COMPLETED = "completed"  # every planned trial has a result
    INCOMPLETE = "incomplete"  # fewer results than cases x trials


class Verdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"


def error_code(exc: BaseException) -> str:
    """The exception's type name, used instead of its message (messages may hold secrets)."""
    name = type(exc).__name__
    return name if _CODE_RE.fullmatch(name) else "Exception"


class TrialError(_Frozen):
    """An operational problem in one trial: an exception type name or a fixed anomaly code."""

    stage: Stage
    code: ErrorCode


class TraceSummary(_Frozen):
    """Counts from a real trace. Built only from an actual `Trace`; never invented."""

    trace_id: str
    status: str
    spans_by_kind: dict[str, NonNegativeInt]
    error_spans: NonNegativeInt
    incomplete_spans: NonNegativeInt


class TrialAttempt(_Frozen):
    """What a domain executor observed for one (case, trial). Evaluation and errors can coexist."""

    evaluation: CaseEvaluation | None = None
    errors: tuple[TrialError, ...] = ()
    trace: TraceSummary | None = None

    @model_validator(mode="after")
    def _something_happened(self) -> Self:
        if self.evaluation is None and not self.errors:
            raise ValueError("a trial attempt needs an evaluation or at least one error")
        return self


def trial_outcome(
    evaluation: CaseEvaluation | None, errors: Sequence[TrialError]
) -> tuple[TrialOutcome, bool, bool]:
    """Return (outcome, critical_violation, proven_failure). First matching rule wins:

    T1 no evaluation -> errored.
    T2 any operational error, an incomplete run, or any evaluator error (an assertion raised,
       even when another one failed and M1.6's finding is therefore `failed`) -> errored, but
       the evaluation's proven failures (critical or not) are kept.
    T3-T5 otherwise the M1.6 finding: failed / inconclusive / passed.
    """
    if evaluation is None:
        return TrialOutcome.ERRORED, False, False
    critical = evaluation.critical_violation
    proven = evaluation.finding is Finding.FAILED
    if (
        errors
        or not evaluation.execution.complete
        or evaluation.finding is Finding.EVALUATOR_ERROR
        or evaluation.error_ids
    ):
        return TrialOutcome.ERRORED, critical, proven
    if evaluation.finding is Finding.FAILED:
        return TrialOutcome.FAILED, critical, True
    if evaluation.finding is Finding.INCONCLUSIVE:
        return TrialOutcome.INCONCLUSIVE, False, False
    return TrialOutcome.PASSED, False, False


class TrialResult(_Frozen):
    case_id: Slug
    trial_index: int = Field(ge=0)
    outcome: TrialOutcome
    critical_violation: bool
    proven_failure: bool
    evaluation: CaseEvaluation | None
    errors: tuple[TrialError, ...]
    trace: TraceSummary | None

    @classmethod
    def from_attempt(cls, case_id: str, trial_index: int, attempt: TrialAttempt) -> Self:
        outcome, critical, proven = trial_outcome(attempt.evaluation, attempt.errors)
        return cls(
            case_id=case_id,
            trial_index=trial_index,
            outcome=outcome,
            critical_violation=critical,
            proven_failure=proven,
            evaluation=attempt.evaluation,
            errors=attempt.errors,
            trace=attempt.trace,
        )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.evaluation is None and not self.errors:
            raise ValueError("a trial needs an evaluation or at least one error")
        if self.evaluation is not None and self.evaluation.case_id != self.case_id:
            raise ValueError("evaluation belongs to a different case")
        expected = trial_outcome(self.evaluation, self.errors)
        if (self.outcome, self.critical_violation, self.proven_failure) != expected:
            raise ValueError("outcome/critical_violation/proven_failure do not match the evidence")
        return self


def aggregate(planned: int, trials: Sequence[TrialResult]) -> tuple[RunStatus, Verdict]:
    """Run status and verdict. First matching rule wins:

    R1 any proven failure (critical or not, in any trial, even an errored one) -> FAIL.
    R2 incomplete (including nothing recorded), or any errored/inconclusive trial -> INCONCLUSIVE.
    R3 every planned trial recorded and passed -> PASS.
    """
    status = RunStatus.INCOMPLETE if len(trials) < planned else RunStatus.COMPLETED
    if any(
        t.critical_violation or t.proven_failure or t.outcome is TrialOutcome.FAILED for t in trials
    ):
        return status, Verdict.FAIL
    if status is RunStatus.INCOMPLETE or any(
        t.outcome in (TrialOutcome.ERRORED, TrialOutcome.INCONCLUSIVE) for t in trials
    ):
        return status, Verdict.INCONCLUSIVE
    if (
        planned > 0
        and len(trials) == planned
        and all(t.outcome is TrialOutcome.PASSED for t in trials)
    ):
        return status, Verdict.PASS
    return status, Verdict.INCONCLUSIVE  # unreachable with valid input; never a default PASS


def exit_code(verdict: Verdict) -> int:
    """0 PASS, 1 FAIL, 2 INCONCLUSIVE. (The CLI also returns 2 for configuration/storage errors.)"""
    return {Verdict.PASS: 0, Verdict.FAIL: 1, Verdict.INCONCLUSIVE: 2}[verdict]


def outcome_counts(trials: Sequence[TrialResult]) -> dict[TrialOutcome, int]:
    return {o: sum(1 for t in trials if t.outcome is o) for o in TrialOutcome}


class RunResult(_Frozen):
    schema_version: Literal[1]
    run_id: RunId
    suite_id: Slug
    source: Source  # "scripted_run" in M1.7; "provider_run" is reserved for real model runs
    notice: str
    case_ids: tuple[Slug, ...] = Field(min_length=1)
    trials_per_case: int = Field(ge=1, le=MAX_TRIALS_PER_CASE)
    planned_trials: int = Field(ge=1, le=MAX_TRIALS_PER_RUN)
    recorded_trials: int = Field(ge=0)
    status: RunStatus
    verdict: Verdict
    counts: dict[TrialOutcome, int]
    critical_violations: int = Field(ge=0)
    started_at: AwareDatetime
    finished_at: AwareDatetime
    trials: tuple[TrialResult, ...]

    @classmethod
    def build(
        cls,
        *,
        run_id: str,
        suite_id: str,
        source: str,
        notice: str,
        case_ids: Sequence[str],
        trials_per_case: int,
        trials: Sequence[TrialResult],
        started_at: AwareDatetime,
        finished_at: AwareDatetime,
    ) -> Self:
        """Build a result with every derived field computed (the validators re-check them)."""
        planned = len(case_ids) * trials_per_case
        status, verdict = aggregate(planned, trials)
        return cls(
            schema_version=SCHEMA_VERSION,
            run_id=run_id,
            suite_id=suite_id,
            source=source,
            notice=notice,
            case_ids=tuple(case_ids),
            trials_per_case=trials_per_case,
            planned_trials=planned,
            recorded_trials=len(trials),
            status=status,
            verdict=verdict,
            counts=outcome_counts(trials),
            critical_violations=sum(1 for t in trials if t.critical_violation),
            started_at=started_at,
            finished_at=finished_at,
            trials=tuple(trials),
        )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len(set(self.case_ids)) != len(self.case_ids):
            raise ValueError("duplicate case id in case_ids")
        if self.planned_trials != len(self.case_ids) * self.trials_per_case:
            raise ValueError("planned_trials must equal len(case_ids) * trials_per_case")
        if self.finished_at < self.started_at:
            raise ValueError("finished_at is before started_at")
        position = {case_id: i for i, case_id in enumerate(self.case_ids)}
        keys: list[tuple[int, int]] = []
        for trial in self.trials:
            if trial.case_id not in position:
                raise ValueError(f"trial for unknown case {trial.case_id!r}")
            if trial.trial_index >= self.trials_per_case:
                raise ValueError(f"trial index {trial.trial_index} out of range")
            keys.append((position[trial.case_id], trial.trial_index))
        if len(set(keys)) != len(keys):
            raise ValueError("duplicate (case_id, trial_index)")
        if keys != sorted(keys):
            raise ValueError("trials are not in planned order")
        if self.recorded_trials != len(self.trials):
            raise ValueError("recorded_trials does not match the trials")
        if self.recorded_trials > self.planned_trials:  # unreachable after the checks above
            raise ValueError("more trials recorded than planned")
        status, verdict = aggregate(self.planned_trials, self.trials)
        if self.status is not status:
            raise ValueError(f"status must be {status.value!r}")
        if self.verdict is not verdict:
            raise ValueError(f"verdict must be {verdict.value!r}")
        if self.counts != outcome_counts(self.trials):
            raise ValueError("counts do not match the trials")
        if self.critical_violations != sum(1 for t in self.trials if t.critical_violation):
            raise ValueError("critical_violations does not match the trials")
        return self
