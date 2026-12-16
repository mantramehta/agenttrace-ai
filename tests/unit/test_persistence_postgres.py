"""Importing runs into a real PostgreSQL (M3.4). Marker `postgres`; excluded by default.

Every test uses its own disposable database (`agenttrace_tmp_<random>`, created and dropped by
the guarded `db` fixture from test_db_migrations), migrated with Alembic. The configured
development database is never written. These tests COMMIT, because atomicity, idempotency and
deferred-key behavior only exist at COMMIT.
"""

import dataclasses
import io
import json
import threading
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from persistence_fixtures import Spec, build_run, fingerprint
from sqlalchemy import text
from test_db_migrations import alembic, db  # noqa: F401  (pytest fixture, guarded drop)

from agenttrace.db import Database
from agenttrace.persistence import (
    ImportConflict,
    ImportDatabaseError,
    ImportRejected,
    ImportStatus,
    SchemaNotCurrent,
    import_rows,
    map_run,
    read_run_directory,
    validate_run,
)
from agenttrace.persistence.cli import main
from agenttrace.persistence.mapping import RunRows
from agenttrace.persistence.store import LOCK_NAMESPACE

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[2]
TABLES = (
    "agent_versions", "evaluation_runs", "run_cases", "trials",
    "traces", "spans", "assertion_results", "judge_results",
)  # fmt: skip
RAG = Spec(
    rag=True,
    cases=("case-a", "case-b", "case-c"),
    trials=2,
    setup_errors=("case-b--t1",),
    failed=("case-a--t0",),
    no_judge=("case-c--t0",),
    unpriced=("case-c--t1",),
    unreported_tokens=("case-a--t1",),
)


@pytest.fixture
def migrated(db: Database) -> Database:  # noqa: F811
    alembic(db, command.upgrade, "head")
    return db


def rows_for(run_dir: Path) -> RunRows:
    return map_run(validate_run(read_run_directory(run_dir)))


def counts(database: Database) -> dict[str, int]:
    with database.engine.connect() as conn:
        return {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in TABLES}


def scalar(database: Database, sql: str, **params: Any) -> Any:
    with database.engine.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


# --- successful imports ---


