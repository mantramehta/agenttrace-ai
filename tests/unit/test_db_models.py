"""ORM schema (M3.2), checked offline from the SQLAlchemy metadata: no database is contacted."""

import re
import warnings

import pytest
from sqlalchemy import Boolean, DateTime, Double, Integer, Numeric, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import (
    CheckConstraint,
    CreateTable,
    ForeignKeyConstraint,
    Table,
    UniqueConstraint,
)

from agenttrace.db import models as m
from agenttrace.evaluation.judge import Status as JudgeStatus
from agenttrace.evaluation.judge import Verdict as JudgeVerdict
from agenttrace.evaluation.models import AssertionOutcome, Finding
from agenttrace.runner.models import RunStatus, TrialOutcome, Verdict
from agenttrace.tracing.models import ExecutionStatus, SpanKind

TABLES = {
    "agent_versions",
    "evaluation_runs",
    "run_cases",
    "trials",
    "traces",
    "spans",
    "assertion_results",
    "judge_results",
}


def table(name: str) -> Table:
    return m.Base.metadata.tables[name]


def pk(name: str) -> list[str]:
    return [c.name for c in table(name).primary_key.columns]


def fks(name: str) -> set[tuple[tuple[str, ...], str, tuple[str, ...], str | None]]:
    result = set()
    for c in table(name).constraints:
        if isinstance(c, ForeignKeyConstraint):
            result.add(
                (
                    tuple(c.column_keys),
                    c.referred_table.name,
                    tuple(e.column.name for e in c.elements),
                    c.ondelete,
                )
            )
    return result


def uniques(name: str) -> set[tuple[str, ...]]:
    return {
        tuple(col.name for col in c.columns)
        for c in table(name).constraints
        if isinstance(c, UniqueConstraint)
    }


def check_sql(name: str, constraint: str) -> str:
    for c in table(name).constraints:
        if isinstance(c, CheckConstraint) and c.name == f"ck_{name}_{constraint}":
            return str(c.sqltext)
    raise AssertionError(f"no check {constraint} on {name}")


def allowed(sql: str) -> set[str]:
    return set(re.findall(r"'([^']*)'", sql.split(" IN ", 1)[1]))


def test_exactly_the_designed_tables() -> None:
    assert set(m.Base.metadata.tables) == TABLES


def test_mappers_configure_without_warnings() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        configure_mappers()


def test_primary_keys_preserve_application_identities() -> None:
    assert pk("agent_versions") == ["config_sha256"]
    assert pk("evaluation_runs") == ["run_id"]
    assert pk("run_cases") == ["run_id", "case_id"]
    assert pk("trials") == ["id"]  # trials have no identity of their own
    assert pk("traces") == ["trace_id"]
    assert pk("spans") == ["span_id"]
    assert pk("assertion_results") == ["trial_id", "assertion_id"]
    assert pk("judge_results") == ["trial_id", "kind"]
    assert isinstance(table("traces").c.trace_id.type, UUID)
    assert isinstance(table("spans").c.span_id.type, UUID)
    assert isinstance(table("evaluation_runs").c.run_id.type, Text)


def test_foreign_keys() -> None:
    assert fks("evaluation_runs") == {
        (("config_sha256",), "agent_versions", ("config_sha256",), "RESTRICT")
    }
    assert fks("run_cases") == {(("run_id",), "evaluation_runs", ("run_id",), "CASCADE")}
    assert fks("trials") == {
        (
            ("run_id", "case_id", "case_position"),
            "run_cases",
            ("run_id", "case_id", "position"),
            "CASCADE",
        )
    }
    assert fks("traces") == {(("trial_id",), "trials", ("id",), "CASCADE")}
    assert fks("spans") == {
        (("trace_id",), "traces", ("trace_id",), "CASCADE"),
        (("trace_id", "parent_span_id"), "spans", ("trace_id", "span_id"), "CASCADE"),
    }
    assert fks("assertion_results") == {(("trial_id",), "trials", ("id",), "CASCADE")}
    assert fks("judge_results") == {
        (("trial_id",), "trials", ("id",), "CASCADE"),
        (
            ("trial_id", "trace_id", "trace_role"),
            "traces",
            ("trial_id", "trace_id", "role"),
            "CASCADE",
        ),
    }


