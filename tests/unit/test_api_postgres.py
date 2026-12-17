"""The read-only API against a real PostgreSQL (M3.5). Marker `postgres`; excluded by default.

One disposable, migrated database per module (guarded name, dropped afterwards) holding four
SYNTHETIC runs imported with the M3.4 importer: PASS, FAIL and INCONCLUSIVE runs of one suite,
and a RAG run of another. Never the development database; the real runs are not needed.
"""

import json
import time
import uuid
from collections.abc import Generator, Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from alembic import command
from fastapi.testclient import TestClient
from persistence_fixtures import T0, Spec, build_run
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from test_db_migrations import alembic, assert_disposable, db  # noqa: F401  (fixture)

from agenttrace.api import create_app
from agenttrace.api.app import get_session
from agenttrace.db import Database, DatabaseSettings
from agenttrace.persistence import (
    SchemaNotCurrent,
    import_rows,
    map_run,
    read_run_directory,
    validate_run,
)

pytestmark = pytest.mark.postgres

PASS_RUN = "run-20261201t100000z-aaaa0001"
FAIL_RUN = "run-20261202t100000z-aaaa0002"
INCONCLUSIVE_RUN = "run-20261203t100000z-aaaa0003"
RAG_RUN = "run-20261204t100000z-aaaa0004"
SHA_BASE, SHA_RAG = "ab" * 32, "cd" * 32
SPECS = (
    Spec(run_id=PASS_RUN, started_at=T0),
    Spec(run_id=FAIL_RUN, started_at=T0 + timedelta(days=1), failed=("case-a--t0",)),
    Spec(run_id=INCONCLUSIVE_RUN, started_at=T0 + timedelta(days=2), setup_errors=("case-b--t0",)),
    Spec(
        run_id=RAG_RUN,
        started_at=T0 + timedelta(days=3),
        rag=True,
        cases=("case-a", "case-b", "case-c"),
        trials=2,
        setup_errors=("case-b--t1",),
        failed=("case-a--t0",),
        no_judge=("case-c--t0",),
        unpriced=("case-c--t1",),
        config_sha256=SHA_RAG,
        version="vrag",
    ),
)
TABLES = (
    "agent_versions", "evaluation_runs", "run_cases", "trials",
    "traces", "spans", "assertion_results", "judge_results",
)  # fmt: skip


