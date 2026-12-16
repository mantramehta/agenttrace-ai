"""Read-only queries over the persisted evaluation tables (M3.5). No FastAPI here.

Every function takes a Session and only SELECTs. Each one runs a fixed, small number of
statements whatever the data size (no N+1), and run lists never touch traces or spans.

Sorting uses an allowlist (`RunSort`): each value maps to SQLAlchemy column objects, so no
request text ever reaches SQL. Every ordering ends in a unique key, so pages are deterministic.
Filters are bound parameters.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.orm import Session

from agenttrace.api import schemas as s
from agenttrace.db import models as m
from agenttrace.runner.compare import CostEvidence
from agenttrace.runner.models import RunResult

R, V = m.EvaluationRun, m.AgentVersion
MAX_LIMIT = 100
MAX_OFFSET = 10_000


class RunSort(StrEnum):
    NEWEST = "-started_at"
    OLDEST = "started_at"
    FINISHED_NEWEST = "-finished_at"
    FINISHED_OLDEST = "finished_at"
    RUN_ID = "run_id"
    RUN_ID_DESC = "-run_id"
    SUITE = "suite_id"


_RUN_ORDER: dict[RunSort, tuple[ColumnElement[Any], ...]] = {
    RunSort.NEWEST: (R.started_at.desc(), R.run_id.desc()),
    RunSort.OLDEST: (R.started_at.asc(), R.run_id.asc()),
    RunSort.FINISHED_NEWEST: (R.finished_at.desc(), R.run_id.desc()),
    RunSort.FINISHED_OLDEST: (R.finished_at.asc(), R.run_id.asc()),
    RunSort.RUN_ID: (R.run_id.asc(),),
    RunSort.RUN_ID_DESC: (R.run_id.desc(),),
    RunSort.SUITE: (R.suite_id.asc(), R.started_at.desc(), R.run_id.desc()),
}


@dataclass(frozen=True)
class RunFilters:
    verdict: str | None = None
    status: str | None = None
    suite_id: str | None = None
    config_sha256: str | None = None
    version: str | None = None
    started_from: datetime | None = None  # inclusive
    started_to: datetime | None = None  # exclusive


def _run_query(filters: RunFilters) -> Select[m.EvaluationRun, m.AgentVersion]:
    query = select(R, V).join(V, V.config_sha256 == R.config_sha256)
    if filters.verdict is not None:
        query = query.where(R.verdict == filters.verdict)
    if filters.status is not None:
        query = query.where(R.status == filters.status)
    if filters.suite_id is not None:
        query = query.where(R.suite_id == filters.suite_id)
    if filters.config_sha256 is not None:
        query = query.where(R.config_sha256 == filters.config_sha256)
    if filters.version is not None:
        query = query.where(V.version == filters.version)
    if filters.started_from is not None:
        query = query.where(R.started_at >= filters.started_from)
    if filters.started_to is not None:
        query = query.where(R.started_at < filters.started_to)
    return query


def runs_statement(
    filters: RunFilters, sort: RunSort, limit: int, offset: int
) -> Select[m.EvaluationRun, m.AgentVersion]:
    return _run_query(filters).order_by(*_RUN_ORDER[sort]).limit(limit).offset(offset)


def _summary_fields(run: m.EvaluationRun, version: m.AgentVersion) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "suite_id": run.suite_id,
        "source": run.source,
        "status": run.status,
        "verdict": run.verdict,
        "version": s.VersionRef(
            config_sha256=version.config_sha256,
            version=version.version,
            model=version.model,
            effort=version.effort,
        ),
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "trials": s.TrialCounts(
            planned=run.planned_trials,
            recorded=run.recorded_trials,
            passed=run.passed_trials,
            failed=run.failed_trials,
            inconclusive=run.inconclusive_trials,
            errored=run.errored_trials,
        ),
        "critical_violations": run.critical_violations,
        "cost": s.RunCost(
            agent_known_usd=run.agent_cost_known_usd,
            agent_upper_bound_usd=run.agent_cost_upper_usd,
            agent_complete=run.agent_cost_complete,
            judge_known_usd=run.judge_cost_known_usd,
            judge_upper_bound_usd=run.judge_cost_upper_usd,
            judge_complete=run.judge_cost_complete,
            embedding_upper_bound_usd=run.embedding_cost_upper_usd,
        ),
    }


def list_runs(
    session: Session, filters: RunFilters, sort: RunSort, limit: int, offset: int
) -> s.RunPage:
    total = session.scalar(select(func.count()).select_from(_run_query(filters).subquery()))
    rows = session.execute(runs_statement(filters, sort, limit, offset)).all()
    return s.RunPage(
        items=[s.RunSummary(**_summary_fields(r, v)) for r, v in rows],
        total=total or 0,
        limit=limit,
        offset=offset,
    )


def _trial_summary(t: m.Trial) -> s.TrialSummary:
    return s.TrialSummary(
        trial_id=t.id,
        case_id=t.case_id,
        trial_index=t.trial_index,
        outcome=t.outcome,
        critical_violation=t.critical_violation,
        proven_failure=t.proven_failure,
        finding=t.finding,
        agent_cost_usd=t.agent_cost_usd,
    )


def _trials_of(session: Session, run_id: str) -> Sequence[m.Trial]:
    return session.scalars(
        select(m.Trial)
        .where(m.Trial.run_id == run_id)
        .order_by(m.Trial.case_position, m.Trial.trial_index)
    ).all()


def get_run(session: Session, run_id: str) -> s.RunDetail | None:
    row = session.execute(
        select(R, V).join(V, V.config_sha256 == R.config_sha256).where(R.run_id == run_id)
    ).first()
    if row is None:
        return None
    run, version = row
    return s.RunDetail(
        **_summary_fields(run, version),
        notice=run.notice,
        git_sha=run.git_sha,
        trials_per_case=run.trials_per_case,
        persisted_at=run.persisted_at,
        trial_list=[_trial_summary(t) for t in _trials_of(session, run_id)],
    )


def get_run_cases(session: Session, run_id: str) -> s.RunCases | None:
    trials_per_case = session.scalar(select(R.trials_per_case).where(R.run_id == run_id))
    if trials_per_case is None:
        return None
    cases = session.scalars(
        select(m.RunCase).where(m.RunCase.run_id == run_id).order_by(m.RunCase.position)
    ).all()
    by_case: dict[str, list[m.Trial]] = {}
    for trial in _trials_of(session, run_id):
        by_case.setdefault(trial.case_id, []).append(trial)
    views = []
    for case in cases:
        trials = by_case.get(case.case_id, [])
        outcomes = [t.outcome for t in trials]
        views.append(
            s.CaseView(
                case_id=case.case_id,
                position=case.position,
                recorded=len(trials),
                passed=outcomes.count("passed"),
                failed=outcomes.count("failed"),
                inconclusive=outcomes.count("inconclusive"),
                errored=outcomes.count("errored"),
                critical_violations=sum(t.critical_violation for t in trials),
                trials=[_trial_summary(t) for t in trials],
            )
        )
    return s.RunCases(run_id=run_id, trials_per_case=trials_per_case, cases=views)


def _trial(session: Session, trial_id: int) -> m.Trial | None:
    return session.get(m.Trial, trial_id)


def get_trial(session: Session, trial_id: int) -> s.TrialDetail | None:
    trial = _trial(session, trial_id)
    if trial is None:
        return None
    traces = dict(
        session.execute(
            select(m.Trace.role, m.Trace.trace_id).where(m.Trace.trial_id == trial_id)
        ).all()  # .all(): a Result has keys(), so dict() would misread it
    )
    outcomes = dict(
        session.execute(
            select(m.AssertionResultRow.outcome, func.count())
            .where(m.AssertionResultRow.trial_id == trial_id)
            .group_by(m.AssertionResultRow.outcome)
            .order_by(m.AssertionResultRow.outcome)
        ).all()  # .all(): a Result has keys(), so dict() would misread it
    )
    kinds = session.scalars(
        select(m.JudgeResultRow.kind)
        .where(m.JudgeResultRow.trial_id == trial_id)
        .order_by(m.JudgeResultRow.kind)
    ).all()
    return s.TrialDetail(
        **_trial_summary(trial).model_dump(),
        run_id=trial.run_id,
        execution_complete=trial.execution_complete,
        infrastructure_failure=trial.infrastructure_failure,
        agent_status=trial.agent_status,
        errors=[s.TrialError(**e) for e in trial.errors],
        evidence_truncated=trial.evidence_truncated,
        agent_trace_id=traces.get("agent"),
        judge_trace_id=traces.get("judge"),
        assertion_outcomes=outcomes,
        judge_kinds=list(kinds),
    )


def _span_view(span: m.SpanRow) -> s.SpanView:
    return s.SpanView(
        span_id=span.span_id,
        parent_span_id=span.parent_span_id,
        seq=span.seq,
        kind=span.kind,
        name=span.name,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
        duration_ms=span.duration_ms,
        input=span.input,
        output=span.output,
        attributes=span.attributes,
        error=span.error,
    )


def get_trial_traces(session: Session, trial_id: int) -> s.TrialTraces | None:
    if _trial(session, trial_id) is None:
        return None
    traces = session.scalars(select(m.Trace).where(m.Trace.trial_id == trial_id)).all()
    spans: dict[Any, list[m.SpanRow]] = {t.trace_id: [] for t in traces}
    if traces:  # one query for the spans of both traces
        for span in session.scalars(
            select(m.SpanRow)
            .where(m.SpanRow.trace_id.in_(list(spans)))
            .order_by(m.SpanRow.trace_id, m.SpanRow.seq)
        ):
            spans[span.trace_id].append(span)
    views: dict[str, s.TraceView] = {}
    for trace in traces:
        views[trace.role] = s.TraceView(
            trace_id=trace.trace_id,
            role=trace.role,  # type: ignore[arg-type]  # CHECK constraint: agent | judge
            name=trace.name,
            status=trace.status,
            start_time=trace.start_time,
            end_time=trace.end_time,
            duration_ms=trace.duration_ms,
            attributes=trace.attributes,
            error=trace.error,
            spans=[_span_view(x) for x in spans[trace.trace_id]],
        )
    return s.TrialTraces(trial_id=trial_id, agent=views.get("agent"), judge=views.get("judge"))


def get_trial_assertions(session: Session, trial_id: int) -> s.TrialAssertions | None:
    trial = _trial(session, trial_id)
    if trial is None:
        return None
    rows = session.scalars(
        select(m.AssertionResultRow)
        .where(m.AssertionResultRow.trial_id == trial_id)
        .order_by(m.AssertionResultRow.position)
    ).all()
    return s.TrialAssertions(
        trial_id=trial_id,
        trial_outcome=trial.outcome,
        assertions=[
            s.AssertionView(
                assertion_id=a.assertion_id,
                position=a.position,
                kind=a.kind,
                critical=a.critical,
                outcome=a.outcome,
                explanation=a.explanation,
                expected=a.expected,
                actual=a.actual,
                evidence=a.evidence,
            )
            for a in rows
        ],
    )


def get_trial_judge(session: Session, trial_id: int) -> s.TrialJudge | None:
    trial = _trial(session, trial_id)
    if trial is None:
        return None
    rows = session.scalars(
        select(m.JudgeResultRow)
        .where(m.JudgeResultRow.trial_id == trial_id)
        .order_by(m.JudgeResultRow.kind)
    ).all()
    return s.TrialJudge(
        trial_id=trial_id,
        trial_outcome=trial.outcome,
        results=[
            s.JudgeResultView(
                kind=j.kind,
                template_version=j.template_version,
                template_sha256=j.template_sha256,
                status=j.status,
                verdict=j.verdict,
                reason=j.reason,
                trace_id=j.trace_id,
                requested_model=j.requested_model,
                responding_model=j.responding_model,
                response_id=j.response_id,
                input_tokens=j.input_tokens,
                output_tokens=j.output_tokens,
                cost_usd=j.cost_usd,
                problems=j.problems,
                passages=j.passages,
                claims=j.claims,
            )
            for j in rows
        ],
    )


def list_versions(session: Session, limit: int, offset: int) -> s.VersionPage:
    total = session.scalar(select(func.count()).select_from(V))
    stats = (
        select(
            R.config_sha256,
            func.count().label("runs"),
            func.min(R.started_at).label("first"),
            func.max(R.started_at).label("last"),
        )
        .group_by(R.config_sha256)
        .subquery()
    )
    rows = session.execute(
        select(V, stats.c.runs, stats.c.first, stats.c.last)
        .outerjoin(stats, stats.c.config_sha256 == V.config_sha256)
        .order_by(V.version, V.config_sha256)
        .limit(limit)
        .offset(offset)
    ).all()
    return s.VersionPage(
        items=[
            s.VersionView(
                config_sha256=v.config_sha256,
                version=v.version,
                model=v.model,
                effort=v.effort,
                settings=v.settings,
                runs=runs or 0,
                first_started_at=first,
                last_started_at=last,
            )
            for v, runs, first, last in rows
        ],
        total=total or 0,
        limit=limit,
        offset=offset,
    )


# --- comparison: rebuild the validated RunResult, then reuse agenttrace.runner.compare ----------


def load_run_result(session: Session, run_id: str) -> tuple[RunResult, CostEvidence | None] | None:
    """The run as the comparison CLI sees it, rebuilt from the database. `RunResult`'s own
    validators recompute counts, outcomes and the verdict, so a stored row that disagreed with
    them could not be compared."""
    run = session.get(R, run_id)
    if run is None:
        return None
    case_ids = session.scalars(
        select(m.RunCase.case_id).where(m.RunCase.run_id == run_id).order_by(m.RunCase.position)
    ).all()
    trials = _trials_of(session, run_id)
    ids = [t.id for t in trials]
    assertions: dict[int, list[m.AssertionResultRow]] = {i: [] for i in ids}
    summaries: dict[int, dict[str, Any]] = {}
    if ids:
        for a in session.scalars(
            select(m.AssertionResultRow)
            .where(m.AssertionResultRow.trial_id.in_(ids))
            .order_by(m.AssertionResultRow.trial_id, m.AssertionResultRow.position)
        ):
            assertions[a.trial_id].append(a)
        for row in session.execute(_trace_summary_statement(ids)):
            summary = summaries.setdefault(row.trial_id, _empty_summary(row))
            summary["spans_by_kind"][row.kind] = row.n
            summary["error_spans"] += row.errors
            summary["incomplete_spans"] += row.unfinished
    result = RunResult.model_validate(
        {
            "schema_version": run.result_schema_version,
            "run_id": run.run_id,
            "suite_id": run.suite_id,
            "source": run.source,
            "notice": run.notice,
            "case_ids": list(case_ids),
            "trials_per_case": run.trials_per_case,
            "planned_trials": run.planned_trials,
            "recorded_trials": run.recorded_trials,
            "status": run.status,
            "verdict": run.verdict,
            "counts": {
                "passed": run.passed_trials,
                "failed": run.failed_trials,
                "inconclusive": run.inconclusive_trials,
                "errored": run.errored_trials,
            },
            "critical_violations": run.critical_violations,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "trials": [
                _trial_result(t, assertions[t.id], summaries.get(t.id), run.source) for t in trials
            ],
        }
    )
    return result, _cost_evidence(run)


def _trace_summary_statement(trial_ids: Iterable[int]):  # returns a typed Select (inferred)
    """Per agent trace: span counts by kind, error and unfinished spans (summarize_trace)."""
    T, S = m.Trace, m.SpanRow
    return (
        select(
            T.trial_id,
            T.trace_id,
            T.status.label("trace_status"),
            S.kind,
            func.count().label("n"),
            func.count().filter(S.status == "error").label("errors"),
            func.count().filter(S.status.in_(("running", "incomplete"))).label("unfinished"),
        )
        .join(S, S.trace_id == T.trace_id)
        .where(T.trial_id.in_(list(trial_ids)), T.role == "agent")
        .group_by(T.trial_id, T.trace_id, T.status, S.kind)
    )


def _empty_summary(row: Any) -> dict[str, Any]:  # a row of _trace_summary_statement
    return {
        "trace_id": str(row.trace_id),
        "status": row.trace_status,
        "spans_by_kind": {},
        "error_spans": 0,
        "incomplete_spans": 0,
    }


def _trial_result(
    t: m.Trial,
    rows: list[m.AssertionResultRow],
    trace: dict[str, Any] | None,
    source: str,
) -> dict[str, Any]:
    evaluation = None
    if t.finding is not None:
        results = [
            {
                "assertion_id": a.assertion_id,
                "kind": a.kind,
                "critical": a.critical,
                "outcome": a.outcome,
                "explanation": a.explanation,
                "expected": a.expected,
                "actual": a.actual,
                "evidence": a.evidence,
            }
            for a in rows
        ]

        def ids(outcome: str) -> list[str]:
            return [a.assertion_id for a in rows if a.outcome == outcome]

        evaluation = {
            "case_id": t.case_id,
            "finding": t.finding,
            "critical_violation": any(a.critical and a.outcome == "failed" for a in rows),
            "results": results,
            "failed_ids": ids("failed"),
            "insufficient_ids": ids("insufficient_evidence"),
            "error_ids": ids("error"),
            "execution": {
                "complete": t.execution_complete,
                "infrastructure_failure": t.infrastructure_failure,
                "agent_status": t.agent_status,
                "source": source,
            },
        }
    return {
        "case_id": t.case_id,
        "trial_index": t.trial_index,
        "outcome": t.outcome,
        "critical_violation": t.critical_violation,
        "proven_failure": t.proven_failure,
        "evaluation": evaluation,
        "errors": t.errors,
        "trace": trace,
    }


def _cost_evidence(run: m.EvaluationRun) -> CostEvidence | None:
    """The same totals the comparison CLI computes from the cost files (runner.compare)."""
    if run.agent_cost_known_usd is None or run.agent_cost_upper_usd is None:
        return None
    known: Decimal = run.agent_cost_known_usd
    upper: Decimal = run.agent_cost_upper_usd
    complete = bool(run.agent_cost_complete)
    parts = ["agent"]
    if run.judge_cost_known_usd is not None and run.judge_cost_upper_usd is not None:
        known, upper = known + run.judge_cost_known_usd, upper + run.judge_cost_upper_usd
        complete = complete and bool(run.judge_cost_complete)
        parts.append("judge")
    if run.embedding_cost_upper_usd is not None:
        if run.embedding_cost_upper_usd > 0:  # only an upper bound: the total is not exact
            upper, complete = upper + run.embedding_cost_upper_usd, False
        parts.append("embeddings")
    return CostEvidence(
        known_usd=str(known), upper_bound_usd=str(upper), complete=complete, parts=tuple(parts)
    )


def cost_difference(a: CostEvidence | None, b: CostEvidence | None) -> s.CostDifference:
    if a is None or b is None:
        return s.CostDifference(known_usd=None, upper_bound_usd=None)
    upper = Decimal(b.upper_bound_usd) - Decimal(a.upper_bound_usd)
    known = Decimal(b.known_usd) - Decimal(a.known_usd) if a.complete and b.complete else None
    return s.CostDifference(known_usd=known, upper_bound_usd=upper)