def test_span_parent_key_is_same_trace_and_deferred() -> None:
    (parent_fk,) = [
        c
        for c in table("spans").constraints
        if isinstance(c, ForeignKeyConstraint) and c.referred_table.name == "spans"
    ]
    assert parent_fk.deferrable is True and parent_fk.initially == "DEFERRED"
    assert "parent_span_id <> span_id" in check_sql("spans", "not_own_parent")


def test_judge_trace_key_is_same_trial_and_deferred() -> None:
    (trace_fk,) = [
        c
        for c in table("judge_results").constraints
        if isinstance(c, ForeignKeyConstraint) and c.referred_table.name == "traces"
    ]
    assert trace_fk.deferrable is True and trace_fk.initially == "DEFERRED"


def test_unique_constraints() -> None:
    assert ("run_id", "case_id", "trial_index") in uniques("trials")
    assert ("run_id", "position") in uniques("run_cases")
    assert ("trial_id", "role") in uniques("traces")
    assert ("trace_id", "seq") in uniques("spans")
    assert ("trace_id", "span_id") in uniques("spans")
    assert ("trial_id", "position") in uniques("assertion_results")


@pytest.mark.parametrize(
    ("name", "required", "optional"),
    [
        ("agent_versions", {"version", "model", "settings"}, {"effort"}),
        (
            "evaluation_runs",
            {"suite_id", "source", "status", "verdict", "config_sha256", "started_at",
             "finished_at", "manifest", "cost_summaries", "critical_violations"},
            {"git_sha", "agent_cost_known_usd", "agent_cost_upper_usd", "judge_cost_known_usd",
             "embedding_cost_upper_usd", "agent_cost_complete"},
        ),
        (
            "trials",
            {"outcome", "critical_violation", "proven_failure", "errors", "trial_index"},
            {"finding", "execution_complete", "infrastructure_failure", "agent_status",
             "agent_cost_usd", "evidence", "evidence_truncated"},
        ),
        ("traces", {"role", "name", "status", "start_time", "attributes"},
         {"end_time", "duration_ms", "error"}),
        (
            "spans",
            {"trace_id", "kind", "name", "status", "start_time", "attributes", "seq"},
            {"parent_span_id", "end_time", "duration_ms", "input", "output", "error"},
        ),
        ("assertion_results", {"kind", "critical", "outcome", "explanation", "evidence"},
         {"expected", "actual"}),
        (
            "judge_results",
            {"template_version", "template_sha256", "status", "problems", "passages", "claims"},
            {"verdict", "reason", "trace_id", "requested_model", "input_tokens",
             "output_tokens", "cost_usd", "call", "answer_sha256"},
        ),
    ],
)  # fmt: skip
def test_nullability(name: str, required: set[str], optional: set[str]) -> None:
    columns = table(name).c
    assert {c for c in required if columns[c].nullable} == set()
    assert {c for c in optional if not columns[c].nullable} == set()


def test_postgres_specific_types() -> None:
    for tbl in m.Base.metadata.tables.values():
        for column in tbl.c:
            if column.name.endswith("_usd"):  # money: exact NUMERIC, never float, never rounded
                assert isinstance(column.type, Numeric) and not isinstance(column.type, Double)
                assert column.type.precision is None and column.type.scale is None, column
            if column.name.endswith(("_time", "_at")):
                assert isinstance(column.type, DateTime) and column.type.timezone, column
    for name, col in [
        ("spans", "input"), ("spans", "attributes"), ("traces", "attributes"),
        ("assertion_results", "actual"), ("judge_results", "claims"), ("trials", "evidence"),
        ("evaluation_runs", "manifest"), ("agent_versions", "settings"),
    ]:  # fmt: skip
        column_type = table(name).c[col].type
        assert isinstance(column_type, JSONB)
        assert column_type.none_as_null is True  # Python None -> SQL NULL, not JSON null
    assert isinstance(table("spans").c.duration_ms.type, Double)
    assert isinstance(table("judge_results").c.input_tokens.type, Integer)
    assert isinstance(table("trials").c.critical_violation.type, Boolean)


