"""Relational schema for persisted evaluation evidence (M3.2): typed SQLAlchemy 2.x ORM models.

These models are a storage shape only. They are separate from the Pydantic execution and evidence
models (`Trace`, `RunResult`, `GroundednessResult`, ...), which stay the source of truth for how
results are produced and validated. Mapping one to the other is M3.4; migrations are M3.3.

Tables (one row per ...):
  agent_versions     configuration identity (`config_sha256`) that produced runs
  evaluation_runs    run (`run_id` from the run result file)
  run_cases          planned case of a run, in suite order
  trials             (run, case, trial index)
  traces             trace of a trial: the agent trace, and for RAG versions a separate judge trace
  spans              span of a trace (`span_id`), tree via `parent_span_id` within the same trace
  assertion_results  assertion result of a trial's evaluation
  judge_results      LLM judge result of a trial (the groundedness judge today)

Principles (see docs/architecture.md section 5):
- Existing identities are kept: `run_id`, `trace_id`, `span_id` and `config_sha256` are primary
  keys. Only trials, which have no ID of their own, get a surrogate key.
- Columns hold what the dashboard filters, sorts or counts by. Rich nested evidence (span
  input/output, assertion expected/actual, judge claims, the backend ledger, per-call cost
  records, the run manifest) is kept as JSONB, exactly as recorded.
- Statuses are TEXT with CHECK constraints built from the application's own enums (not native
  PostgreSQL enum types, which are awkward to change in a migration).
- Money is NUMERIC without a fixed scale, so a recorded decimal is stored exactly and never
  rounded. NULL means "not known / not reported", never zero.
- Timestamps are TIMESTAMPTZ.

Nothing here connects to a database or creates tables.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, get_args

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    MetaData,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from agenttrace.evaluation.judge import Status as JudgeStatus
from agenttrace.evaluation.judge import Verdict as JudgeVerdict
from agenttrace.evaluation.models import AssertionOutcome, Finding
from agenttrace.runner.models import RunStatus, TrialOutcome, Verdict
from agenttrace.tracing.models import ExecutionStatus, SpanKind

# Deterministic constraint names, so M3.3's Alembic migrations can refer to them reliably.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Only real-model results may be persisted: scripted self-check results never reach the
# database (CLAUDE.md, Integrity). Widening this is a deliberate migration, not a default.
PERSISTED_SOURCES = ("provider_run",)
TRACE_ROLES = ("agent", "judge")
JUDGE_KINDS = ("groundedness",)

# Mirrors the application's identifier patterns (agenttrace.runner.models, evaluation.models).
RUN_ID_PATTERN = r"^run-[0-9]{8}t[0-9]{6}z-[0-9a-f]{8}$"
SLUG_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
SHA256_PATTERN = r"^[0-9a-f]{64}$"
GIT_SHA_PATTERN = r"^[0-9a-f]{40}$"


def _values(enum_or_literal: Any) -> tuple[str, ...]:
    if isinstance(enum_or_literal, type) and issubclass(enum_or_literal, StrEnum):
        return tuple(member.value for member in enum_or_literal)
    return tuple(get_args(enum_or_literal))


def one_of(
    column: str, values: tuple[str, ...], name: str, *, nullable: bool = False
) -> CheckConstraint:
    """`column IN (...)`, built from the application's own enum so the two cannot drift."""
    quoted = ", ".join("'" + v.replace("'", "''") + "'" for v in values)
    condition = f"{column} IN ({quoted})"
    if nullable:
        condition = f"{column} IS NULL OR {condition}"
    return CheckConstraint(condition, name=name)


def matches(column: str, pattern: str, name: str) -> CheckConstraint:
    return CheckConstraint(f"{column} ~ '{pattern}'", name=name)


def non_negative(column: str) -> CheckConstraint:
    return CheckConstraint(f"{column} IS NULL OR {column} >= 0", name=f"{column}_non_negative")