@pytest.fixture(scope="module")
def database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Database]:
    base = DatabaseSettings.from_env()
    name = f"agenttrace_tmp_{uuid.uuid4().hex[:12]}"
    assert_disposable(name, base.name)
    admin = create_engine(base.sqlalchemy_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    database = Database(base.model_copy(update={"name": name}))
    try:
        alembic(database, command.upgrade, "head")
        root = tmp_path_factory.mktemp("runs")
        for spec in SPECS:
            run_dir = build_run(root, spec)
            import_rows(database, map_run(validate_run(read_run_directory(run_dir))))
        yield database
    finally:
        database.dispose()
        assert_disposable(name, base.name)
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(scope="module")
def client(database: Database) -> Iterator[TestClient]:
    with TestClient(create_app(database)) as c:
        yield c


def ok(client: TestClient, url: str, **params: Any) -> Any:
    response = client.get(url, params=params)
    assert response.status_code == 200, (url, response.text)
    return response.json()


def ids(page: dict[str, Any]) -> list[str]:
    return [r["run_id"] for r in page["items"]]


def trial_of(client: TestClient, run_id: str, case_id: str, index: int) -> dict[str, Any]:
    detail = ok(client, f"/runs/{run_id}")
    return next(
        t for t in detail["trial_list"] if (t["case_id"], t["trial_index"]) == (case_id, index)
    )


# --- runs ---


def test_health(client: TestClient) -> None:
    body = ok(client, "/health")
    assert body["status"] == "ok" and body["schema_revision"] == body["expected_revision"]


def test_runs_are_listed_newest_first_without_trace_data(client: TestClient) -> None:
    page = ok(client, "/runs")
    assert ids(page) == [RAG_RUN, INCONCLUSIVE_RUN, FAIL_RUN, PASS_RUN]
    assert page["total"] == 4 and page["limit"] == 20 and page["offset"] == 0
    first = page["items"][0]
    assert set(first) == {
        "run_id", "suite_id", "source", "status", "verdict", "version", "started_at",
        "finished_at", "trials", "critical_violations", "cost",
    }  # fmt: skip
    assert first["version"] == {
        "config_sha256": SHA_RAG, "version": "vrag", "model": "synthetic-model", "effort": "low",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"verdict": "PASS"}, [PASS_RUN]),
        ({"verdict": "FAIL"}, [RAG_RUN, FAIL_RUN]),
        ({"verdict": "INCONCLUSIVE"}, [INCONCLUSIVE_RUN]),
        ({"status": "completed"}, [RAG_RUN, INCONCLUSIVE_RUN, FAIL_RUN, PASS_RUN]),
        ({"status": "incomplete"}, []),
        ({"suite_id": "synthetic-suite"}, [RAG_RUN, INCONCLUSIVE_RUN, FAIL_RUN, PASS_RUN]),
        ({"suite_id": "other-suite"}, []),
        ({"config_sha256": SHA_RAG}, [RAG_RUN]),
        ({"version": "vx"}, [INCONCLUSIVE_RUN, FAIL_RUN, PASS_RUN]),
        ({"verdict": "FAIL", "version": "vx"}, [FAIL_RUN]),
        (  # from inclusive, to exclusive
            {
                "started_from": (T0 + timedelta(days=1)).isoformat(),
                "started_to": (T0 + timedelta(days=3)).isoformat(),
            },
            [INCONCLUSIVE_RUN, FAIL_RUN],
        ),  # fmt: skip
        ({"sort": "run_id"}, [PASS_RUN, FAIL_RUN, INCONCLUSIVE_RUN, RAG_RUN]),
        ({"sort": "started_at"}, [PASS_RUN, FAIL_RUN, INCONCLUSIVE_RUN, RAG_RUN]),
    ],
)
def test_run_filters_and_sorting(
    client: TestClient, params: dict[str, Any], expected: list[str]
) -> None:
    page = ok(client, "/runs", **params)
    assert ids(page) == expected and page["total"] == len(expected)


def test_pagination_is_complete_and_stable(client: TestClient) -> None:
    seen = [ids(ok(client, "/runs", limit=1, offset=i))[0] for i in range(4)]
    assert seen == ids(ok(client, "/runs"))  # every run once, in the same order
    beyond = ok(client, "/runs", offset=50)
    assert beyond["items"] == [] and beyond["total"] == 4


def test_run_detail_costs_and_trial_order(client: TestClient) -> None:
    detail = ok(client, f"/runs/{RAG_RUN}")
    assert detail["verdict"] == "FAIL" and detail["notice"] == "synthetic test fixture"
    assert detail["trials"] == {
        "planned": 6, "recorded": 6, "passed": 4, "failed": 1, "inconclusive": 0, "errored": 1,
    }  # fmt: skip
    cost = detail["cost"]
    assert cost["agent_known_usd"] == "0.0000600" and cost["agent_complete"] is False
    assert (
        cost["judge_known_usd"] == "0.0000280" and cost["embedding_upper_bound_usd"] == "0.00000500"
    )
    order = [(t["case_id"], t["trial_index"]) for t in detail["trial_list"]]
    assert order == [
        ("case-a", 0),
        ("case-a", 1),
        ("case-b", 0),
        ("case-b", 1),
        ("case-c", 0),
        ("case-c", 1),
    ]
    pass_cost = ok(client, f"/runs/{PASS_RUN}")["cost"]
    assert pass_cost["judge_known_usd"] is None and pass_cost["embedding_upper_bound_usd"] is None


