"""The generic evaluation loop: selected cases x trials, one injected executor call per trial.

The domain supplies a `TrialExecutor` (a plain callable). It must build all per-trial state
itself (fresh backend, agent, client, trace) and report what happened as a `TrialAttempt`.
This module never imports a domain package.
"""

import secrets
from collections.abc import Callable, Sequence
from datetime import datetime

from agenttrace.evaluation.models import CaseSpec, SuiteSpec
from agenttrace.runner.models import (
    MAX_TRIALS_PER_CASE,
    MAX_TRIALS_PER_RUN,
    RunResult,
    TraceSummary,
    TrialAttempt,
    TrialError,
    TrialResult,
    error_code,
)
from agenttrace.tracing import ExecutionStatus, Trace
from agenttrace.tracing.models import utc_now

TrialExecutor = Callable[[CaseSpec, int], TrialAttempt]


class RunConfigError(ValueError):
    """The requested run is invalid (unknown/duplicate case, bad trial count). Nothing ran."""


def new_run_id(now: datetime) -> str:
    """`run-<UTC timestamp>-<8 random hex>`: unique, sortable, and safe as a file name.

    No run of 13+ digits can occur, so redaction's card-number pattern can never alter it.
    """
    return f"run-{now.strftime('%Y%m%dt%H%M%Sz')}-{secrets.token_hex(4)}"


def select_cases(suite: SuiteSpec, case_ids: Sequence[str] | None) -> tuple[CaseSpec, ...]:
    """The selected cases in suite order (the order of `case_ids` does not matter)."""
    if case_ids is None:
        return suite.cases
    if not case_ids:
        raise RunConfigError("no cases selected")
    if len(set(case_ids)) != len(case_ids):
        raise RunConfigError("duplicate case id")
    known = {case.id for case in suite.cases}
    unknown = [c for c in case_ids if c not in known]
    if unknown:
        raise RunConfigError(f"unknown case {unknown[0]!r}")
    wanted = set(case_ids)
    return tuple(case for case in suite.cases if case.id in wanted)


def summarize_trace(trace: Trace) -> TraceSummary:
    by_kind: dict[str, int] = {}
    for span in trace.spans:
        by_kind[span.kind.value] = by_kind.get(span.kind.value, 0) + 1
    unfinished = (ExecutionStatus.RUNNING, ExecutionStatus.INCOMPLETE)
    return TraceSummary(
        trace_id=str(trace.trace_id),
        status=trace.status.value,
        spans_by_kind=by_kind,
        error_spans=sum(1 for s in trace.spans if s.status is ExecutionStatus.ERROR),
        incomplete_spans=sum(1 for s in trace.spans if s.status in unfinished),
    )


def _checked(case: CaseSpec, source: str, attempt: TrialAttempt) -> TrialAttempt:
    """Drop an evaluation that cannot belong to this trial (a harness bug), recording why."""
    evaluation = attempt.evaluation
    if evaluation is None:
        return attempt
    code = None
    if evaluation.case_id != case.id:
        code = "case_id_mismatch"
    elif evaluation.execution.source != source:
        code = "source_mismatch"
    if code is None:
        return attempt
    return TrialAttempt(
        evaluation=None,
        errors=(*attempt.errors, TrialError(stage="runner", code=code)),
        trace=attempt.trace,
    )


def run_suite(
    suite: SuiteSpec,
    *,
    case_ids: Sequence[str] | None,
    trials: int,
    execute: TrialExecutor,
    source: str,
    notice: str,
    run_id: str | None = None,
    clock: Callable[[], datetime] = utc_now,
    on_trial: Callable[[TrialResult], None] | None = None,
) -> RunResult:
    """Run every selected case `trials` times and aggregate. Configuration is checked first.

    An `Exception` from the executor is a harness bug: that trial is recorded as errored and the
    run continues. A `BaseException` (e.g. KeyboardInterrupt) propagates: an aborted run never
    produces a result that could be mistaken for a finished one.

    `on_trial`, if given, is called with each finished trial result right after it is recorded
    (a checkpoint hook for the caller). Its exceptions are NOT swallowed: a failed checkpoint
    aborts the run, so the caller never keeps spending without keeping its evidence.
    """
    if isinstance(trials, bool) or not isinstance(trials, int):
        raise RunConfigError("trials must be an integer")
    if not 1 <= trials <= MAX_TRIALS_PER_CASE:
        raise RunConfigError(f"trials must be between 1 and {MAX_TRIALS_PER_CASE}")
    cases = select_cases(suite, case_ids)
    if len(cases) * trials > MAX_TRIALS_PER_RUN:
        raise RunConfigError(f"at most {MAX_TRIALS_PER_RUN} trials per run")

    started_at = clock()
    results: list[TrialResult] = []
    for case in cases:
        for index in range(trials):
            try:
                attempt = execute(case, index)
                if not isinstance(attempt, TrialAttempt):
                    raise TypeError("executor must return a TrialAttempt")
            except Exception as exc:  # a harness bug: recorded, never a pass
                attempt = TrialAttempt(errors=(TrialError(stage="runner", code=error_code(exc)),))
            result = TrialResult.from_attempt(case.id, index, _checked(case, source, attempt))
            results.append(result)
            if on_trial is not None:
                on_trial(result)
    finished_at = clock()

    return RunResult.build(
        run_id=run_id if run_id is not None else new_run_id(started_at),
        suite_id=suite.id,
        source=source,
        notice=notice,
        case_ids=[case.id for case in cases],
        trials_per_case=trials,
        trials=results,
        started_at=started_at,
        finished_at=finished_at,
    )
