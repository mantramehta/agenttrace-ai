"""Validated evidence -> plain row dictionaries, one list per table. Pure: no database.

Rules: every identity is copied (run id, trace ids, span ids, config hash); nothing is invented
(no ID, token count, cost, timestamp, span or finding). Unknown values are None (SQL NULL),
never zero. Money stays Decimal. JSONB values are the stored, sanitized JSON as written. Trial
outcomes, critical flags and assertion outcomes are copied from the run result unchanged; the
judge result is stored beside them and never alters them.

Rows that belong to a trial carry `TRIAL_KEY` = (case_id, trial_index) instead of the database
trial id, which is only known after insertion.
"""

from dataclasses import dataclass
from typing import Any

from agenttrace.evaluation.judge import GroundednessResult
from agenttrace.persistence.validate import (
    MOVED_RECORD_KEYS,
    ValidatedRun,
    ValidatedTrial,
    priced_total,
)
from agenttrace.runner.models import TrialOutcome
from agenttrace.tracing.models import Trace

TRIAL_KEY = "trial_key"
Row = dict[str, Any]


@dataclass(frozen=True)
class RunRows:
    agent_version: Row
    run: Row
    run_cases: tuple[Row, ...]
    trials: tuple[Row, ...]
    traces: tuple[Row, ...]
    spans: tuple[Row, ...]
    assertion_results: tuple[Row, ...]
    judge_results: tuple[Row, ...]

    @property
    def run_id(self) -> str:
        return self.run["run_id"]

    def counts(self) -> dict[str, int]:
        return {
            "trials": len(self.trials),
            "traces": len(self.traces),
            "spans": len(self.spans),
            "assertion_results": len(self.assertion_results),
            "judge_results": len(self.judge_results),
        }


def map_run(run: ValidatedRun) -> RunRows:
    result = run.result
    counts = result.counts
    run_row: Row = {
        "run_id": result.run_id,
        "result_schema_version": result.schema_version,
        "suite_id": result.suite_id,
        "source": result.source,
        "notice": result.notice,
        "config_sha256": run.version.config_sha256,
        "git_sha": run.git_sha,
        "trials_per_case": result.trials_per_case,
        "planned_trials": result.planned_trials,
        "recorded_trials": result.recorded_trials,
        "status": result.status.value,
        "verdict": result.verdict.value,
        "passed_trials": counts[TrialOutcome.PASSED],
        "failed_trials": counts[TrialOutcome.FAILED],
        "inconclusive_trials": counts[TrialOutcome.INCONCLUSIVE],
        "errored_trials": counts[TrialOutcome.ERRORED],
        "critical_violations": result.critical_violations,
        "started_at": result.started_at,
        "finished_at": result.finished_at,
        "agent_cost_known_usd": run.cost.known_usd,
        "agent_cost_upper_usd": run.cost.upper_bound_usd,
        "agent_cost_complete": run.cost.complete,
        "judge_cost_known_usd": run.judge_cost.known_usd if run.judge_cost else None,
        "judge_cost_upper_usd": run.judge_cost.upper_bound_usd if run.judge_cost else None,
        "judge_cost_complete": run.judge_cost.complete if run.judge_cost else None,
        "embedding_cost_upper_usd": (
            run.embedding_cost.upper_bound_usd if run.embedding_cost else None
        ),
        "manifest": run.manifest,
        "cost_summaries": run.cost_documents,
    }
    position = {case_id: i for i, case_id in enumerate(result.case_ids)}
    cases = tuple(
        {"run_id": result.run_id, "case_id": c, "position": i} for c, i in position.items()
    )
    trials: list[Row] = []
    traces: list[Row] = []
    spans: list[Row] = []
    assertions: list[Row] = []
    judges: list[Row] = []
    for trial in run.trials:
        key = (trial.result.case_id, trial.result.trial_index)
        trials.append(_trial_row(trial, result.run_id, position[trial.result.case_id]))
        for role, trace in (("agent", trial.agent_trace), ("judge", trial.judge_trace)):
            if trace is not None:
                traces.append(_trace_row(trace, role, key))
                spans.extend(_span_rows(trace))
        evaluation = trial.result.evaluation
        if evaluation is not None:
            for i, a in enumerate(evaluation.results):
                assertions.append(
                    {
                        TRIAL_KEY: key,
                        "assertion_id": a.assertion_id,
                        "position": i,
                        "kind": a.kind,
                        "critical": a.critical,
                        "outcome": a.outcome.value,
                        "explanation": a.explanation,
                        "expected": a.expected,
                        "actual": a.actual,
                        "evidence": [e.model_dump(mode="json") for e in a.evidence],
                    }
                )
        if trial.groundedness is not None:
            judges.append(_judge_row(trial, trial.groundedness, key))
    return RunRows(
        agent_version={
            "config_sha256": run.version.config_sha256,
            "version": run.version.version,
            "model": run.version.model,
            "effort": run.version.effort,
            "settings": run.version.settings,
        },
        run=run_row,
        run_cases=cases,
        trials=tuple(trials),
        traces=tuple(traces),
        spans=tuple(spans),
        assertion_results=tuple(assertions),
        judge_results=tuple(judges),
    )


