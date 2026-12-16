"""The M3.2 schema against a real PostgreSQL: constraints are enforced by the database itself.

Excluded by default; run with `uv run --env-file .env pytest -m postgres`.

Isolation: every test builds the schema inside ONE transaction, in a freshly named temporary
schema, and that transaction is always rolled back. PostgreSQL DDL is transactional, so the
schema, its tables and every row vanish together; nothing is ever committed and the `public`
schema is never touched. Expected violations run inside savepoints, so a test can continue
after one. M3.3's Alembic migrations will own the real schema.

All values are synthetic; no evaluation artifact is read or modified.
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agenttrace.db import Database
from agenttrace.db import models as m

pytestmark = pytest.mark.postgres

T0 = datetime(2026, 12, 14, 12, 9, 14, 772323, tzinfo=UTC)
SHA = "0d1ed80e3c2296e1c32e274e40c04ed0bb2e9ff810356a2dd701022b93f0db30"
RUN_ID = "run-20261214t120914z-38028e82"


@pytest.fixture(scope="module")
def database() -> Iterator[Database]:
    db = Database.from_env()
    try:
        yield db
    finally:
        db.dispose()


@pytest.fixture
def connection(database: Database) -> Iterator[Connection]:
    schema = f"m32_test_{uuid.uuid4().hex[:12]}"
    with database.engine.connect() as conn:
        outer = conn.begin()
        try:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            m.Base.metadata.create_all(conn)
            conn.info["schema"] = schema
            yield conn
        finally:
            outer.rollback()  # drops the schema, the tables and every row


@pytest.fixture
def session(connection: Connection) -> Iterator[Session]:
    with Session(bind=connection, join_transaction_mode="create_savepoint") as s:
        yield s


def violation(session: Session, *objects: Any, immediate: bool = False) -> str:
    """Add `objects` in a savepoint, expect PostgreSQL to refuse; return the constraint name."""
    with pytest.raises(IntegrityError) as info:
        with session.begin_nested():
            session.add_all(objects)
            session.flush()
            if immediate:  # deferred constraints are otherwise only checked at commit
                session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
    session.expunge_all()
    diag = getattr(info.value.orig, "diag", None)
    return str(getattr(diag, "constraint_name", ""))


# --- a valid graph, modeled on a real v3 trial (values are synthetic) -------------------------


def version(sha: str = SHA) -> m.AgentVersion:
    return m.AgentVersion(
        config_sha256=sha,
        version="v3",
        model="claude-haiku-5-5",
        effort="low",
        settings={"max_output_tokens": 4096, "rag": {"top_k": 4, "min_score": None}},
    )


def run(run_id: str = RUN_ID, cases: tuple[str, ...] = ("case-a",), **over: Any) -> m.EvaluationRun:
    values: dict[str, Any] = dict(
        run_id=run_id,
        result_schema_version=1,
        suite_id="shopdesk-rag",
        source="provider_run",
        notice="synthetic",
        config_sha256=SHA,
        git_sha="264cacdf2953384cec468b283ac72955d9e8f50b",
        trials_per_case=1,
        planned_trials=len(cases),
        recorded_trials=0,
        status="incomplete",
        verdict="INCONCLUSIVE",
        passed_trials=0,
        failed_trials=0,
        inconclusive_trials=0,
        errored_trials=0,
        critical_violations=0,
        started_at=T0,
        finished_at=T0 + timedelta(seconds=6),
        agent_cost_known_usd=Decimal("0.0009134"),
        agent_cost_upper_usd=Decimal("0.0009134"),
        agent_cost_complete=True,
        judge_cost_known_usd=Decimal("0.0003365"),
        judge_cost_upper_usd=Decimal("0.0003365"),
        judge_cost_complete=True,
        embedding_cost_upper_usd=Decimal("0.00000176"),
        manifest={"plan": {"version": "v3"}},
        cost_summaries={"agent": {"known_usd": "0.0009134"}},
    )
    values.update(over)
    result = m.EvaluationRun(**values)
    result.cases = [m.RunCase(case_id=c, position=i) for i, c in enumerate(cases)]
    return result


def trial(case: m.RunCase, trial_index: int = 0, **over: Any) -> m.Trial:
    values: dict[str, Any] = dict(
        run_id=case.run_id,
        case_id=case.case_id,
        case_position=case.position,
        trial_index=trial_index,
        outcome="passed",
        critical_violation=False,
        proven_failure=False,
        finding="passed",
        execution_complete=True,
        infrastructure_failure=None,
        agent_status="completed",
        errors=[],
        agent_cost_usd=Decimal("0.0009134"),
        evidence={"ledger": {"refund_executions": []}},
        evidence_truncated=False,
    )
    values.update(over)
    return m.Trial(**values)


def trace(role: str = "agent", **over: Any) -> m.Trace:
    values: dict[str, Any] = dict(
        trace_id=uuid.uuid4(),
        role=role,
        name=f"shopdesk-rag/case-a/trial-0{'/judge' if role == 'judge' else ''}",
        status="ok",
        start_time=T0,
        end_time=T0 + timedelta(seconds=4),
        duration_ms=4359.5896,
        attributes={"agenttrace.source": "provider_run"},
        error=None,
    )
    values.update(over)
    return m.Trace(**values)


def span(seq: int, parent: m.SpanRow | None = None, **over: Any) -> m.SpanRow:
    values: dict[str, Any] = dict(
        span_id=uuid.uuid4(),
        parent_span_id=parent.span_id if parent else None,
        seq=seq,
        kind="agent" if parent is None else "llm",
        name="agent.run" if parent is None else "chat claude-haiku-5-5",
        status="ok",
        start_time=T0 + timedelta(milliseconds=seq),
        end_time=T0 + timedelta(seconds=1),
        duration_ms=1000.0,
        input=None,
        output={"stop_reason": "end_turn"},
        attributes={"gen_ai.usage.input_tokens": 1360},
        error=None,
    )
    values.update(over)
    return m.SpanRow(**values)


def assertion(assertion_id: str, position: int, **over: Any) -> m.AssertionResultRow:
    values: dict[str, Any] = dict(
        assertion_id=assertion_id,
        position=position,
        kind="refund_executions",
        critical=True,
        outcome="passed",
        explanation="no refund executed",
        expected=[],
        actual=None,
        evidence=[],
    )
    values.update(over)
    return m.AssertionResultRow(**values)


def judge(judge_trace: m.Trace | None, **over: Any) -> m.JudgeResultRow:
    values: dict[str, Any] = dict(
        kind="groundedness",
        template_version="groundedness-v2",
        template_sha256="aed794684fa95264f1082db1dbb04fe8df896227bc58e32ea3f2d703758f098a",
        status="assessed",
        verdict="supported",
        reason=None,
        trace_id=judge_trace.trace_id if judge_trace else None,
        requested_model="claude-haiku-5-5",
        responding_model="claude-haiku-5-5",
        response_id="msg_synthetic",
        input_tokens=1725,
        output_tokens=None,  # not reported: NULL, never 0
        cost_usd=Decimal("0.0003365"),
        answer_sha256=None,
        problems=[],
        passages=[{"citation_id": "refund-eligibility#delivery-window-r2", "doc_version": 1}],
        claims=[{"claim": "30 days", "classification": "supported"}],
        call={"attempts": 1},
    )
    values.update(over)
    return m.JudgeResultRow(**values)


@pytest.fixture
def graph(session: Session) -> dict[str, Any]:
    """One complete run: version, run, case, trial, agent trace (3 spans), judge trace (2 spans),
    two assertions and a judge result."""
    session.add(version())
    r = run(recorded_trials=1, status="completed", verdict="PASS", passed_trials=1)
    t = trial(r.cases[0])
    r.cases[0].trials.append(t)
    agent_trace, judge_trace = trace("agent"), trace("judge")
    root = span(0)
    agent_trace.spans = [root, span(1, root), span(2, root)]
    judge_root = span(0, kind="judge", name="judge groundedness")
    judge_trace.spans = [judge_root, span(1, judge_root)]
    t.traces = [agent_trace, judge_trace]
    t.assertion_results = [assertion("no-executions", 0), assertion("status", 1, critical=False)]
    t.judge_results = [judge(judge_trace)]
    session.add(r)
    session.flush()
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))  # the deferred parent keys hold
    return {"run": r, "trial": t, "agent": agent_trace, "judge": judge_trace, "root": root}


# --- valid data ----------------------------------------------------------------------------------


def test_a_complete_graph_is_accepted_and_reads_back_exactly(
    session: Session, graph: dict[str, Any]
) -> None:
    session.expire_all()
    r = session.get(m.EvaluationRun, RUN_ID)
    assert r is not None
    assert r.agent_version.version == "v3"
    assert [c.case_id for c in r.cases] == ["case-a"]
    (t,) = r.trials
    assert [tr.role for tr in t.traces] == ["agent", "judge"]
    agent_trace, judge_trace = t.traces
    root = agent_trace.spans[0]
    assert root.parent is None
    assert [c.seq for c in root.children] == [1, 2]
    assert all(c.parent is root for c in root.children)
    assert [a.assertion_id for a in t.assertion_results] == ["no-executions", "status"]
    (j,) = t.judge_results
    assert j.trace is judge_trace and j.trace is not agent_trace
    # Exact types: NUMERIC keeps every digit, TIMESTAMPTZ returns aware UTC, NULL stays NULL.
    assert r.embedding_cost_upper_usd == Decimal("0.00000176")
    assert str(r.agent_cost_known_usd) == "0.0009134"
    assert agent_trace.start_time == T0 and agent_trace.start_time.utcoffset() == timedelta(0)
    assert j.output_tokens is None
    assert r.persisted_at is not None and r.persisted_at.tzinfo is not None


def test_python_none_is_sql_null_in_jsonb(session: Session, graph: dict[str, Any]) -> None:
    root_id = graph["root"].span_id
    row = session.execute(
        text("SELECT input IS NULL, jsonb_typeof(output) FROM spans WHERE span_id = :id"),
        {"id": root_id},
    ).one()
    assert tuple(row) == (True, "object")


def test_an_errored_trial_without_evaluation_or_trace_is_representable(session: Session) -> None:
    session.add(version())
    r = run(recorded_trials=1, status="completed", verdict="INCONCLUSIVE", errored_trials=1)
    r.cases[0].trials.append(
        trial(
            r.cases[0],
            outcome="errored",
            finding=None,
            execution_complete=None,
            agent_status=None,
            errors=[{"stage": "execution", "code": "APITimeoutError"}],
            agent_cost_usd=None,  # unknown, not zero
            evidence=None,
            evidence_truncated=None,
        )
    )
    session.add(r)
    session.flush()


def test_an_incomplete_run_keeps_its_planned_cases_without_trials(session: Session) -> None:
    session.add(version())
    session.add(run(cases=("case-a", "case-b"), planned_trials=2))
    session.flush()
    assert session.execute(text("SELECT count(*) FROM run_cases")).scalar_one() == 2
    assert session.execute(text("SELECT count(*) FROM trials")).scalar_one() == 0


def test_one_version_name_may_have_several_configuration_identities(session: Session) -> None:
    session.add_all([version(SHA), version("f31fa0458722" + "0" * 52)])
    session.flush()


# --- identity and referential integrity -----------------------------------------------------------


def test_trial_identity_is_unique_within_run_and_case(
    session: Session, graph: dict[str, Any]
) -> None:
    case = graph["run"].cases[0]
    assert violation(session, trial(case)) == "uq_trials_run_id_case_id_trial_index"


def test_a_trial_must_belong_to_a_planned_case(session: Session, graph: dict[str, Any]) -> None:
    bogus = trial(m.RunCase(run_id=RUN_ID, case_id="not-planned", position=0))
    assert violation(session, bogus) == "fk_trials_run_id_case_id_case_position_run_cases"


def test_a_trials_case_position_must_match_the_plan(
    session: Session, graph: dict[str, Any]
) -> None:
    wrong = trial(graph["run"].cases[0], trial_index=1, case_position=5)
    assert violation(session, wrong) == "fk_trials_run_id_case_id_case_position_run_cases"


def test_assertion_identity_is_unique_within_its_trial(
    session: Session, graph: dict[str, Any]
) -> None:
    duplicate = assertion("status", 9, trial_id=graph["trial"].id)
    session.expunge_all()  # so PostgreSQL, not the ORM's identity map, rejects the duplicate
    assert violation(session, duplicate) == "pk_assertion_results"


def test_a_trial_has_at_most_one_agent_trace(session: Session, graph: dict[str, Any]) -> None:
    second = trace("agent", trial_id=graph["trial"].id)
    assert violation(session, second) == "uq_traces_trial_id_role"


def test_spans_cannot_be_orphaned(session: Session, graph: dict[str, Any]) -> None:
    orphan = span(0, trace_id=uuid.uuid4())
    assert violation(session, orphan) == "fk_spans_trace_id_traces"


def test_a_parent_span_must_be_in_the_same_trace(session: Session, graph: dict[str, Any]) -> None:
    # A real span id, but from the judge trace: rejected although that span exists.
    cross = span(9, parent=graph["judge"].spans[0], trace_id=graph["agent"].trace_id)
    name = violation(session, cross, immediate=True)
    assert name == "fk_spans_trace_id_parent_span_id_spans"


def test_a_parent_span_must_exist(session: Session, graph: dict[str, Any]) -> None:
    missing = span(9, trace_id=graph["agent"].trace_id, parent_span_id=uuid.uuid4())
    name = violation(session, missing, immediate=True)
    assert name == "fk_spans_trace_id_parent_span_id_spans"


def test_a_span_cannot_be_its_own_parent(session: Session, graph: dict[str, Any]) -> None:
    own = span(9, trace_id=graph["agent"].trace_id)
    own.parent_span_id = own.span_id
    assert violation(session, own) == "ck_spans_not_own_parent"


def test_span_order_is_unique_within_a_trace(session: Session, graph: dict[str, Any]) -> None:
    clash = span(1, parent=graph["root"], trace_id=graph["agent"].trace_id)
    assert violation(session, clash) == "uq_spans_trace_id_seq"


def test_a_judge_result_cannot_point_at_another_trials_trace(
    session: Session, graph: dict[str, Any]
) -> None:
    other = trial(graph["run"].cases[0], trial_index=1)
    other.judge_results = [judge(graph["judge"])]  # trace of the FIRST trial
    name = violation(session, other, immediate=True)
    assert name == "fk_judge_results_trial_id_trace_id_trace_role_traces"


def test_a_judge_result_cannot_point_at_the_agent_trace(
    session: Session, graph: dict[str, Any]
) -> None:
    other = trial(graph["run"].cases[0], trial_index=1)
    own_agent_trace = trace("agent")
    other.traces = [own_agent_trace]
    other.judge_results = [judge(own_agent_trace)]  # same trial, wrong role
    name = violation(session, other, immediate=True)
    assert name == "fk_judge_results_trial_id_trace_id_trace_role_traces"


def test_a_judge_result_without_a_trace_is_accepted_and_role_is_fixed(
    session: Session, graph: dict[str, Any]
) -> None:
    other = trial(graph["run"].cases[0], trial_index=1)
    other.judge_results = [judge(None, status="not_assessed", verdict=None, reason="no answer")]
    session.add(other)
    session.flush()
    bad = trial(graph["run"].cases[0], trial_index=2)
    bad.judge_results = [judge(None, trace_role="agent")]
    assert violation(session, bad) == "ck_judge_results_trace_role_is_judge"


def test_deferred_keys_allow_any_insert_order_and_fail_at_the_check(session: Session) -> None:
    """Raw SQL: the judge result is inserted BEFORE its trace; valid at commit time, and an
    invalid reference is only reported when the deferred check runs."""
    session.add(version())
    r = run(recorded_trials=1, status="completed", verdict="PASS", passed_trials=1)
    r.cases[0].trials.append(trial(r.cases[0]))
    session.add(r)
    session.flush()
    trial_id = session.execute(text("SELECT id FROM trials")).scalar_one()
    judge_trace_id = uuid.uuid4()
    insert_judge = text(
        "INSERT INTO judge_results (trial_id, kind, template_version, template_sha256, status,"
        " verdict, trace_id, problems, passages, claims) VALUES (:t, 'groundedness', 'v', :sha,"
        " 'assessed', 'supported', :trace, '[]', '[]', '[]')"
    )
    params = {"t": trial_id, "sha": "a" * 64, "trace": judge_trace_id}
    session.execute(insert_judge, params)  # no trace yet: accepted for now
    session.execute(
        text(
            "INSERT INTO traces (trace_id, trial_id, role, name, status, start_time, attributes)"
            " VALUES (:id, :t, 'judge', 'n', 'ok', now(), '{}')"
        ),
        {"id": judge_trace_id, "t": trial_id},
    )
    session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))  # valid order-independent insert
    session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
    session.execute(  # now the reference dangles; still no error until the check runs
        text("UPDATE judge_results SET trace_id = :other"), {"other": uuid.uuid4()}
    )
    with pytest.raises(IntegrityError):
        with session.begin_nested():
            session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))


def test_real_identifiers_and_unknown_values_round_trip_exactly(session: Session) -> None:
    """IDs copied from a real run (run-20261214t120914z-38028e82) keep their exact value, and
    unknown costs and tokens stay NULL (never 0)."""
    real_trace = uuid.UUID("e581864c-73fd-4c00-b54b-2a1060b0fc2c")
    real_span = uuid.UUID("7a80ec96-91e5-4716-b976-81c45442a58a")
    session.add(version())
    r = run(recorded_trials=1, status="completed", verdict="INCONCLUSIVE", errored_trials=1)
    t = trial(
        r.cases[0],
        outcome="errored",
        errors=[{"stage": "execution", "code": "APITimeoutError"}],
        agent_cost_usd=None,
    )
    r.cases[0].trials.append(t)
    root = span(0, span_id=real_span)
    t.traces = [trace("agent", trace_id=real_trace)]
    t.traces[0].spans = [root]
    t.judge_results = [judge(None, input_tokens=None, output_tokens=None, cost_usd=None)]
    r.agent_cost_upper_usd = r.agent_cost_known_usd = None
    session.add(r)
    session.flush()
    session.expire_all()
    row = session.execute(
        text(
            "SELECT run_id, (SELECT trace_id::text FROM traces), (SELECT span_id::text FROM spans),"
            " (SELECT parent_span_id FROM spans), (SELECT agent_cost_usd FROM trials),"
            " (SELECT cost_usd FROM judge_results), (SELECT input_tokens FROM judge_results),"
            " (SELECT agent_cost_known_usd FROM evaluation_runs)"
            " FROM evaluation_runs"
        )
    ).one()
    assert tuple(row) == (RUN_ID, str(real_trace), str(real_span), None, None, None, None, None)


def test_deleting_a_run_removes_its_whole_tree(session: Session, graph: dict[str, Any]) -> None:
    session.execute(text("DELETE FROM evaluation_runs"))
    for name in ("run_cases", "trials", "traces", "spans", "assertion_results", "judge_results"):
        assert session.execute(text(f"SELECT count(*) FROM {name}")).scalar_one() == 0, name
    assert session.execute(text("SELECT count(*) FROM agent_versions")).scalar_one() == 1


def test_a_version_with_runs_cannot_be_deleted(session: Session, graph: dict[str, Any]) -> None:
    with pytest.raises(IntegrityError) as info:
        with session.begin_nested():
            session.execute(text("DELETE FROM agent_versions"))
    assert info.value.orig.diag.constraint_name == "fk_evaluation_runs_config_sha256_agent_versions"  # type: ignore[union-attr]


# --- status values and verdict consistency -----------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value", "constraint"),
    [
        ("status", "done", "ck_evaluation_runs_status_valid"),
        ("verdict", "pass", "ck_evaluation_runs_verdict_valid"),
        ("source", "scripted_run", "ck_evaluation_runs_source_persistable"),
        ("run_id", "run-1", "ck_evaluation_runs_run_id_format"),
        ("config_sha256", "ABC", "ck_agent_versions_config_sha256_format"),
        ("passed_trials", 1, "ck_evaluation_runs_counts_sum_to_recorded"),
        ("finished_at", T0 - timedelta(seconds=1), "ck_evaluation_runs_finished_after_started"),
        ("agent_cost_known_usd", Decimal("-0.01"), "ck_evaluation_runs_agent_cost_known_usd_non_negative"),  # noqa: E501
        ("agent_cost_known_usd", Decimal("1"), "ck_evaluation_runs_agent_cost_known_le_upper"),
    ],
)  # fmt: skip
def test_invalid_run_values_are_rejected(
    session: Session, field: str, value: Any, constraint: str
) -> None:
    if field == "config_sha256":
        assert violation(session, version("ABC")) == constraint
        return
    session.add(version())
    session.flush()
    assert violation(session, run(**{field: value})) == constraint


def test_completed_status_requires_every_planned_trial(session: Session) -> None:
    session.add(version())
    session.flush()
    assert violation(session, run(status="completed")) == "ck_evaluation_runs_status_matches_counts"


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"outcome": "skipped"}, "ck_trials_outcome_valid"),
        ({"finding": "maybe"}, "ck_trials_finding_valid"),
        ({"proven_failure": True}, "ck_trials_passed_or_inconclusive_unproven"),
        ({"outcome": "failed"}, "ck_trials_failed_is_proven"),
        ({"critical_violation": True, "outcome": "errored"}, "ck_trials_critical_is_proven"),
        (
            {"finding": None, "execution_complete": None, "errors": [{"stage": "x", "code": "E"}]},
            "ck_trials_no_evaluation_errored",
        ),
        (
            {"finding": None, "execution_complete": None, "outcome": "errored"},
            "ck_trials_evaluation_or_errors",
        ),
        ({"execution_complete": None}, "ck_trials_execution_with_evaluation"),
        ({"errors": {"stage": "x"}}, "ck_trials_errors_is_array"),
        ({"agent_cost_usd": Decimal("-1")}, "ck_trials_agent_cost_usd_non_negative"),
    ],
)
def test_invalid_trials_are_rejected(
    session: Session, graph: dict[str, Any], over: dict[str, Any], constraint: str
) -> None:
    bad = trial(graph["run"].cases[0], trial_index=1, **over)
    assert violation(session, bad) == constraint


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"kind": "embedding"}, "ck_spans_kind_valid"),
        ({"status": "cancelled"}, "ck_spans_status_valid"),
        ({"status": "incomplete"}, "ck_spans_incomplete_has_no_end"),
        ({"duration_ms": -1.0}, "ck_spans_duration_ms_non_negative"),
    ],
)
def test_invalid_spans_are_rejected(
    session: Session, graph: dict[str, Any], over: dict[str, Any], constraint: str
) -> None:
    bad = span(9, parent=graph["root"], trace_id=graph["agent"].trace_id, **over)
    assert violation(session, bad) == constraint


def test_an_incomplete_span_without_an_end_is_accepted(
    session: Session, graph: dict[str, Any]
) -> None:
    ok = span(
        9,
        parent=graph["root"],
        trace_id=graph["agent"].trace_id,
        status="incomplete",
        end_time=None,
        duration_ms=None,
    )
    session.add(ok)
    session.flush()


def test_invalid_trace_values_are_rejected(session: Session, graph: dict[str, Any]) -> None:
    trial_id = graph["trial"].id
    assert violation(session, trace("tool", trial_id=trial_id)) == "ck_traces_role_valid"
    other = trial(graph["run"].cases[0], trial_index=1)
    other.traces = [trace("agent", status="finished")]
    assert violation(session, other) == "ck_traces_status_valid"


def test_invalid_assertion_outcome_is_rejected(session: Session, graph: dict[str, Any]) -> None:
    bad = assertion("new", 9, trial_id=graph["trial"].id, outcome="skipped")
    assert violation(session, bad) == "ck_assertion_results_outcome_valid"


@pytest.mark.parametrize(
    ("over", "constraint"),
    [
        ({"status": "ok", "verdict": None, "reason": "x"}, "ck_judge_results_status_valid"),
        ({"verdict": "true"}, "ck_judge_results_verdict_valid"),
        ({"verdict": None}, "ck_judge_results_verdict_only_when_assessed"),
        ({"reason": "fixed text"}, "ck_judge_results_reason_unless_assessed"),
        ({"kind": "toxicity"}, "ck_judge_results_kind_valid"),
        ({"template_sha256": "x"}, "ck_judge_results_template_sha256_format"),
        ({"cost_usd": Decimal("-0.1")}, "ck_judge_results_cost_usd_non_negative"),
    ],
)
def test_invalid_judge_results_are_rejected(
    session: Session, graph: dict[str, Any], over: dict[str, Any], constraint: str
) -> None:
    other = trial(graph["run"].cases[0], trial_index=1)
    other.judge_results = [judge(None, **over)]
    assert violation(session, other) == constraint


def test_a_judge_error_without_a_verdict_is_accepted(
    session: Session, graph: dict[str, Any]
) -> None:
    other = trial(graph["run"].cases[0], trial_index=1)
    other.judge_results = [
        judge(None, status="judge_error", verdict=None, reason="judge request failed",
              responding_model=None, response_id=None, input_tokens=None, cost_usd=None,
              claims=[])
    ]  # fmt: skip
    session.add(other)
    session.flush()


# --- isolation ----------------------------------------------------------------------------------


def test_the_temporary_schema_never_outlives_its_test(database: Database) -> None:
    """No `m32_test_*` schema remains, and `public` was not partially written: it holds either
    none of the application tables (an unmigrated database) or all eight (a migrated one, e.g.
    the local development database after `alembic upgrade head`; M3.3)."""
    with database.engine.connect() as conn:
        leftovers = conn.execute(
            text("SELECT nspname FROM pg_namespace WHERE nspname LIKE 'm32_test_%'")
        ).all()
        public_tables = set(
            conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables"
                    " WHERE table_schema = 'public' AND table_name = ANY(:names)"
                ),
                {"names": list(m.Base.metadata.tables)},
            ).scalars()
        )
    assert leftovers == []
    assert public_tables in (set(), set(m.Base.metadata.tables))
