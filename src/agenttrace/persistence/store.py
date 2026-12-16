"""One PostgreSQL transaction per run: insert the whole hierarchy, or confirm an identical copy.

Order inside the single transaction:
  1. the database must be at the Alembic head this code was written for;
  2. `pg_advisory_xact_lock` on the run id: concurrent imports of the same run queue here, so the
     existence check below and the inserts cannot interleave (the run id primary key remains the
     final backstop);
  3. run id already stored -> read every stored row of that run back and compare it with the
     rows this import would write: identical -> ALREADY_PRESENT (nothing written); different ->
     ImportConflict (nothing written, nothing deleted);
  4. agent version: INSERT ... ON CONFLICT DO NOTHING, then the stored snapshot must equal ours;
  5. insert run, cases, trials, traces, spans, assertions, judge results;
  6. COMMIT: the deferred keys (span parents, judge traces) are checked here.

Any failure rolls the whole transaction back (Database.session), so a run is either fully
present or absent. The lock is released with the transaction.

Identity of an import (why no fingerprint column is needed): the comparison is over the mapped
rows themselves, i.e. every stored value. JSONB comparison is by value, so key order in the
source files does not matter. Timestamps come from the evidence, not from the import, so a
re-import of unchanged files compares equal; `persisted_at` (when it was imported) and the
surrogate trial id are excluded. Optional supporting files (judge and embedding cost) are part
of the compared rows, so adding, removing or editing one after an import is a conflict.
"""

from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Table, func, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from agenttrace.db import migrations
from agenttrace.db import models as m
from agenttrace.db.engine import Database
from agenttrace.persistence.errors import (
    ImportConflict,
    ImportDatabaseError,
    ImportError_,
    ImportRejected,
    SchemaNotCurrent,
)
from agenttrace.persistence.mapping import TRIAL_KEY, Row, RunRows

# First key of the two-key advisory lock: a constant namespace for run imports ("AT").
LOCK_NAMESPACE = 0x4154

VERSIONS: Table = m.AgentVersion.__table__  # type: ignore[assignment]
RUNS: Table = m.EvaluationRun.__table__  # type: ignore[assignment]
CASES: Table = m.RunCase.__table__  # type: ignore[assignment]
TRIALS: Table = m.Trial.__table__  # type: ignore[assignment]
TRACES: Table = m.Trace.__table__  # type: ignore[assignment]
SPANS: Table = m.SpanRow.__table__  # type: ignore[assignment]
ASSERTIONS: Table = m.AssertionResultRow.__table__  # type: ignore[assignment]
JUDGES: Table = m.JudgeResultRow.__table__  # type: ignore[assignment]
NOT_COMPARED = {"persisted_at", "id", "trial_id"}


class ImportStatus(StrEnum):
    IMPORTED = "imported"
    ALREADY_PRESENT = "already_present"


@dataclass(frozen=True)
class ImportOutcome:
    status: ImportStatus
    run_id: str
    counts: dict[str, int]


@cache
def expected_revision() -> str:
    """The Alembic head shipped with this code (read from the migration scripts, no database)."""
    script = ScriptDirectory(str(Path(migrations.__file__).parent))
    head = script.get_current_head()
    assert head is not None
    return head


def import_rows(database: Database, rows: RunRows) -> ImportOutcome:
    try:
        with database.session() as session:
            _check_revision(session)
            session.execute(
                select(func.pg_advisory_xact_lock(LOCK_NAMESPACE, func.hashtext(rows.run_id)))
            )
            stored = session.scalar(select(RUNS.c.run_id).where(RUNS.c.run_id == rows.run_id))
            if stored is not None:
                differences = _differences(_read_stored(session, rows.run_id), canonical(rows))
                if differences:
                    raise ImportConflict(
                        f"{rows.run_id} is already stored with different content "
                        f"(differs in: {', '.join(differences)}); nothing was changed"
                    )
                _ensure_version(session, rows.agent_version)
                return ImportOutcome(ImportStatus.ALREADY_PRESENT, rows.run_id, rows.counts())
            _ensure_version(session, rows.agent_version)
            _insert(session, rows)
            session.commit()  # deferred foreign keys are checked here
    except ImportError_:
        raise
    except IntegrityError as exc:
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None) or "unknown"
        raise ImportRejected(
            f"the database refused the evidence (constraint {constraint}); nothing was imported"
        ) from None
    except SQLAlchemyError as exc:
        raise ImportDatabaseError(
            f"database failure ({type(exc).__name__}); nothing was imported, the JSON evidence is "
            "unchanged, and the import can be re-run"
        ) from None
    return ImportOutcome(ImportStatus.IMPORTED, rows.run_id, rows.counts())