def _trial_row(trial: ValidatedTrial, run_id: str, case_position: int) -> Row:
    t = trial.result
    evaluation = t.evaluation
    record = trial.record
    return {
        "run_id": run_id,
        "case_id": t.case_id,
        "case_position": case_position,
        "trial_index": t.trial_index,
        "outcome": t.outcome.value,
        "critical_violation": t.critical_violation,
        "proven_failure": t.proven_failure,
        "finding": evaluation.finding.value if evaluation else None,
        "execution_complete": evaluation.execution.complete if evaluation else None,
        "infrastructure_failure": evaluation.execution.infrastructure_failure
        if evaluation
        else None,
        "agent_status": evaluation.execution.agent_status if evaluation else None,
        "errors": [e.model_dump(mode="json") for e in t.errors],
        # Known when every call was priced (zero when none was sent); otherwise unknown.
        "agent_cost_usd": priced_total(trial.agent_calls),
        "evidence": (
            None
            if record is None
            else {k: v for k, v in record.items() if k not in MOVED_RECORD_KEYS}
        ),
        "evidence_truncated": None if record is None else record["truncated"],
    }


def _trace_row(trace: Trace, role: str, key: tuple[str, int]) -> Row:
    return {
        "trace_id": trace.trace_id,
        TRIAL_KEY: key,
        "role": role,
        "name": trace.name,
        "status": trace.status.value,
        "start_time": trace.start_time,
        "end_time": trace.end_time,
        "duration_ms": trace.duration_ms,
        "attributes": trace.model_dump(mode="json")["attributes"],
        "error": trace.error.model_dump(mode="json") if trace.error else None,
    }


def _span_rows(trace: Trace) -> list[Row]:
    rows = []
    for seq, span in enumerate(trace.spans):
        dumped = span.model_dump(mode="json")
        rows.append(
            {
                "span_id": span.span_id,
                "trace_id": span.trace_id,
                "parent_span_id": span.parent_span_id,
                "seq": seq,
                "kind": span.kind.value,
                "name": span.name,
                "status": span.status.value,
                "start_time": span.start_time,
                "end_time": span.end_time,
                "duration_ms": span.duration_ms,
                "input": dumped["input"],
                "output": dumped["output"],
                "attributes": dumped["attributes"],
                "error": dumped["error"],
            }
        )
    return rows


def _judge_row(trial: ValidatedTrial, judged: GroundednessResult, key: tuple[str, int]) -> Row:
    call = judged.call
    usage = call.usage if call else None
    dumped = judged.model_dump(mode="json")
    return {
        TRIAL_KEY: key,
        "kind": "groundedness",
        "template_version": judged.template_version,
        "template_sha256": judged.template_sha256,
        "status": judged.status,
        "verdict": judged.verdict,
        "reason": judged.reason,
        "trace_id": trial.judge_trace.trace_id if trial.judge_trace else None,
        "trace_role": "judge",
        "requested_model": call.requested_model if call else None,
        "responding_model": call.responding_model if call else None,
        "response_id": call.response_id if call else None,
        "input_tokens": usage.input_tokens if usage else None,
        "output_tokens": usage.output_tokens if usage else None,
        # No request was made (validated: no cost record) -> a known zero; any unpriced -> None.
        "cost_usd": priced_total(trial.judge_calls),
        "answer_sha256": judged.answer_sha256,
        "problems": dumped["problems"],
        "passages": dumped["passages"],
        "claims": dumped["claims"],
        "call": dumped["call"],
    }