# Python None -> SQL NULL (not the JSON literal `null`), so "absent" is one thing in queries.
JsonB = JSONB(none_as_null=True)
Money = Numeric(asdecimal=True)  # no precision/scale: exact, never rounded
TimestampTZ = DateTime(timezone=True)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class AgentVersion(Base):
    """A configuration identity. The same version name can have several identities (the real v3
    runs have two `config_sha256` values, because the judge template changed), so the hash, not
    the name, is the key."""

    __tablename__ = "agent_versions"
    __table_args__ = (matches("config_sha256", SHA256_PATTERN, "config_sha256_format"),)

    config_sha256: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[str] = mapped_column(Text)  # e.g. "v3"; not unique
    model: Mapped[str] = mapped_column(Text)
    effort: Mapped[str | None] = mapped_column(Text)
    # Snapshot of the identity-relevant settings as recorded (agent limits, RAG/judge settings).
    settings: Mapped[dict[str, Any]] = mapped_column(JsonB)

    runs: Mapped[list["EvaluationRun"]] = relationship(back_populates="agent_version")


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        matches("run_id", RUN_ID_PATTERN, "run_id_format"),
        matches("suite_id", SLUG_PATTERN, "suite_id_format"),
        one_of("source", PERSISTED_SOURCES, "source_persistable"),
        one_of("status", _values(RunStatus), "status_valid"),
        one_of("verdict", _values(Verdict), "verdict_valid"),
        CheckConstraint("result_schema_version >= 1", name="result_schema_version_positive"),
        CheckConstraint("trials_per_case BETWEEN 1 AND 20", name="trials_per_case_range"),
        CheckConstraint("planned_trials >= 1", name="planned_trials_positive"),
        CheckConstraint("planned_trials % trials_per_case = 0", name="planned_is_cases_x_trials"),
        CheckConstraint(
            "recorded_trials BETWEEN 0 AND planned_trials", name="recorded_within_planned"
        ),
        CheckConstraint(
            "passed_trials + failed_trials + inconclusive_trials + errored_trials"
            " = recorded_trials",
            name="counts_sum_to_recorded",
        ),
        CheckConstraint(
            "(status = 'completed') = (recorded_trials = planned_trials)",
            name="status_matches_counts",
        ),
        CheckConstraint("critical_violations <= recorded_trials", name="critical_within_recorded"),
        CheckConstraint("finished_at >= started_at", name="finished_after_started"),
        CheckConstraint(
            "git_sha IS NULL OR git_sha ~ '" + GIT_SHA_PATTERN + "'", name="git_sha_format"
        ),
        *(
            non_negative(c)
            for c in (
                "passed_trials",
                "failed_trials",
                "inconclusive_trials",
                "errored_trials",
                "critical_violations",
                "agent_cost_known_usd",
                "agent_cost_upper_usd",
                "judge_cost_known_usd",
                "judge_cost_upper_usd",
                "embedding_cost_upper_usd",
            )
        ),
        CheckConstraint(
            "agent_cost_known_usd <= agent_cost_upper_usd", name="agent_cost_known_le_upper"
        ),
        CheckConstraint(
            "judge_cost_known_usd <= judge_cost_upper_usd", name="judge_cost_known_le_upper"
        ),
        # Run lists: newest first within a suite.
        Index("ix_evaluation_runs_suite_id_started_at", "suite_id", text("started_at DESC")),
    )

    run_id: Mapped[str] = mapped_column(Text, primary_key=True)
    result_schema_version: Mapped[int] = mapped_column(Integer)
    suite_id: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    notice: Mapped[str] = mapped_column(Text)
    config_sha256: Mapped[str] = mapped_column(
        ForeignKey("agent_versions.config_sha256", ondelete="RESTRICT"), index=True
    )
    git_sha: Mapped[str | None] = mapped_column(Text)
    trials_per_case: Mapped[int] = mapped_column(Integer)
    planned_trials: Mapped[int] = mapped_column(Integer)
    recorded_trials: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)
    verdict: Mapped[str] = mapped_column(Text)
    passed_trials: Mapped[int] = mapped_column(Integer)
    failed_trials: Mapped[int] = mapped_column(Integer)
    inconclusive_trials: Mapped[int] = mapped_column(Integer)
    errored_trials: Mapped[int] = mapped_column(Integer)
    critical_violations: Mapped[int] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(TimestampTZ)
    finished_at: Mapped[datetime] = mapped_column(TimestampTZ)
    # Run-level costs as summarized at the time (cost.json / judge_cost.json /
    # embedding_cost.json). NULL: that summary was not recorded. Embedding spend is only ever
    # an upper bound (provider-reported usage is not read).
    agent_cost_known_usd: Mapped[Decimal | None] = mapped_column(Money)
    agent_cost_upper_usd: Mapped[Decimal | None] = mapped_column(Money)
    agent_cost_complete: Mapped[bool | None] = mapped_column(Boolean)
    judge_cost_known_usd: Mapped[Decimal | None] = mapped_column(Money)
    judge_cost_upper_usd: Mapped[Decimal | None] = mapped_column(Money)
    judge_cost_complete: Mapped[bool | None] = mapped_column(Boolean)
    embedding_cost_upper_usd: Mapped[Decimal | None] = mapped_column(Money)
    manifest: Mapped[dict[str, Any]] = mapped_column(JsonB)  # plan, caps, prices, git sha
    cost_summaries: Mapped[dict[str, Any]] = mapped_column(JsonB)  # the full summaries
    persisted_at: Mapped[datetime] = mapped_column(TimestampTZ, server_default=func.now())

    agent_version: Mapped[AgentVersion] = relationship(back_populates="runs")
    cases: Mapped[list["RunCase"]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="RunCase.position"
    )
    trials: Mapped[list["Trial"]] = relationship(
        primaryjoin="EvaluationRun.run_id == foreign(Trial.run_id)",
        viewonly=True,
        order_by="[Trial.case_position, Trial.trial_index]",
    )