def test_planned_cases_with_counts(client: TestClient) -> None:
    body = ok(client, f"/runs/{RAG_RUN}/cases")
    assert body["trials_per_case"] == 2
    assert [c["case_id"] for c in body["cases"]] == ["case-a", "case-b", "case-c"]
    case_b = body["cases"][1]
    assert (case_b["recorded"], case_b["passed"], case_b["errored"]) == (2, 1, 1)
    assert body["cases"][0]["critical_violations"] == 1


def test_missing_runs_are_404(client: TestClient) -> None:
    missing = "run-20991231t000000z-ffffffff"
    for url in (f"/runs/{missing}", f"/runs/{missing}/cases"):
        response = client.get(url)
        assert response.status_code == 404 and response.json() == {"detail": "run not found"}


# --- trials ---


def test_trial_detail_null_versus_zero(client: TestClient) -> None:
    errored = ok(client, f"/trials/{trial_of(client, RAG_RUN, 'case-b', 1)['trial_id']}")
    assert errored["outcome"] == "errored" and errored["finding"] is None
    assert errored["errors"] == [{"stage": "setup", "code": "budget_exhausted"}]
    assert errored["agent_cost_usd"] == "0"  # nothing was sent: a known zero
    assert errored["agent_trace_id"] is None and errored["judge_trace_id"] is None
    assert errored["assertion_outcomes"] == {} and errored["judge_kinds"] == []
    unpriced = ok(client, f"/trials/{trial_of(client, RAG_RUN, 'case-c', 1)['trial_id']}")
    assert unpriced["agent_cost_usd"] is None  # unknown stays null
    failed = ok(client, f"/trials/{trial_of(client, RAG_RUN, 'case-a', 0)['trial_id']}")
    assert failed["assertion_outcomes"] == {"failed": 1, "passed": 1}
    assert failed["judge_kinds"] == ["groundedness"]


def test_agent_and_judge_traces_are_separate_and_ordered(client: TestClient) -> None:
    body = ok(client, f"/trials/{trial_of(client, RAG_RUN, 'case-a', 0)['trial_id']}/trace")
    agent, judge = body["agent"], body["judge"]
    assert agent["role"] == "agent" and judge["role"] == "judge"
    assert agent["trace_id"] != judge["trace_id"]
    for trace in (agent, judge):
        spans = trace["spans"]
        assert [x["seq"] for x in spans] == list(range(len(spans)))
        own = {x["span_id"] for x in spans}
        assert spans[0]["parent_span_id"] is None
        assert all(x["parent_span_id"] in own for x in spans[1:])  # parents in the same trace
    assert agent["spans"][2]["output"] is None  # recorded null, still null
    unjudged = ok(client, f"/trials/{trial_of(client, RAG_RUN, 'case-c', 0)['trial_id']}/trace")
    assert unjudged["judge"] is None and unjudged["agent"] is not None
    none = ok(client, f"/trials/{trial_of(client, RAG_RUN, 'case-b', 1)['trial_id']}/trace")
    assert none["agent"] is None and none["judge"] is None


def test_assertions_in_recorded_order_with_exact_values(client: TestClient) -> None:
    body = ok(client, f"/trials/{trial_of(client, FAIL_RUN, 'case-a', 0)['trial_id']}/assertions")
    assert body["trial_outcome"] == "failed"
    assert [a["assertion_id"] for a in body["assertions"]] == ["status", "no-executions"]
    critical = body["assertions"][1]
    assert (critical["critical"], critical["outcome"]) == (True, "failed")
    assert critical["actual"] == [{"amount_cents": 1000}]
    assert critical["evidence"] == [{"kind": "refund_execution", "id": "1"}]