@pytest.mark.parametrize(
    ("name", "constraint", "values"),
    [
        ("evaluation_runs", "status_valid", RunStatus),
        ("evaluation_runs", "verdict_valid", Verdict),
        ("trials", "outcome_valid", TrialOutcome),
        ("trials", "finding_valid", Finding),
        ("traces", "status_valid", ExecutionStatus),
        ("spans", "status_valid", ExecutionStatus),
        ("spans", "kind_valid", SpanKind),
        ("assertion_results", "outcome_valid", AssertionOutcome),
    ],
)
def test_status_checks_match_the_application_enums(name: str, constraint: str, values) -> None:
    assert allowed(check_sql(name, constraint)) == {v.value for v in values}


def test_judge_checks_match_the_judge_literals() -> None:
    from typing import get_args

    assert allowed(check_sql("judge_results", "status_valid")) == set(get_args(JudgeStatus))
    assert allowed(check_sql("judge_results", "verdict_valid")) == set(get_args(JudgeVerdict))


def test_only_provider_runs_may_be_persisted() -> None:
    assert allowed(check_sql("evaluation_runs", "source_persistable")) == {"provider_run"}


def test_constraint_names_are_explicit_and_fit_postgres_limits() -> None:
    names = [c.name for t in m.Base.metadata.tables.values() for c in t.constraints]
    names += [i.name for t in m.Base.metadata.tables.values() for i in t.indexes]
    assert all(isinstance(n, str) and n for n in names)
    assert max(len(str(n)) for n in names) <= 63  # PostgreSQL truncates longer identifiers
    assert len(names) == len(set(names))


def test_ddl_compiles_for_postgresql_without_a_connection() -> None:
    ddl = "\n".join(
        str(CreateTable(t).compile(dialect=postgresql.dialect()))
        for t in m.Base.metadata.sorted_tables
    )
    assert "JSONB" in ddl and "TIMESTAMP WITH TIME ZONE" in ddl and "NUMERIC" in ddl
    assert "DEFERRABLE INITIALLY DEFERRED" in ddl
    assert "FLOAT" not in ddl and "REAL" not in ddl


def test_relationships_link_both_ways_in_memory() -> None:
    import uuid
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    trial = m.Trial(case_id="c", trial_index=0)
    trace = m.Trace(trace_id=uuid.uuid4(), role="agent", start_time=now)
    trial.traces.append(trace)
    assert trace.trial is trial
    span = m.SpanRow(span_id=uuid.uuid4(), seq=0, start_time=now)
    trace.spans.append(span)
    assert span.trace is trace
    result = m.AssertionResultRow(assertion_id="a", position=0)
    trial.assertion_results.append(result)
    assert result.trial is trial
    run_case = m.RunCase(case_id="c", position=0)
    run_case.trials.append(trial)
    assert trial.case is run_case
    # Read-only navigation is declared view-only, so it can never write keys by accident.
    for rel in (m.SpanRow.parent, m.SpanRow.children, m.JudgeResultRow.trace,
                m.EvaluationRun.trials):  # fmt: skip
        assert rel.property.viewonly


def test_orm_models_are_separate_from_the_pydantic_models() -> None:
    from pydantic import BaseModel

    for mapper in m.Base.registry.mappers:
        assert not issubclass(mapper.class_, BaseModel)
