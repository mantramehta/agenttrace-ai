"""Engine and session lifecycle, tested with mocks: no database is contacted."""

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from sqlalchemy.pool import QueuePool

from agenttrace.db import Database, DatabaseSettings, create_db_engine
from agenttrace.db import engine as engine_module

SECRET = "s3cr3t-P@ss/w:rd#1"
# `.invalid` never resolves, so an accidental connection attempt could not reach any real server.
SETTINGS = DatabaseSettings(
    host="db.invalid",
    name="agenttrace_test",
    user="tester",
    password=SECRET,  # type: ignore[arg-type]
)
SRC = Path(__file__).resolve().parents[2] / "src"


def test_engine_is_configured_with_a_bounded_pool_and_does_not_connect() -> None:
    engine = create_db_engine(SETTINGS)
    try:
        pool = engine.pool
        assert isinstance(pool, QueuePool)
        assert (pool.size(), pool._max_overflow) == (
            engine_module.POOL_SIZE,
            engine_module.MAX_OVERFLOW,
        )  # noqa: SLF001
        assert pool._pre_ping is True  # noqa: SLF001
        assert engine.url.drivername == "postgresql+psycopg"
        assert pool.checkedout() == 0 and pool.checkedin() == 0  # nothing was opened
        assert SECRET not in str(engine.url) and SECRET not in repr(engine)
    finally:
        engine.dispose()


def test_importing_and_constructing_never_connects() -> None:
    """In a fresh interpreter where any connection attempt is fatal: import, build, dispose."""
    program = (
        "import socket, psycopg\n"
        "def boom(*a, **k): raise SystemExit('connection attempted')\n"
        "socket.socket.connect = boom; socket.socket.connect_ex = boom\n"
        "psycopg.connect = boom; psycopg.Connection.connect = boom\n"
        "import agenttrace.db, agenttrace.db.check\n"
        "from agenttrace.db import Database, DatabaseSettings\n"
        "db = Database(DatabaseSettings(host='db.invalid', name='n', user='u', password='p'))\n"
        "db.dispose()\n"
        "print('quiet')\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", program],
        capture_output=True,
        text=True,
        env={"PYTHONPATH": str(SRC), "SYSTEMROOT": "C:\\Windows"},
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "quiet"


def make_database(session: MagicMock) -> Database:
    db = Database(SETTINGS)
    db._sessions = MagicMock(return_value=session)  # noqa: SLF001
    return db


def test_session_does_not_commit_by_itself_and_always_closes() -> None:
    session = MagicMock()
    with make_database(session).session() as yielded:
        assert yielded is session
        session.close.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.close.assert_called_once_with()


def test_explicit_commit_is_the_callers_choice() -> None:
    session = MagicMock()
    with make_database(session).session() as s:
        s.commit()
    session.commit.assert_called_once_with()
    session.close.assert_called_once_with()


def test_exception_rolls_back_then_closes_and_propagates() -> None:
    session = MagicMock()
    calls: list[str] = []
    session.rollback.side_effect = lambda: calls.append("rollback")
    session.close.side_effect = lambda: calls.append("close")
    with pytest.raises(ValueError, match="boom"):
        with make_database(session).session():
            raise ValueError("boom")
    assert calls == ["rollback", "close"]
    session.commit.assert_not_called()


def test_session_is_closed_even_if_rollback_itself_fails() -> None:
    session = MagicMock()
    session.rollback.side_effect = RuntimeError("rollback failed")
    with pytest.raises(RuntimeError, match="rollback failed"):
        with make_database(session).session():
            raise ValueError("original")
    session.close.assert_called_once_with()


def test_keyboard_interrupt_also_rolls_back_and_closes() -> None:
    session = MagicMock()
    with pytest.raises(KeyboardInterrupt):
        with make_database(session).session():
            raise KeyboardInterrupt
    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()


def test_each_operation_gets_its_own_session() -> None:
    db = Database(SETTINGS)
    made: list[MagicMock] = []

    def factory() -> MagicMock:
        made.append(MagicMock())
        return made[-1]

    db._sessions = MagicMock(side_effect=factory)  # noqa: SLF001
    with db.session() as first:
        with db.session() as second:
            assert first is not second
    assert len(made) == 2
    assert all(m.close.call_count == 1 for m in made)


def test_real_sessions_share_one_engine_and_are_distinct_objects() -> None:
    db = Database(SETTINGS)
    try:
        with db.session() as a, db.session() as b:  # sessions are lazy: no connection is made
            assert a is not b
            assert a.get_bind() is b.get_bind() is db.engine
    finally:
        db.dispose()


def test_there_is_no_module_level_engine_or_session() -> None:
    from sqlalchemy import Engine
    from sqlalchemy.orm import Session

    for module in (
        engine_module,
        sys.modules["agenttrace.db"],
        sys.modules["agenttrace.db.config"],
    ):
        assert not [v for v in vars(module).values() if isinstance(v, Engine | Session)]


def test_from_env_builds_a_database_without_connecting() -> None:
    db = Database.from_env(
        {
            "AGENTTRACE_DB_NAME": "n",
            "AGENTTRACE_DB_USER": "u",
            "AGENTTRACE_DB_PASSWORD": SECRET,
            "AGENTTRACE_DB_HOST": "db.invalid",
        }
    )
    try:
        assert db.settings.host == "db.invalid"
        assert db.engine.pool.status()  # pool exists, nothing connected
    finally:
        db.dispose()


def test_dispose_disposes_the_engine() -> None:
    db = Database(SETTINGS)
    db._engine = MagicMock()  # noqa: SLF001
    db.dispose()
    db._engine.dispose.assert_called_once_with()  # noqa: SLF001