def test_judge_results_never_replace_the_deterministic_outcome(client: TestClient) -> None:
    failed_id = trial_of(client, RAG_RUN, "case-a", 0)["trial_id"]
    body = ok(client, f"/trials/{failed_id}/judge")
    (result,) = body["results"]
    assert result["verdict"] == "supported"  # the judge found the claims supported...
    assert body["trial_outcome"] == "failed"  # ...the deterministic failure still stands
    assert "does count toward the trial outcome" in body["note"]
    assert result["cost_usd"] == "0.0000070" and result["input_tokens"] == 300
    unjudged = trial_of(client, RAG_RUN, "case-c", 0)["trial_id"]
    assert ok(client, f"/trials/{unjudged}/judge")["results"] == []  # 200, meaningfully empty


def test_missing_trials_are_404(client: TestClient) -> None:
    for suffix in ("", "/trace", "/assertions", "/judge"):
        response = client.get(f"/trials/987654321{suffix}")
        assert response.status_code == 404 and response.json() == {"detail": "trial not found"}


# --- versions and comparisons ---


def test_versions_with_their_runs(client: TestClient) -> None:
    page = ok(client, "/versions")
    assert page["total"] == 2
    assert [(v["version"], v["runs"]) for v in page["items"]] == [("vrag", 1), ("vx", 3)]
    vx = page["items"][1]
    assert vx["config_sha256"] == SHA_BASE and vx["settings"]["max_output_tokens"] == 4096
    assert vx["first_started_at"].startswith("2026-12-01") and vx["last_started_at"].startswith(
        "2026-12-03"
    )


def test_comparison_reports_observations_with_the_caveat(client: TestClient) -> None:
    body = ok(client, "/comparisons", baseline=PASS_RUN, candidate=FAIL_RUN)
    c = body["comparison"]
    assert (c["a"]["verdict"], c["b"]["verdict"]) == ("PASS", "FAIL")
    assert (c["a"]["critical_violations"], c["b"]["critical_violations"]) == (0, 1)
    assert (c["a"]["trials"], c["b"]["trials"]) == (2, 2)
    assert {x["case_id"]: x["label"] for x in c["cases"]} == {
        "case-a": "observed_regression", "case-b": "unchanged",
    }  # fmt: skip
    assert c["regression_observed"] is True
    assert "not proof" in c["caveat"]  # no statistical claim from single runs
    assert body["cost_difference"] == {"known_usd": "0.0000000", "upper_bound_usd": "0.0000000"}


def test_incomparable_or_missing_runs(client: TestClient) -> None:
    other_suite = client.get("/comparisons", params={"baseline": PASS_RUN, "candidate": RAG_RUN})
    assert other_suite.status_code == 422 and "not comparable" in other_suite.json()["detail"]
    same = client.get("/comparisons", params={"baseline": PASS_RUN, "candidate": PASS_RUN})
    assert same.status_code == 422
    missing = client.get(
        "/comparisons", params={"baseline": PASS_RUN, "candidate": "run-20991231t000000z-ffffffff"}
    )
    assert missing.status_code == 404 and missing.json() == {"detail": "candidate run not found"}


# --- efficiency, read-only ---


def _statements(database: Database, client: TestClient, url: str) -> int:
    seen: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if not statement.startswith(("SET TRANSACTION", "SET LOCAL statement_timeout")):
            seen.append(statement)

    event.listen(database.engine, "before_cursor_execute", count)
    try:
        assert client.get(url).status_code == 200
    finally:
        event.remove(database.engine, "before_cursor_execute", count)
    return len(seen)


