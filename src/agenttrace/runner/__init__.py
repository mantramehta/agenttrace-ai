"""Evaluation runner (generic): trials, aggregation, verdicts and redacted atomic storage.

The domain injects one callable, `TrialExecutor(case, trial_index) -> TrialAttempt`, which owns
all per-trial state. This package never imports a domain package (e.g. `shopdesk`).
"""

from agenttrace.runner.models import (
    MAX_TRIALS_PER_CASE,
    MAX_TRIALS_PER_RUN,
    SCHEMA_VERSION,
    RunResult,
    RunStatus,
    TraceSummary,
    TrialAttempt,
    TrialError,
    TrialOutcome,
    TrialResult,
    Verdict,
    aggregate,
    error_code,
    exit_code,
    trial_outcome,
)
from agenttrace.runner.runner import (
    RunConfigError,
    TrialExecutor,
    new_run_id,
    run_suite,
    select_cases,
    summarize_trace,
)
from agenttrace.runner.storage import (
    StorageError,
    StoragePolicyError,
    atomic_write_text,
    check_destination,
    read_run_result,
    write_run_result,
    write_sanitized_json,
)

__all__ = [
    "MAX_TRIALS_PER_CASE",
    "MAX_TRIALS_PER_RUN",
    "SCHEMA_VERSION",
    "RunConfigError",
    "RunResult",
    "RunStatus",
    "StorageError",
    "StoragePolicyError",
    "TraceSummary",
    "TrialAttempt",
    "TrialError",
    "TrialExecutor",
    "TrialOutcome",
    "TrialResult",
    "Verdict",
    "aggregate",
    "atomic_write_text",
    "check_destination",
    "error_code",
    "exit_code",
    "new_run_id",
    "read_run_result",
    "run_suite",
    "select_cases",
    "summarize_trace",
    "trial_outcome",
    "write_run_result",
    "write_sanitized_json",
]