def _check_revision(session: Session) -> None:
    current = MigrationContext.configure(session.connection()).get_current_revision()
    expected = expected_revision()
    if current != expected:
        raise SchemaNotCurrent(
            f"database schema is at {current or 'no revision'}, expected {expected}; "
            "run `alembic upgrade head` first"
        )


def _ensure_version(session: Session, row: Row) -> None:
    session.execute(pg_insert(VERSIONS).values(**row).on_conflict_do_nothing())
    stored = session.execute(
        select(VERSIONS).where(VERSIONS.c.config_sha256 == row["config_sha256"])
    ).one()
    if dict(stored._mapping) != row:
        raise ImportConflict(
            f"agent version {row['config_sha256'][:12]} is already stored with a different "
            "configuration snapshot; nothing was changed"
        )


def _insert(session: Session, rows: RunRows) -> None:
    session.execute(insert(RUNS), [rows.run])
    session.execute(insert(CASES), list(rows.run_cases))
    ids: dict[tuple[str, int], int] = {}
    if rows.trials:
        returned = session.execute(
            insert(TRIALS).returning(TRIALS.c.id, TRIALS.c.case_id, TRIALS.c.trial_index),
            list(rows.trials),
        )
        ids = {(r.case_id, r.trial_index): r.id for r in returned}

    def with_trial_id(batch: tuple[Row, ...]) -> list[Row]:
        out = []
        for row in batch:
            copy = {k: v for k, v in row.items() if k != TRIAL_KEY}
            copy["trial_id"] = ids[row[TRIAL_KEY]]
            out.append(copy)
        return out

    for table, batch in (
        (TRACES, with_trial_id(rows.traces)),
        (SPANS, list(rows.spans)),
        (ASSERTIONS, with_trial_id(rows.assertion_results)),
        (JUDGES, with_trial_id(rows.judge_results)),
    ):
        if batch:
            session.execute(insert(table), batch)


# --- comparison --------------------------------------------------------------------------------

Canonical = dict[str, dict[Any, Row]]


def canonical(rows: RunRows) -> Canonical:
    def strip(row: Row) -> Row:
        return {k: v for k, v in row.items() if k not in NOT_COMPARED}

    return {
        "evaluation_runs": {rows.run["run_id"]: strip(rows.run)},
        "run_cases": {r["case_id"]: strip(r) for r in rows.run_cases},
        "trials": {(r["case_id"], r["trial_index"]): strip(r) for r in rows.trials},
        "traces": {r["trace_id"]: strip(r) for r in rows.traces},
        "spans": {r["span_id"]: strip(r) for r in rows.spans},
        "assertion_results": {
            (*r[TRIAL_KEY], r["assertion_id"]): strip(r) for r in rows.assertion_results
        },
        "judge_results": {(*r[TRIAL_KEY], r["kind"]): strip(r) for r in rows.judge_results},
    }


def _read_stored(session: Session, run_id: str) -> Canonical:
    def rows_of(statement: Any) -> list[Row]:
        return [dict(r._mapping) for r in session.execute(statement)]

    trials = rows_of(select(TRIALS).where(TRIALS.c.run_id == run_id))
    keys = {t["id"]: (t["case_id"], t["trial_index"]) for t in trials}
    trial_ids = list(keys)
    traces = rows_of(select(TRACES).where(TRACES.c.trial_id.in_(trial_ids)))
    trace_ids = [t["trace_id"] for t in traces]

    def keyed(batch: list[Row]) -> list[Row]:
        for row in batch:
            row[TRIAL_KEY] = keys[row["trial_id"]]
        return batch

    stored = RunRows(
        agent_version={},
        run=rows_of(select(RUNS).where(RUNS.c.run_id == run_id))[0],
        run_cases=tuple(rows_of(select(CASES).where(CASES.c.run_id == run_id))),
        trials=tuple(trials),
        traces=tuple(keyed(traces)),
        spans=tuple(rows_of(select(SPANS).where(SPANS.c.trace_id.in_(trace_ids)))),
        assertion_results=tuple(
            keyed(rows_of(select(ASSERTIONS).where(ASSERTIONS.c.trial_id.in_(trial_ids))))
        ),
        judge_results=tuple(keyed(rows_of(select(JUDGES).where(JUDGES.c.trial_id.in_(trial_ids))))),
    )
    return canonical(stored)


def _differences(stored: Canonical, incoming: Canonical) -> list[str]:
    """Names of the tables whose rows differ (never the values themselves)."""
    return [table for table in incoming if stored.get(table) != incoming[table]]