def test_a_complete_run_is_imported_with_exact_values(migrated: Database, tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    before = fingerprint(run_dir)
    outcome = import_rows(migrated, rows_for(run_dir))
    assert outcome.status is ImportStatus.IMPORTED
    assert counts(migrated) == {
        "agent_versions": 1, "evaluation_runs": 1, "run_cases": 2, "trials": 2,
        "traces": 2, "spans": 6, "assertion_results": 4, "judge_results": 0,
    }  # fmt: skip
    record = json.loads((run_dir / "trials" / "case-a--t0.json").read_text(encoding="utf-8"))
    assert scalar(
        migrated, "SELECT trace_id::text FROM traces t JOIN trials r ON r.id = t.trial_id"
        " WHERE r.case_id = 'case-a'"
    ) == record["trace"]["trace_id"]  # fmt: skip
    assert scalar(migrated, "SELECT agent_cost_known_usd FROM evaluation_runs") == Decimal(
        "0.0000300"
    )
    assert scalar(migrated, "SELECT judge_cost_known_usd IS NULL FROM evaluation_runs") is True
    assert scalar(migrated, "SELECT count(*) FROM spans WHERE output IS NULL") == 2  # SQL NULL
    assert fingerprint(run_dir) == before  # the source evidence is untouched


def test_a_rag_run_with_errored_and_unjudged_trials(migrated: Database, tmp_path: Path) -> None:
    import_rows(migrated, rows_for(build_run(tmp_path, RAG)))
    got = counts(migrated)
    assert (got["trials"], got["traces"], got["judge_results"]) == (6, 9, 4)
    with migrated.engine.connect() as conn:
        errored = conn.execute(
            text(
                "SELECT outcome, finding, agent_cost_usd, evidence IS NULL,"
                " (SELECT count(*) FROM traces WHERE trial_id = trials.id)"
                " FROM trials WHERE case_id = 'case-b' AND trial_index = 1"
            )
        ).one()
        assert tuple(errored) == ("errored", None, Decimal(0), True, 0)  # known zero, no trace
        unknown = conn.execute(
            text("SELECT agent_cost_usd FROM trials WHERE case_id = 'case-c' AND trial_index = 1")
        ).scalar_one()
        assert unknown is None  # an unpriced call: unknown, not zero
        judge = conn.execute(
            text(
                "SELECT j.output_tokens, t.role FROM judge_results j"
                " JOIN trials r ON r.id = j.trial_id JOIN traces t ON t.trace_id = j.trace_id"
                " WHERE r.case_id = 'case-a' AND r.trial_index = 1"
            )
        ).one()
        assert tuple(judge) == (None, "judge")
        failed = conn.execute(
            text("SELECT outcome, critical_violation FROM trials WHERE case_id = 'case-a'"
                 " AND trial_index = 0")
        ).one()  # fmt: skip
        assert tuple(failed) == ("failed", True)  # deterministic outcome kept as recorded


# --- idempotency and conflicts ---


def test_reimporting_identical_evidence_is_a_no_op(migrated: Database, tmp_path: Path) -> None:
    run_dir = build_run(tmp_path, RAG)
    import_rows(migrated, rows_for(run_dir))
    first = counts(migrated)
    persisted = scalar(migrated, "SELECT persisted_at FROM evaluation_runs")
    outcome = import_rows(migrated, rows_for(run_dir))
    assert outcome.status is ImportStatus.ALREADY_PRESENT
    assert counts(migrated) == first
    assert scalar(migrated, "SELECT persisted_at FROM evaluation_runs") == persisted


def test_reordered_keys_and_reformatting_do_not_change_identity(
    migrated: Database, tmp_path: Path
) -> None:
    run_dir = build_run(tmp_path, RAG)
    import_rows(migrated, rows_for(run_dir))
    for path in run_dir.rglob("*.json"):  # a copy with every key sorted and no indentation
        if not path.name.startswith("provider_run-"):  # (the result file is kept byte-exact)
            data = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    assert import_rows(migrated, rows_for(run_dir)).status is ImportStatus.ALREADY_PRESENT


def test_different_content_under_an_existing_run_id_is_rejected(
    migrated: Database, tmp_path: Path
) -> None:
    import_rows(migrated, rows_for(build_run(tmp_path / "a")))
    before = counts(migrated)
    changed = build_run(tmp_path / "b", Spec(notice="synthetic test fixture, edited"))
    with pytest.raises(ImportConflict, match="evaluation_runs"):
        import_rows(migrated, rows_for(changed))
    assert counts(migrated) == before
    assert scalar(migrated, "SELECT notice FROM evaluation_runs") == "synthetic test fixture"


def test_an_optional_file_appearing_later_is_a_conflict(migrated: Database, tmp_path: Path) -> None:
    """Supporting files are part of the identity: the stored copy must equal the files."""
    run_dir = build_run(tmp_path, RAG)
    import_rows(migrated, rows_for(run_dir))
    rows = rows_for(run_dir)
    edited = dataclasses.replace(rows, run={**rows.run, "embedding_cost_upper_usd": Decimal("0.5")})
    with pytest.raises(ImportConflict, match="evaluation_runs"):
        import_rows(migrated, edited)


def test_a_version_hash_with_a_different_snapshot_is_rejected(
    migrated: Database, tmp_path: Path
) -> None:
    import_rows(migrated, rows_for(build_run(tmp_path / "a")))
    other = Spec(run_id="run-20261201t100000z-b1b2c3d4", extra_plan={"max_output_tokens": 1})
    with pytest.raises(ImportConflict, match="agent version"):
        import_rows(migrated, rows_for(build_run(tmp_path / "b", other)))
    assert counts(migrated)["evaluation_runs"] == 1


def test_two_runs_of_one_version_share_its_row(migrated: Database, tmp_path: Path) -> None:
    import_rows(migrated, rows_for(build_run(tmp_path / "a")))
    second = Spec(run_id="run-20261201t100000z-b1b2c3d4")
    import_rows(migrated, rows_for(build_run(tmp_path / "b", second)))
    assert counts(migrated)["agent_versions"] == 1
    assert counts(migrated)["evaluation_runs"] == 2


def dump(database: Database) -> dict[str, list[str]]:
    """Every stored row of every table, as text (for proving that nothing changed)."""
    with database.engine.connect() as conn:
        return {
            table: sorted(str(tuple(r)) for r in conn.execute(text(f"SELECT * FROM {table}")))
            for table in TABLES
        }


def test_shared_versions_are_never_mutated(migrated: Database, tmp_path: Path) -> None:
    """A: same hash and identical settings share one row; conflicting settings are rejected;
    neither case alters the stored version (or anything else)."""
    import_rows(migrated, rows_for(build_run(tmp_path / "a")))
    after_first = dump(migrated)
    second = Spec(run_id="run-20261201t100000z-b1b2c3d4")
    import_rows(migrated, rows_for(build_run(tmp_path / "b", second)))
    assert dump(migrated)["agent_versions"] == after_first["agent_versions"]
    assert counts(migrated)["agent_versions"] == 1
    snapshot = dump(migrated)
    conflicting = Spec(run_id="run-20261201t100000z-c1b2c3d4", extra_plan={"max_tool_calls": 99})
    with pytest.raises(ImportConflict, match="agent version"):
        import_rows(migrated, rows_for(build_run(tmp_path / "c", conflicting)))
    assert dump(migrated) == snapshot  # not even the failed run's own rows remain


def test_a_failed_import_leaves_existing_runs_and_their_version_untouched(
    migrated: Database, tmp_path: Path
) -> None:
    """B: the failing run shares the stored version and fails at COMMIT (deferred key)."""
    import_rows(migrated, rows_for(build_run(tmp_path / "a", RAG)))
    snapshot = dump(migrated)
    rows = rows_for(
        build_run(tmp_path / "b", dataclasses.replace(RAG, run_id="run-20261201t100000z-b1b2c3d4"))
    )
    judges = ({**rows.judge_results[0], "trace_id": uuid.uuid4()}, *rows.judge_results[1:])
    with pytest.raises(ImportRejected, match="fk_judge_results"):
        import_rows(migrated, dataclasses.replace(rows, judge_results=judges))
    assert dump(migrated) == snapshot


def test_the_referenced_version_is_part_of_the_identity_of_an_existing_run(
    migrated: Database, tmp_path: Path
) -> None:
    """C: the run id exists with identical rows, but the version snapshot now differs."""
    rows = rows_for(build_run(tmp_path))
    import_rows(migrated, rows)
    snapshot = dump(migrated)
    changed = dataclasses.replace(
        rows, agent_version={**rows.agent_version, "settings": {"max_tool_calls": 1}}
    )
    with pytest.raises(ImportConflict, match="agent version"):
        import_rows(migrated, changed)
    assert dump(migrated) == snapshot


def test_cli_reports_an_unreachable_database_as_exit_2_without_details(
    tmp_path: Path,
) -> None:
    """D: infrastructure failure: nonzero, no host, user, password or driver text."""
    environ = {
        "AGENTTRACE_DB_HOST": "127.0.0.1",
        "AGENTTRACE_DB_PORT": "1",
        "AGENTTRACE_DB_NAME": "n",
        "AGENTTRACE_DB_USER": "very-secret-user",
        "AGENTTRACE_DB_PASSWORD": "very-secret-password",
    }
    run_dir = build_run(tmp_path)
    before = fingerprint(run_dir)
    out, err = io.StringIO(), io.StringIO()
    assert main([str(run_dir)], environ=environ, out=out, err=err) == 2
    message = err.getvalue()
    assert message.startswith("failed:") and "nothing was imported" in message
    for leaked in ("very-secret", "127.0.0.1", "postgresql", "connection to server"):
        assert leaked not in message
    assert fingerprint(run_dir) == before


# --- concurrency ---


def _race(migrated: Database, jobs: list[Callable[[], Any]]) -> list[Any]:
    """Start every job while the run-import lock is held elsewhere, then release it, so the jobs
    really queue on the database lock instead of merely running one after another."""
    results: list[Any] = [None] * len(jobs)

    def run(i: int) -> None:
        try:
            results[i] = jobs[i]()
        except Exception as exc:  # recorded for the assertions
            results[i] = exc

    with migrated.engine.connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:ns, hashtext(:run))"),
                       {"ns": LOCK_NAMESPACE, "run": Spec().run_id})  # fmt: skip
        threads = [threading.Thread(target=run, args=(i,)) for i in range(len(jobs))]
        for thread in threads:
            thread.start()
        time.sleep(0.5)  # both imports are now blocked on the lock
        waiting = holder.execute(
            text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
        ).scalar_one()
        holder.execute(text("SELECT pg_advisory_unlock(:ns, hashtext(:run))"),
                       {"ns": LOCK_NAMESPACE, "run": Spec().run_id})  # fmt: skip
        holder.commit()
        for thread in threads:
            thread.join(timeout=60)
    assert waiting == len(jobs)  # proof that they overlapped
    return results


