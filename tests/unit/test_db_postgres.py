"""Real PostgreSQL checks. Excluded by default; run with `uv run pytest -m postgres`.

Requires a running server configured through AGENTTRACE_DB_* (see .env.example and
docker-compose.yml), e.g. `uv run --env-file .env pytest -m postgres`. When selected, an
unreachable database FAILS the test: it is never silently skipped. Only `SELECT 1`, temporary
tables (private to one connection, gone at disconnect) and catalog lookups are used.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import text

from agenttrace.db import Database
from agenttrace.db.check import check_connection

pytestmark = pytest.mark.postgres


@pytest.fixture
def database() -> Iterator[Database]:
    db = Database.from_env()
    try:
        yield db
    finally:
        db.dispose()


def test_check_connection_reaches_a_real_server(database: Database) -> None:
    message = check_connection(database)
    assert message.startswith("PostgreSQL ")
    assert database.settings.location in message


def test_session_executes_a_query_and_reports_the_server_version(database: Database) -> None:
    with database.session() as session:
        assert session.execute(text("SELECT 1")).scalar_one() == 1
        version_num = int(session.execute(text("SHOW server_version_num")).scalar_one())
    assert version_num >= 160000  # a currently supported major version


def test_exception_rolls_back_including_ddl(database: Database) -> None:
    """PostgreSQL DDL is transactional: a rolled-back CREATE TABLE leaves nothing behind."""
    with pytest.raises(RuntimeError, match="abort"):
        with database.session() as session:
            session.execute(text("CREATE TEMP TABLE m31_rollback (x int)"))
            session.execute(text("INSERT INTO m31_rollback VALUES (1)"))
            raise RuntimeError("abort")
    with database.session() as session:
        assert (
            session.execute(text("SELECT to_regclass('pg_temp.m31_rollback')")).scalar_one() is None
        )


def test_work_is_not_committed_unless_the_caller_commits(database: Database) -> None:
    with database.session() as session:
        session.execute(text("CREATE TEMP TABLE m31_uncommitted (x int)"))
    with database.session() as session:
        assert (
            session.execute(text("SELECT to_regclass('pg_temp.m31_uncommitted')")).scalar_one()
            is None
        )
