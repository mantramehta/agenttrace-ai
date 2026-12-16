"""The explicit connectivity check: failure handling and secret redaction. No server contacted
except one refused loopback connection to a port nothing listens on."""

import io
import logging
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from agenttrace.db import Database, DatabaseSettings
from agenttrace.db.check import DatabaseConnectionError, check_connection, main

SECRET = "s3cr3t-P@ss/w:rd#1"
USER = "very-secret-user-name"
SETTINGS = DatabaseSettings(
    host="db.invalid",
    port=5999,
    name="agenttrace_test",
    user=USER,
    password=SECRET,  # type: ignore[arg-type]
)
ENV = {
    "AGENTTRACE_DB_HOST": "db.invalid",
    "AGENTTRACE_DB_PORT": "5999",
    "AGENTTRACE_DB_NAME": "agenttrace_test",
    "AGENTTRACE_DB_USER": USER,
    "AGENTTRACE_DB_PASSWORD": SECRET,
}


class FakeDriverError(Exception):
    """Stands in for psycopg.OperationalError: carries `sqlstate` and a leaky message."""

    def __init__(self, sqlstate: str | None) -> None:
        super().__init__(f'FATAL: password authentication failed for user "{USER}" pw={SECRET}')
        self.sqlstate = sqlstate


def failing_database(sqlstate: str | None) -> Database:
    db = Database(SETTINGS)
    db._engine = MagicMock()  # noqa: SLF001
    db._engine.connect.side_effect = OperationalError(
        f"SELECT 1 -- {SECRET}", {"password": SECRET}, FakeDriverError(sqlstate)
    )
    return db


def working_database(
    version: tuple[int, ...] | None = (18, 1),
) -> tuple[Database, MagicMock]:
    db = Database(SETTINGS)
    connection = MagicMock()
    connection.execute.return_value.scalar_one.return_value = 1
    connection.dialect.server_version_info = version
    db._engine = MagicMock()  # noqa: SLF001
    db._engine.connect.return_value.__enter__.return_value = connection
    return db, connection


def test_success_reports_version_and_location_without_credentials() -> None:
    db, _ = working_database()
    message = check_connection(db)
    assert message == "PostgreSQL 18.1 reachable at db.invalid:5999/agenttrace_test"
    assert SECRET not in message and USER not in message


def test_success_runs_exactly_select_1() -> None:
    db, connection = working_database()
    check_connection(db)
    (statement,) = connection.execute.call_args.args
    assert str(statement) == "SELECT 1"
    assert connection.execute.call_count == 1


@pytest.mark.parametrize(
    ("sqlstate", "expected"),
    [
        (None, "no response from the server"),
        ("28P01", "authentication failed"),
        ("3D000", "database does not exist"),
        ("53300", "SQLSTATE 53300"),
    ],
)
def test_failures_are_explained_without_leaking_driver_text(
    sqlstate: str | None, expected: str
) -> None:
    with pytest.raises(DatabaseConnectionError) as info:
        check_connection(failing_database(sqlstate))
    text = str(info.value)
    assert expected in text
    assert "db.invalid:5999/agenttrace_test" in text
    assert "OperationalError" in text
    for leaked in (SECRET, USER, "s3cr3t", "password authentication failed"):
        assert leaked not in text
    assert info.value.__cause__ is None and info.value.__suppress_context__  # no chained traceback


def test_main_reports_missing_configuration_with_exit_2() -> None:
    out, err = io.StringIO(), io.StringIO()
    assert main({}, out, err) == 2
    assert "AGENTTRACE_DB_PASSWORD" in err.getvalue() and out.getvalue() == ""


def test_main_configuration_error_never_echoes_values() -> None:
    err = io.StringIO()
    code = main({**ENV, "AGENTTRACE_DB_PORT": "nope"}, io.StringIO(), err)
    assert code == 2
    assert "AGENTTRACE_DB_PORT" in err.getvalue()
    assert SECRET not in err.getvalue() and USER not in err.getvalue()


def test_a_real_refused_connection_fails_clearly_and_quietly(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """Real psycopg against loopback port 1 (nothing listens): exit 1, no credentials anywhere."""
    caplog.set_level(logging.DEBUG)
    out, err = io.StringIO(), io.StringIO()
    code = main({**ENV, "AGENTTRACE_DB_HOST": "127.0.0.1", "AGENTTRACE_DB_PORT": "1"}, out, err)
    assert code == 1
    assert out.getvalue() == ""
    message = err.getvalue()
    assert message.startswith("FAILED: cannot connect to PostgreSQL at 127.0.0.1:1/agenttrace_test")
    captured = capsys.readouterr()
    everything = message + caplog.text + captured.out + captured.err
    for leaked in (SECRET, USER, "s3cr3t"):
        assert leaked not in everything


def test_check_has_no_provider_or_agent_dependencies() -> None:
    import agenttrace.db.check as module

    source = open(module.__file__, encoding="utf-8").read()  # noqa: SIM115
    for forbidden in ("anthropic", "voyage", "shopdesk", "agenttrace.llm", "agenttrace.rag"):
        assert forbidden not in source