def test_concurrent_identical_imports_store_the_run_once(
    migrated: Database, tmp_path: Path
) -> None:
    rows = rows_for(build_run(tmp_path, RAG))
    results = _race(migrated, [lambda: import_rows(migrated, rows)] * 2)
    assert sorted(r.status.value for r in results) == ["already_present", "imported"]
    assert counts(migrated)["evaluation_runs"] == 1 and counts(migrated)["trials"] == 6


def test_concurrent_conflicting_imports_keep_exactly_one(
    migrated: Database, tmp_path: Path
) -> None:
    a = rows_for(build_run(tmp_path / "a"))
    b = rows_for(build_run(tmp_path / "b", Spec(notice="synthetic test fixture, other")))
    results = _race(migrated, [lambda: import_rows(migrated, a), lambda: import_rows(migrated, b)])
    assert sum(isinstance(r, ImportConflict) for r in results) == 1
    assert sum(getattr(r, "status", None) is ImportStatus.IMPORTED for r in results) == 1
    assert counts(migrated)["evaluation_runs"] == 1 and counts(migrated)["trials"] == 2


# --- atomicity ---


def test_a_failure_in_the_middle_leaves_no_partial_run(migrated: Database, tmp_path: Path) -> None:
    rows = rows_for(build_run(tmp_path))
    bad_spans = (*rows.spans[:-1], {**rows.spans[-1], "kind": "not-a-kind"})
    with pytest.raises(ImportRejected, match="ck_spans_kind_valid"):
        import_rows(migrated, dataclasses.replace(rows, spans=bad_spans))
    assert counts(migrated) == dict.fromkeys(TABLES, 0)  # run, cases, trials... all rolled back
    assert import_rows(migrated, rows).status is ImportStatus.IMPORTED  # and it can be retried


