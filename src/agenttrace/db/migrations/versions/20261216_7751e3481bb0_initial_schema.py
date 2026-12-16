"""initial schema: the eight M3.2 tables

Generated with `alembic revision --autogenerate` from agenttrace.db.models, then reviewed by hand
against the ORM metadata (docs/progress.md, M3.3). Manual edits: splitting two long CHECK
expressions across lines (implicit string concatenation: same SQL), and un-doubling the `%` of
the modulo check, which autogenerate had escaped as `%%`. The schema is created
here, never by Base.metadata.create_all.

Revision ID: 7751e3481bb0
Revises:
Create Date: 2026-12-16 07:12:22.841263+00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "7751e3481bb0"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_versions",
        sa.Column("config_sha256", sa.Text(), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("effort", sa.Text(), nullable=True),
        sa.Column(
            "settings", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.CheckConstraint(
            "config_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_agent_versions_config_sha256_format")
        ),
        sa.PrimaryKeyConstraint("config_sha256", name=op.f("pk_agent_versions")),
    )
    op.create_table(
        "evaluation_runs",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("result_schema_version", sa.Integer(), nullable=False),
        sa.Column("suite_id", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("notice", sa.Text(), nullable=False),
        sa.Column("config_sha256", sa.Text(), nullable=False),
        sa.Column("git_sha", sa.Text(), nullable=True),
        sa.Column("trials_per_case", sa.Integer(), nullable=False),
        sa.Column("planned_trials", sa.Integer(), nullable=False),
        sa.Column("recorded_trials", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("passed_trials", sa.Integer(), nullable=False),
        sa.Column("failed_trials", sa.Integer(), nullable=False),
        sa.Column("inconclusive_trials", sa.Integer(), nullable=False),
        sa.Column("errored_trials", sa.Integer(), nullable=False),
        sa.Column("critical_violations", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("agent_cost_known_usd", sa.Numeric(), nullable=True),
        sa.Column("agent_cost_upper_usd", sa.Numeric(), nullable=True),
        sa.Column("agent_cost_complete", sa.Boolean(), nullable=True),
        sa.Column("judge_cost_known_usd", sa.Numeric(), nullable=True),
        sa.Column("judge_cost_upper_usd", sa.Numeric(), nullable=True),
        sa.Column("judge_cost_complete", sa.Boolean(), nullable=True),
        sa.Column("embedding_cost_upper_usd", sa.Numeric(), nullable=True),
        sa.Column(
            "manifest", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "cost_summaries",
            postgresql.JSONB(none_as_null=True, astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "persisted_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (recorded_trials = planned_trials)",
            name=op.f("ck_evaluation_runs_status_matches_counts"),
        ),
        sa.CheckConstraint(
            "git_sha IS NULL OR git_sha ~ '^[0-9a-f]{40}$'",
            name=op.f("ck_evaluation_runs_git_sha_format"),
        ),
        sa.CheckConstraint(
            "run_id ~ '^run-[0-9]{8}t[0-9]{6}z-[0-9a-f]{8}$'",
            name=op.f("ck_evaluation_runs_run_id_format"),
        ),
        sa.CheckConstraint(
            "source IN ('provider_run')", name=op.f("ck_evaluation_runs_source_persistable")
        ),
        sa.CheckConstraint(
            "status IN ('completed', 'incomplete')", name=op.f("ck_evaluation_runs_status_valid")
        ),
        sa.CheckConstraint(
            "suite_id ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'",
            name=op.f("ck_evaluation_runs_suite_id_format"),
        ),
        sa.CheckConstraint(
            "verdict IN ('PASS', 'FAIL', 'INCONCLUSIVE')",
            name=op.f("ck_evaluation_runs_verdict_valid"),
        ),
        sa.CheckConstraint(
            "agent_cost_known_usd <= agent_cost_upper_usd",
            name=op.f("ck_evaluation_runs_agent_cost_known_le_upper"),
        ),
        sa.CheckConstraint(
            "agent_cost_known_usd IS NULL OR agent_cost_known_usd >= 0",
            name=op.f("ck_evaluation_runs_agent_cost_known_usd_non_negative"),
        ),
        sa.CheckConstraint(
            "agent_cost_upper_usd IS NULL OR agent_cost_upper_usd >= 0",
            name=op.f("ck_evaluation_runs_agent_cost_upper_usd_non_negative"),
        ),
        sa.CheckConstraint(
            "critical_violations <= recorded_trials",
            name=op.f("ck_evaluation_runs_critical_within_recorded"),
        ),
        sa.CheckConstraint(
            "critical_violations IS NULL OR critical_violations >= 0",
            name=op.f("ck_evaluation_runs_critical_violations_non_negative"),
        ),
        sa.CheckConstraint(
            "embedding_cost_upper_usd IS NULL OR embedding_cost_upper_usd >= 0",
            name=op.f("ck_evaluation_runs_embedding_cost_upper_usd_non_negative"),
        ),
        sa.CheckConstraint(
            "errored_trials IS NULL OR errored_trials >= 0",
            name=op.f("ck_evaluation_runs_errored_trials_non_negative"),
        ),
        sa.CheckConstraint(
            "failed_trials IS NULL OR failed_trials >= 0",
            name=op.f("ck_evaluation_runs_failed_trials_non_negative"),
        ),
        sa.CheckConstraint(
            "finished_at >= started_at", name=op.f("ck_evaluation_runs_finished_after_started")
        ),
        sa.CheckConstraint(
            "inconclusive_trials IS NULL OR inconclusive_trials >= 0",
            name=op.f("ck_evaluation_runs_inconclusive_trials_non_negative"),
        ),
        sa.CheckConstraint(
            "judge_cost_known_usd <= judge_cost_upper_usd",
            name=op.f("ck_evaluation_runs_judge_cost_known_le_upper"),
        ),
        sa.CheckConstraint(
            "judge_cost_known_usd IS NULL OR judge_cost_known_usd >= 0",
            name=op.f("ck_evaluation_runs_judge_cost_known_usd_non_negative"),
        ),
        sa.CheckConstraint(
            "judge_cost_upper_usd IS NULL OR judge_cost_upper_usd >= 0",
            name=op.f("ck_evaluation_runs_judge_cost_upper_usd_non_negative"),
        ),
        sa.CheckConstraint(
            "passed_trials + failed_trials + inconclusive_trials + errored_trials"
            " = recorded_trials",
            name=op.f("ck_evaluation_runs_counts_sum_to_recorded"),
        ),
        sa.CheckConstraint(
            "passed_trials IS NULL OR passed_trials >= 0",
            name=op.f("ck_evaluation_runs_passed_trials_non_negative"),
        ),
        sa.CheckConstraint(
            # Autogenerate rendered this as `%%` (driver escaping); DDL here takes it literally,
            # and PostgreSQL rejected `integer %% integer`. Fixed by hand to one `%`.
            "planned_trials % trials_per_case = 0",
            name=op.f("ck_evaluation_runs_planned_is_cases_x_trials"),
        ),
        sa.CheckConstraint(
            "planned_trials >= 1", name=op.f("ck_evaluation_runs_planned_trials_positive")
        ),
        sa.CheckConstraint(
            "recorded_trials BETWEEN 0 AND planned_trials",
            name=op.f("ck_evaluation_runs_recorded_within_planned"),
        ),
        sa.CheckConstraint(
            "result_schema_version >= 1",
            name=op.f("ck_evaluation_runs_result_schema_version_positive"),
        ),
        sa.CheckConstraint(
            "trials_per_case BETWEEN 1 AND 20",
            name=op.f("ck_evaluation_runs_trials_per_case_range"),
        ),
        sa.ForeignKeyConstraint(
            ["config_sha256"],
            ["agent_versions.config_sha256"],
            name=op.f("fk_evaluation_runs_config_sha256_agent_versions"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_evaluation_runs")),
    )
    op.create_index(
        op.f("ix_evaluation_runs_config_sha256"), "evaluation_runs", ["config_sha256"], unique=False
    )
    op.create_index(
        "ix_evaluation_runs_suite_id_started_at",
        "evaluation_runs",
        ["suite_id", sa.literal_column("started_at DESC")],
        unique=False,
    )
    op.create_table(
        "run_cases",
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "case_id ~ '^[a-z0-9][a-z0-9_.-]{0,63}$'", name=op.f("ck_run_cases_case_id_format")
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_run_cases_position_non_negative")),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["evaluation_runs.run_id"],
            name=op.f("fk_run_cases_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id", "case_id", name=op.f("pk_run_cases")),
        sa.UniqueConstraint(
            "run_id", "case_id", "position", name=op.f("uq_run_cases_run_id_case_id_position")
        ),
        sa.UniqueConstraint("run_id", "position", name=op.f("uq_run_cases_run_id_position")),
    )
    op.create_table(
        "trials",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("case_id", sa.Text(), nullable=False),
        sa.Column("case_position", sa.Integer(), nullable=False),
        sa.Column("trial_index", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("critical_violation", sa.Boolean(), nullable=False),
        sa.Column("proven_failure", sa.Boolean(), nullable=False),
        sa.Column("finding", sa.Text(), nullable=True),
        sa.Column("execution_complete", sa.Boolean(), nullable=True),
        sa.Column("infrastructure_failure", sa.Text(), nullable=True),
        sa.Column("agent_status", sa.Text(), nullable=True),
        sa.Column(
            "errors", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column("agent_cost_usd", sa.Numeric(), nullable=True),
        sa.Column(
            "evidence", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column("evidence_truncated", sa.Boolean(), nullable=True),
        sa.CheckConstraint(
            "finding IS NOT NULL OR outcome = 'errored'",
            name=op.f("ck_trials_no_evaluation_errored"),
        ),
        sa.CheckConstraint(
            "finding IS NULL OR finding IN ('failed', 'evaluator_error', 'inconclusive', 'passed')",
            name=op.f("ck_trials_finding_valid"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(errors) = 'array'", name=op.f("ck_trials_errors_is_array")
        ),
        sa.CheckConstraint(
            "outcome <> 'failed' OR proven_failure", name=op.f("ck_trials_failed_is_proven")
        ),
        sa.CheckConstraint(
            "outcome IN ('passed', 'failed', 'inconclusive', 'errored')",
            name=op.f("ck_trials_outcome_valid"),
        ),
        sa.CheckConstraint(
            "outcome NOT IN ('passed', 'inconclusive') OR NOT proven_failure",
            name=op.f("ck_trials_passed_or_inconclusive_unproven"),
        ),
        sa.CheckConstraint(
            "(finding IS NULL) = (execution_complete IS NULL)",
            name=op.f("ck_trials_execution_with_evaluation"),
        ),
        sa.CheckConstraint(
            "NOT critical_violation OR proven_failure", name=op.f("ck_trials_critical_is_proven")
        ),
        sa.CheckConstraint(
            "agent_cost_usd IS NULL OR agent_cost_usd >= 0",
            name=op.f("ck_trials_agent_cost_usd_non_negative"),
        ),
        sa.CheckConstraint(
            "finding IS NOT NULL OR jsonb_array_length(errors) > 0",
            name=op.f("ck_trials_evaluation_or_errors"),
        ),
        sa.CheckConstraint("trial_index >= 0", name=op.f("ck_trials_trial_index_non_negative")),
        sa.ForeignKeyConstraint(
            ["run_id", "case_id", "case_position"],
            ["run_cases.run_id", "run_cases.case_id", "run_cases.position"],
            name=op.f("fk_trials_run_id_case_id_case_position_run_cases"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trials")),
        sa.UniqueConstraint(
            "run_id", "case_id", "trial_index", name=op.f("uq_trials_run_id_case_id_trial_index")
        ),
    )
    op.create_table(
        "assertion_results",
        sa.Column("trial_id", sa.BigInteger(), nullable=False),
        sa.Column("assertion_id", sa.Text(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("critical", sa.Boolean(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column(
            "expected", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "actual", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "evidence", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.CheckConstraint(
            "jsonb_typeof(evidence) = 'array'", name=op.f("ck_assertion_results_evidence_is_array")
        ),
        sa.CheckConstraint(
            "outcome IN ('passed', 'failed', 'insufficient_evidence', 'error')",
            name=op.f("ck_assertion_results_outcome_valid"),
        ),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_assertion_results_position_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["trials.id"],
            name=op.f("fk_assertion_results_trial_id_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("trial_id", "assertion_id", name=op.f("pk_assertion_results")),
        sa.UniqueConstraint(
            "trial_id", "position", name=op.f("uq_assertion_results_trial_id_position")
        ),
    )
    op.create_table(
        "traces",
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("trial_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Double(), nullable=True),
        sa.Column(
            "attributes", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "error", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.CheckConstraint("role IN ('agent', 'judge')", name=op.f("ck_traces_role_valid")),
        sa.CheckConstraint(
            "status IN ('running', 'ok', 'error', 'incomplete')",
            name=op.f("ck_traces_status_valid"),
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name=op.f("ck_traces_duration_ms_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"], ["trials.id"], name=op.f("fk_traces_trial_id_trials"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("trace_id", name=op.f("pk_traces")),
        sa.UniqueConstraint("trial_id", "role", name=op.f("uq_traces_trial_id_role")),
        sa.UniqueConstraint(
            "trial_id", "trace_id", "role", name=op.f("uq_traces_trial_id_trace_id_role")
        ),
    )
    op.create_table(
        "judge_results",
        sa.Column("trial_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("template_version", sa.Text(), nullable=False),
        sa.Column("template_sha256", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("trace_id", sa.UUID(), nullable=True),
        sa.Column("trace_role", sa.Text(), server_default="judge", nullable=False),
        sa.Column("requested_model", sa.Text(), nullable=True),
        sa.Column("responding_model", sa.Text(), nullable=True),
        sa.Column("response_id", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(), nullable=True),
        sa.Column("answer_sha256", sa.Text(), nullable=True),
        sa.Column(
            "problems", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "passages", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "claims", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "call", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.CheckConstraint(
            "(status = 'assessed') = (reason IS NULL)",
            name=op.f("ck_judge_results_reason_unless_assessed"),
        ),
        sa.CheckConstraint(
            "(status = 'assessed') = (verdict IS NOT NULL)",
            name=op.f("ck_judge_results_verdict_only_when_assessed"),
        ),
        sa.CheckConstraint("kind IN ('groundedness')", name=op.f("ck_judge_results_kind_valid")),
        sa.CheckConstraint(
            "status IN ('assessed', 'not_assessed', 'invalid_response', 'judge_error')",
            name=op.f("ck_judge_results_status_valid"),
        ),
        sa.CheckConstraint(
            "template_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_judge_results_template_sha256_format"),
        ),
        sa.CheckConstraint(
            "trace_role = 'judge'", name=op.f("ck_judge_results_trace_role_is_judge")
        ),
        sa.CheckConstraint(
            "verdict IS NULL OR verdict IN ('supported', 'unsupported', 'contradicted',"
            " 'uncertain', 'no_assessable_claims')",
            name=op.f("ck_judge_results_verdict_valid"),
        ),
        sa.CheckConstraint(
            "cost_usd IS NULL OR cost_usd >= 0", name=op.f("ck_judge_results_cost_usd_non_negative")
        ),
        sa.CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name=op.f("ck_judge_results_input_tokens_non_negative"),
        ),
        sa.CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name=op.f("ck_judge_results_output_tokens_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["trial_id", "trace_id", "trace_role"],
            ["traces.trial_id", "traces.trace_id", "traces.role"],
            name=op.f("fk_judge_results_trial_id_trace_id_trace_role_traces"),
            ondelete="CASCADE",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["trials.id"],
            name=op.f("fk_judge_results_trial_id_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("trial_id", "kind", name=op.f("pk_judge_results")),
    )
    op.create_table(
        "spans",
        sa.Column("span_id", sa.UUID(), nullable=False),
        sa.Column("trace_id", sa.UUID(), nullable=False),
        sa.Column("parent_span_id", sa.UUID(), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Double(), nullable=True),
        sa.Column(
            "input", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "output", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.Column(
            "attributes", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=False
        ),
        sa.Column(
            "error", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True
        ),
        sa.CheckConstraint(
            "kind IN ('agent', 'llm', 'tool', 'retrieval', 'judge')",
            name=op.f("ck_spans_kind_valid"),
        ),
        sa.CheckConstraint(
            "status <> 'incomplete' OR (end_time IS NULL AND duration_ms IS NULL)",
            name=op.f("ck_spans_incomplete_has_no_end"),
        ),
        sa.CheckConstraint(
            "status IN ('running', 'ok', 'error', 'incomplete')", name=op.f("ck_spans_status_valid")
        ),
        sa.CheckConstraint(
            "duration_ms IS NULL OR duration_ms >= 0",
            name=op.f("ck_spans_duration_ms_non_negative"),
        ),
        sa.CheckConstraint(
            "parent_span_id IS NULL OR parent_span_id <> span_id",
            name=op.f("ck_spans_not_own_parent"),
        ),
        sa.CheckConstraint("seq >= 0", name=op.f("ck_spans_seq_non_negative")),
        sa.ForeignKeyConstraint(
            ["trace_id", "parent_span_id"],
            ["spans.trace_id", "spans.span_id"],
            name=op.f("fk_spans_trace_id_parent_span_id_spans"),
            ondelete="CASCADE",
            initially="DEFERRED",
            deferrable=True,
        ),
        sa.ForeignKeyConstraint(
            ["trace_id"],
            ["traces.trace_id"],
            name=op.f("fk_spans_trace_id_traces"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("span_id", name=op.f("pk_spans")),
        sa.UniqueConstraint("trace_id", "seq", name=op.f("uq_spans_trace_id_seq")),
        sa.UniqueConstraint("trace_id", "span_id", name=op.f("uq_spans_trace_id_span_id")),
    )
    op.create_index(
        op.f("ix_spans_trace_id_parent_span_id"),
        "spans",
        ["trace_id", "parent_span_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_spans_trace_id_parent_span_id"), table_name="spans")
    op.drop_table("spans")
    op.drop_table("judge_results")
    op.drop_table("traces")
    op.drop_table("assertion_results")
    op.drop_table("trials")
    op.drop_table("run_cases")
    op.drop_index("ix_evaluation_runs_suite_id_started_at", table_name="evaluation_runs")
    op.drop_index(op.f("ix_evaluation_runs_config_sha256"), table_name="evaluation_runs")
    op.drop_table("evaluation_runs")
    op.drop_table("agent_versions")