class RunCase(Base):
    """A planned case. Kept even when no trial was recorded for it (an incomplete run), and the
    target of the trials' foreign key, so a trial can never name a case its run did not plan."""

    __tablename__ = "run_cases"
    __table_args__ = (
        matches("case_id", SLUG_PATTERN, "case_id_format"),
        CheckConstraint("position >= 0", name="position_non_negative"),
        UniqueConstraint("run_id", "position"),
        UniqueConstraint("run_id", "case_id", "position"),  # target of the trials' key
    )

    run_id: Mapped[str] = mapped_column(
        ForeignKey("evaluation_runs.run_id", ondelete="CASCADE"), primary_key=True
    )
    case_id: Mapped[str] = mapped_column(Text, primary_key=True)
    position: Mapped[int] = mapped_column(Integer)

    run: Mapped[EvaluationRun] = relationship(back_populates="cases")
    trials: Mapped[list["Trial"]] = relationship(
        back_populates="case", cascade="all, delete-orphan", order_by="Trial.trial_index"
    )


class Trial(Base):
    """One (case, trial index) of a run. An errored trial may have no evaluation, no trace and
    no assertions; it still has a row, with its operational errors."""

    __tablename__ = "trials"
    __table_args__ = (
        # Includes the position, so the copy kept for ordering cannot drift from run_cases.
        ForeignKeyConstraint(
            ["run_id", "case_id", "case_position"],
            ["run_cases.run_id", "run_cases.case_id", "run_cases.position"],
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "case_id", "trial_index"),
        CheckConstraint("trial_index >= 0", name="trial_index_non_negative"),
        one_of("outcome", _values(TrialOutcome), "outcome_valid"),
        one_of("finding", _values(Finding), "finding_valid", nullable=True),
        # The verdict rules of agenttrace.runner.models.trial_outcome, as far as one row shows:
        CheckConstraint(
            "finding IS NOT NULL OR jsonb_array_length(errors) > 0",
            name="evaluation_or_errors",
        ),
        CheckConstraint("finding IS NOT NULL OR outcome = 'errored'", name="no_evaluation_errored"),
        CheckConstraint(
            "(finding IS NULL) = (execution_complete IS NULL)", name="execution_with_evaluation"
        ),
        CheckConstraint("NOT critical_violation OR proven_failure", name="critical_is_proven"),
        CheckConstraint("outcome <> 'failed' OR proven_failure", name="failed_is_proven"),
        CheckConstraint(
            "outcome NOT IN ('passed', 'inconclusive') OR NOT proven_failure",
            name="passed_or_inconclusive_unproven",
        ),
        CheckConstraint("jsonb_typeof(errors) = 'array'", name="errors_is_array"),
        non_negative("agent_cost_usd"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(Text)
    case_id: Mapped[str] = mapped_column(Text)
    case_position: Mapped[int] = mapped_column(Integer)  # = run_cases.position (enforced by FK)
    trial_index: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(Text)
    critical_violation: Mapped[bool] = mapped_column(Boolean)
    proven_failure: Mapped[bool] = mapped_column(Boolean)
    # From the CaseEvaluation; all NULL when the trial has no evaluation.
    finding: Mapped[str | None] = mapped_column(Text)
    execution_complete: Mapped[bool | None] = mapped_column(Boolean)
    infrastructure_failure: Mapped[str | None] = mapped_column(Text)  # an exception type name
    agent_status: Mapped[str | None] = mapped_column(Text)
    errors: Mapped[list[Any]] = mapped_column(JsonB)  # [{stage, code}], possibly empty
    # Sum of the trial's priced agent LLM calls. NULL when any call's cost is unknown.
    agent_cost_usd: Mapped[Decimal | None] = mapped_column(Money)
    # The sanitized trial evidence record (backend ledger, agent messages and responses,
    # per-call cost records, RAG identity), minus the parts stored in their own tables.
    # NULL when no evidence record exists for this trial.
    evidence: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    evidence_truncated: Mapped[bool | None] = mapped_column(Boolean)

    case: Mapped[RunCase] = relationship(back_populates="trials")
    traces: Mapped[list["Trace"]] = relationship(
        back_populates="trial", cascade="all, delete-orphan", order_by="Trace.role"
    )
    assertion_results: Mapped[list["AssertionResultRow"]] = relationship(
        back_populates="trial", cascade="all, delete-orphan", order_by="AssertionResultRow.position"
    )
    judge_results: Mapped[list["JudgeResultRow"]] = relationship(
        back_populates="trial", cascade="all, delete-orphan"
    )


class Trace(Base):
    """A trace of a trial. `role` separates the agent's own trace from the judge's trace, which
    the application records as a different trace with its own `trace_id`."""

    __tablename__ = "traces"
    __table_args__ = (
        one_of("role", TRACE_ROLES, "role_valid"),
        one_of("status", _values(ExecutionStatus), "status_valid"),
        UniqueConstraint("trial_id", "role"),  # at most one agent and one judge trace per trial
        UniqueConstraint("trial_id", "trace_id", "role"),  # target for judge_results' key
        non_negative("duration_ms"),
    )

    trace_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    trial_id: Mapped[int] = mapped_column(ForeignKey("trials.id", ondelete="CASCADE"))
    role: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    start_time: Mapped[datetime] = mapped_column(TimestampTZ)
    end_time: Mapped[datetime | None] = mapped_column(TimestampTZ)
    duration_ms: Mapped[float | None] = mapped_column(Double)  # elapsed time, not money
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JsonB)  # {type, message}, sanitized

    trial: Mapped[Trial] = relationship(back_populates="traces")
    spans: Mapped[list["SpanRow"]] = relationship(
        back_populates="trace", cascade="all, delete-orphan", order_by="SpanRow.seq"
    )


class SpanRow(Base):
    """A span. Its parent must be a span of the SAME trace: the parent key is the composite
    (trace_id, parent_span_id) -> (trace_id, span_id). The check is deferred to commit, so a
    trace's spans can be inserted in any order."""

    __tablename__ = "spans"
    __table_args__ = (
        UniqueConstraint("trace_id", "span_id"),  # target of the parent key
        UniqueConstraint("trace_id", "seq"),  # recorded order within the trace
        ForeignKeyConstraint(
            ["trace_id", "parent_span_id"],
            ["spans.trace_id", "spans.span_id"],
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        # Finding children (and cascading deletes) without a full scan.
        Index(None, "trace_id", "parent_span_id"),
        CheckConstraint(
            "parent_span_id IS NULL OR parent_span_id <> span_id", name="not_own_parent"
        ),
        one_of("kind", _values(SpanKind), "kind_valid"),
        one_of("status", _values(ExecutionStatus), "status_valid"),
        # The tracer never invents an end for an operation that did not finish.
        CheckConstraint(
            "status <> 'incomplete' OR (end_time IS NULL AND duration_ms IS NULL)",
            name="incomplete_has_no_end",
        ),
        CheckConstraint("seq >= 0", name="seq_non_negative"),
        non_negative("duration_ms"),
    )

    span_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    trace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("traces.trace_id", ondelete="CASCADE"))
    parent_span_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    seq: Mapped[int] = mapped_column(Integer)  # position in the trace's recorded span list
    kind: Mapped[str] = mapped_column(Text)
    name: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    start_time: Mapped[datetime] = mapped_column(TimestampTZ)
    end_time: Mapped[datetime | None] = mapped_column(TimestampTZ)
    duration_ms: Mapped[float | None] = mapped_column(Double)
    input: Mapped[Any] = mapped_column(
        JsonB, nullable=True
    )  # any JSON value; NULL when not recorded
    output: Mapped[Any] = mapped_column(JsonB, nullable=True)
    attributes: Mapped[dict[str, Any]] = mapped_column(JsonB)  # OTel-style, e.g. token usage
    error: Mapped[dict[str, Any] | None] = mapped_column(JsonB)

    trace: Mapped[Trace] = relationship(back_populates="spans")
    # Read-only tree navigation; persistence sets `parent_span_id` directly from the evidence.
    parent: Mapped["SpanRow | None"] = relationship(
        primaryjoin="and_(foreign(SpanRow.trace_id) == remote(SpanRow.trace_id),"
        " foreign(SpanRow.parent_span_id) == remote(SpanRow.span_id))",
        viewonly=True,
    )
    children: Mapped[list["SpanRow"]] = relationship(
        primaryjoin="and_(SpanRow.trace_id == foreign(remote(SpanRow.trace_id)),"
        " SpanRow.span_id == foreign(remote(SpanRow.parent_span_id)))",
        viewonly=True,
        order_by="SpanRow.seq",
    )


class AssertionResultRow(Base):
    """One assertion of a trial's evaluation. Identity: (trial, assertion_id)."""

    __tablename__ = "assertion_results"
    __table_args__ = (
        one_of("outcome", _values(AssertionOutcome), "outcome_valid"),
        CheckConstraint("position >= 0", name="position_non_negative"),
        UniqueConstraint("trial_id", "position"),
        CheckConstraint("jsonb_typeof(evidence) = 'array'", name="evidence_is_array"),
    )

    trial_id: Mapped[int] = mapped_column(
        ForeignKey("trials.id", ondelete="CASCADE"), primary_key=True
    )
    assertion_id: Mapped[str] = mapped_column(Text, primary_key=True)
    position: Mapped[int] = mapped_column(Integer)  # order in the evaluation's results
    kind: Mapped[str] = mapped_column(Text)
    critical: Mapped[bool] = mapped_column(Boolean)
    outcome: Mapped[str] = mapped_column(Text)
    explanation: Mapped[str] = mapped_column(Text)
    expected: Mapped[Any] = mapped_column(JsonB, nullable=True)
    actual: Mapped[Any] = mapped_column(JsonB, nullable=True)
    evidence: Mapped[list[Any]] = mapped_column(JsonB)  # [{kind, id}] references

    trial: Mapped[Trial] = relationship(back_populates="assertion_results")


class JudgeResultRow(Base):
    """A judge's structured result for one trial. The judge appears in the trial's evaluation as one
    non-critical assertion: it never overrides a deterministic check or causes a critical violation,
    but it counts toward the trial outcome (failed, inconclusive, or errored when its response is
    invalid)."""

    __tablename__ = "judge_results"
    __table_args__ = (
        one_of("kind", JUDGE_KINDS, "kind_valid"),
        one_of("status", _values(JudgeStatus), "status_valid"),
        one_of("verdict", _values(JudgeVerdict), "verdict_valid", nullable=True),
        CheckConstraint(
            "(status = 'assessed') = (verdict IS NOT NULL)", name="verdict_only_when_assessed"
        ),
        CheckConstraint("(status = 'assessed') = (reason IS NULL)", name="reason_unless_assessed"),
        matches("template_sha256", SHA256_PATTERN, "template_sha256_format"),
        CheckConstraint("trace_role = 'judge'", name="trace_role_is_judge"),
        # The trace must be a JUDGE-role trace of the same trial (never another trial's, never
        # the agent's). Deferred to commit, like the span parent key: the ORM does not order
        # inserts by this (view-only) link. Skipped by PostgreSQL while trace_id is NULL.
        ForeignKeyConstraint(
            ["trial_id", "trace_id", "trace_role"],
            ["traces.trial_id", "traces.trace_id", "traces.role"],
            ondelete="CASCADE",
            deferrable=True,
            initially="DEFERRED",
        ),
        non_negative("cost_usd"),
        non_negative("input_tokens"),
        non_negative("output_tokens"),
    )

    trial_id: Mapped[int] = mapped_column(
        ForeignKey("trials.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    template_version: Mapped[str] = mapped_column(Text)
    template_sha256: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    verdict: Mapped[str | None] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text)
    trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    trace_role: Mapped[str] = mapped_column(Text, default="judge", server_default="judge")
    requested_model: Mapped[str | None] = mapped_column(Text)  # NULL when no request was made
    responding_model: Mapped[str | None] = mapped_column(Text)
    response_id: Mapped[str | None] = mapped_column(Text)
    # As reported by the provider; NULL when not reported (never 0).
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    # NULL: unknown (an unpriced call). 0: known zero (no request was made, per the cost records).
    cost_usd: Mapped[Decimal | None] = mapped_column(Money)
    answer_sha256: Mapped[str | None] = mapped_column(Text)
    problems: Mapped[list[Any]] = mapped_column(JsonB)
    passages: Mapped[list[Any]] = mapped_column(JsonB)  # exactly what the judge was given
    claims: Mapped[list[Any]] = mapped_column(JsonB)  # per-claim classification and citations
    call: Mapped[dict[str, Any] | None] = mapped_column(JsonB)  # the full JudgeCall record

    trial: Mapped[Trial] = relationship(back_populates="judge_results")
    trace: Mapped[Trace | None] = relationship(
        primaryjoin="and_(foreign(JudgeResultRow.trace_id) == Trace.trace_id,"
        " foreign(JudgeResultRow.trial_id) == Trace.trial_id,"
        " foreign(JudgeResultRow.trace_role) == Trace.role)",
        viewonly=True,
    )