def test_a_deferred_key_failure_at_commit_leaves_nothing(
    migrated: Database, tmp_path: Path
) -> None:
    rows = rows_for(build_run(tmp_path, RAG))
    judges = (
        {**rows.judge_results[0], "trace_id": uuid.uuid4()},  # names no judge trace
        *rows.judge_results[1:],
    )
    with pytest.raises(ImportRejected, match="fk_judge_results_trial_id_trace_id_trace_role"):
        import_rows(migrated, dataclasses.replace(rows, judge_results=judges))
    assert counts(migrated) == dict.fromkeys(TABLES, 0)


def test_a_database_outage_then_a_retry(migrated: Database, tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    before = fingerprint(run_dir)
    rows = rows_for(run_dir)
    unreachable = Database(migrated.settings.model_copy(update={"host": "127.0.0.1", "port": 1}))
    try:
        with pytest.raises(ImportDatabaseError, match="nothing was imported"):
            import_rows(unreachable, rows)
    finally:
        unreachable.dispose()
    assert counts(migrated)["evaluation_runs"] == 0
    assert import_rows(migrated, rows).status is ImportStatus.IMPORTED  # recovery: re-import
    assert fingerprint(run_dir) == before


def test_an_unmigrated_database_is_refused(db: Database, tmp_path: Path) -> None:  # noqa: F811
    with pytest.raises(SchemaNotCurrent, match="no revision"):
        import_rows(db, rows_for(build_run(tmp_path)))


# --- CLI ---


def test_cli_end_to_end_exit_codes(migrated: Database, tmp_path: Path) -> None:
    settings = migrated.settings
    environ = {
        "AGENTTRACE_DB_HOST": settings.host,
        "AGENTTRACE_DB_PORT": str(settings.port),
        "AGENTTRACE_DB_NAME": settings.name,
        "AGENTTRACE_DB_USER": settings.user,
        "AGENTTRACE_DB_PASSWORD": settings.password.get_secret_value(),
    }
    run_dir = build_run(tmp_path / "a")

    def cli(path: Path) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        code = main([str(path)], environ=environ, out=out, err=err)
        return code, out.getvalue() + err.getvalue()

    code, text1 = cli(run_dir)
    assert code == 0 and text1.startswith("imported: run-20261201t100000z-a1b2c3d4")
    code, text2 = cli(run_dir)
    assert code == 0 and text2.startswith("already present:")
    code, text3 = cli(build_run(tmp_path / "b", Spec(notice="synthetic, different")))
    assert code == 1 and text3.startswith("rejected:")
    for output in (text1, text2, text3):
        assert settings.password.get_secret_value() not in output


# --- the real historical runs (local only: runs/ is gitignored, so CI skips this) ---


REAL_RUNS = (
    sorted((ROOT / "runs" / "live").glob("run-*")) if (ROOT / "runs" / "live").is_dir() else []
)


@pytest.mark.skipif(
    not REAL_RUNS, reason="no saved live runs in this checkout (runs/ is gitignored)"
)
def test_every_saved_live_run_imports_faithfully_and_idempotently(migrated: Database) -> None:
    before = {d: fingerprint(d) for d in REAL_RUNS}
    for run_dir in REAL_RUNS:
        assert import_rows(migrated, rows_for(run_dir)).status is ImportStatus.IMPORTED
    for run_dir in REAL_RUNS:
        assert import_rows(migrated, rows_for(run_dir)).status is ImportStatus.ALREADY_PRESENT
    assert {d: fingerprint(d) for d in REAL_RUNS} == before
    assert counts(migrated)["evaluation_runs"] == len(REAL_RUNS)