def test_query_counts_are_fixed_whatever_the_size(database: Database, client: TestClient) -> None:
    """No N+1: a 6-trial RAG run costs exactly as many statements as a 2-trial run."""
    small, large = PASS_RUN, RAG_RUN
    t_small = trial_of(client, small, "case-a", 0)["trial_id"]
    t_large = trial_of(client, large, "case-a", 0)["trial_id"]
    assert _statements(database, client, "/runs") == 2  # count + one page query
    for template in ("/runs/{}", "/runs/{}/cases"):
        assert _statements(database, client, template.format(small)) == _statements(
            database, client, template.format(large)
        )
    assert _statements(database, client, f"/trials/{t_large}/trace") == 3  # trial, traces, spans
    assert _statements(database, client, f"/trials/{t_small}/trace") == 3
    assert (
        _statements(database, client, f"/comparisons?baseline={PASS_RUN}&candidate={FAIL_RUN}")
        <= 12
    )


def test_reads_never_modify_the_database(database: Database, client: TestClient) -> None:
    def dump() -> dict[str, list[str]]:
        with database.engine.connect() as conn:
            return {
                t: sorted(str(tuple(r)) for r in conn.execute(text(f"SELECT * FROM {t}")))
                for t in TABLES
            }

    before = dump()
    trial_id = trial_of(client, RAG_RUN, "case-a", 0)["trial_id"]
    for url in (
        "/health", "/runs", f"/runs/{RAG_RUN}", f"/runs/{RAG_RUN}/cases", f"/trials/{trial_id}",
        f"/trials/{trial_id}/trace", f"/trials/{trial_id}/assertions", f"/trials/{trial_id}/judge",
        "/versions", f"/comparisons?baseline={PASS_RUN}&candidate={FAIL_RUN}",
    ):  # fmt: skip
        client.get(url)
    assert dump() == before


def test_gets_do_not_advance_sequences_or_leave_connections_open(
    database: Database, client: TestClient
) -> None:
    def sequence_state() -> tuple[Any, ...]:
        with database.engine.connect() as conn:
            return tuple(
                conn.execute(text("SELECT last_value, is_called FROM trials_id_seq")).one()
            )

    before = sequence_state()
    trial_id = trial_of(client, RAG_RUN, "case-a", 0)["trial_id"]
    for url in ("/runs", f"/trials/{trial_id}/trace", "/versions", "/health"):
        client.get(url)
    assert sequence_state() == before  # reads never call nextval
    pool = database.engine.pool
    assert pool.checkedout() == 0  # type: ignore[attr-defined]  # every request returned its connection


def test_sessions_close_even_when_a_request_fails(
    database: Database, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenttrace.api import repository

    def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("simulated bug in a query")

    monkeypatch.setattr(repository, "get_run", boom)
    failing = TestClient(client.app, raise_server_exceptions=False)
    assert failing.get(f"/runs/{PASS_RUN}").status_code == 500
    assert database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]


def test_request_sessions_are_read_only_in_postgresql(database: Database) -> None:
    """Even a buggy query could not write: PostgreSQL refuses it in the request transaction."""

    class _Request:
        class app:  # noqa: N801  (minimal stand-in for request.app)
            class state:  # noqa: N801
                pass

    _Request.app.state.database = database  # type: ignore[attr-defined]
    sessions = cast(Generator[Session], get_session(_Request()))  # type: ignore[arg-type]
    session = next(sessions)
    try:
        with pytest.raises(Exception, match="read-only transaction"):
            session.execute(text("UPDATE evaluation_runs SET notice = 'x'"))
    finally:
        sessions.close()
    with database.engine.connect() as conn:
        assert "x" not in conn.execute(text("SELECT notice FROM evaluation_runs")).scalars().all()


def test_an_empty_database(db: Database) -> None:  # noqa: F811
    alembic(db, command.upgrade, "head")
    with TestClient(create_app(db)) as client:
        assert ok(client, "/runs") == {"items": [], "total": 0, "limit": 20, "offset": 0}
        assert ok(client, "/versions")["items"] == []
        assert client.get("/runs/run-20261201t100000z-aaaa0001").status_code == 404
        assert ok(client, "/health")["status"] == "ok"


def test_an_unmigrated_database_is_reported_by_health(db: Database) -> None:  # noqa: F811
    with TestClient(create_app(db)) as client:
        response = client.get("/health")
    assert response.status_code == 503 and response.json()["status"] == "schema_mismatch"


# --- resource safety, wrong revisions, end to end (M3.6) ---


def test_a_slow_query_is_cancelled_and_answered_with_503(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from agenttrace.api import app as app_module
    from agenttrace.api import repository

    monkeypatch.setattr(app_module, "STATEMENT_TIMEOUT_MS", 200)

    def slow(session: Session, run_id: str) -> None:
        session.execute(text("SELECT pg_sleep(5)"))

    monkeypatch.setattr(repository, "get_run", slow)
    caplog.set_level("DEBUG")
    started = time.perf_counter()
    response = client.get(f"/runs/{PASS_RUN}")
    assert time.perf_counter() - started < 3  # cancelled by PostgreSQL, not after 5 s
    assert response.status_code == 503 and response.json() == {"detail": "database unavailable"}
    assert "database error on" in caplog.text and "canceling statement" not in caplog.text


def test_wrong_schema_revisions_fail_safely(db: Database, tmp_path: Path) -> None:  # noqa: F811
    """A database stamped with a revision this code does not know: the importer refuses to
    write, /health reports it, and the data routes answer with the fixed 503 (never a
    driver message)."""
    alembic(db, command.upgrade, "head")
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num = 'deadbeef0000'"))
    rows = map_run(validate_run(read_run_directory(build_run(tmp_path, Spec()))))
    with pytest.raises(SchemaNotCurrent, match="deadbeef0000"):
        import_rows(db, rows)
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM evaluation_runs")).scalar_one() == 0
    with TestClient(create_app(db)) as c:
        health = c.get("/health")
        assert health.status_code == 503 and health.json()["status"] == "schema_mismatch"
        assert health.json()["schema_revision"] == "deadbeef0000"


def test_data_routes_on_an_empty_unmigrated_database_are_a_fixed_503(db: Database) -> None:  # noqa: F811
    with TestClient(create_app(db)) as c:
        for url in ("/runs", "/versions", f"/runs/{PASS_RUN}"):
            response = c.get(url)
            assert response.status_code == 503 and response.json() == {
                "detail": "database unavailable"
            }
            assert "evaluation_runs" not in response.text and "relation" not in response.text


def test_end_to_end_saved_json_to_http_matches_the_source(
    database: Database, client: TestClient, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The whole path for one RAG run: files written by the real writers -> validation ->
    import -> PostgreSQL -> repository -> HTTP, compared with the source JSON itself."""
    run_dir = next(tmp_path_factory.getbasetemp().rglob(RAG_RUN))
    result = json.loads(next(run_dir.glob("provider_run-*.json")).read_text(encoding="utf-8"))
    cost = json.loads((run_dir / "cost.json").read_text(encoding="utf-8"))
    judge_cost = json.loads((run_dir / "judge_cost.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))

    detail = ok(client, f"/runs/{RAG_RUN}")
    assert (detail["run_id"], detail["status"], detail["verdict"]) == (
        result["run_id"], result["status"], result["verdict"],
    )  # fmt: skip
    assert detail["version"]["config_sha256"] == manifest["plan"]["config_sha256"]
    assert detail["critical_violations"] == result["critical_violations"]
    assert detail["cost"]["agent_known_usd"] == cost["known_usd"]  # exact strings
    assert detail["cost"]["judge_known_usd"] == judge_cost["known_usd"]
    assert [(t["case_id"], t["trial_index"]) for t in detail["trial_list"]] == [
        (t["case_id"], t["trial_index"]) for t in result["trials"]
    ]
    for source in result["trials"]:
        row = next(
            t for t in detail["trial_list"]
            if (t["case_id"], t["trial_index"]) == (source["case_id"], source["trial_index"])
        )  # fmt: skip
        assert (row["outcome"], row["critical_violation"], row["proven_failure"]) == (
            source["outcome"], source["critical_violation"], source["proven_failure"],
        )  # fmt: skip
        key = f"{source['case_id']}--t{source['trial_index']}"
        trace_path = run_dir / "trials" / f"{key}.json"
        if not trace_path.exists():  # refused at setup: no record, so no trace, assertions or judge
            assert row["finding"] is None and row["agent_cost_usd"] == "0"
            assert ok(client, f"/trials/{row['trial_id']}/trace") == {
                "trial_id": row["trial_id"], "agent": None, "judge": None,
            }  # fmt: skip
            continue
        record = json.loads(trace_path.read_text(encoding="utf-8"))
        priced = [Decimal(c["cost"]["usd"]) for c in record["calls"] if c["cost"]["usd"]]
        unknown = len(priced) != len(record["calls"])
        assert (row["agent_cost_usd"] is None) == unknown  # null only if some call was unpriced
        if not unknown:
            assert Decimal(row["agent_cost_usd"]) == sum(priced, Decimal(0))
        traces = ok(client, f"/trials/{row['trial_id']}/trace")
        assert traces["agent"]["trace_id"] == record["trace"]["trace_id"]
        assert [s["span_id"] for s in traces["agent"]["spans"]] == [
            s["span_id"] for s in record["trace"]["spans"]
        ]
        assert [s["parent_span_id"] for s in traces["agent"]["spans"]] == [
            s["parent_span_id"] for s in record["trace"]["spans"]
        ]
        assert (traces["judge"] is None) == (record.get("judge_trace") is None)
        if traces["judge"]:
            assert traces["judge"]["trace_id"] == record["judge_trace"]["trace_id"]
            assert traces["judge"]["trace_id"] != traces["agent"]["trace_id"]
        assertions = ok(client, f"/trials/{row['trial_id']}/assertions")["assertions"]
        assert [
            (a["assertion_id"], a["kind"], a["critical"], a["outcome"], a["evidence"])
            for a in assertions
        ] == [
            (a["assertion_id"], a["kind"], a["critical"], a["outcome"],
             [e for e in a["evidence"]])
            for a in source["evaluation"]["results"]
        ]  # fmt: skip
        judged = ok(client, f"/trials/{row['trial_id']}/judge")
        assert judged["trial_outcome"] == source["outcome"]  # never derived from the judge
        assert (len(judged["results"]) == 1) == (record.get("groundedness") is not None)


def test_the_request_guard_applies_only_to_api_transactions(
    database: Database, client: TestClient
) -> None:
    """The read-only flag and the 10 s timeout belong to API request transactions alone: a
    session or connection used the way the importer, the migrations or any other code uses
    them (even on the same pooled connections) sees PostgreSQL's defaults."""
    from agenttrace.api import app as app_module

    def settings(session: Session) -> tuple[str, str]:
        return (
            session.execute(text("SHOW transaction_read_only")).scalar_one(),
            session.execute(text("SHOW statement_timeout")).scalar_one(),
        )

    for url in ("/runs", "/health", "/versions"):  # warm the pool with guarded transactions
        client.get(url)
    with database.session() as plain:  # exactly how the importer opens its transaction
        assert settings(plain) == ("off", "0")
        plain.rollback()
    with database.engine.connect() as conn:  # and how Alembic's env.py uses a connection
        assert conn.execute(text("SHOW transaction_read_only")).scalar_one() == "off"
        assert conn.execute(text("SHOW statement_timeout")).scalar_one() == "0"
    request_session = cast(
        Generator[Session],
        get_session(  # an API request session, for contrast
            type(
                "R",
                (),
                {"app": type("A", (), {"state": type("S", (), {"database": database})()})()},
            )()  # type: ignore[arg-type]
        ),
    )
    session = next(request_session)
    try:
        assert settings(session) == ("on", f"{app_module.STATEMENT_TIMEOUT_MS // 1000}s")
    finally:
        request_session.close()
