"""Explicit connectivity check: `uv run --env-file .env python -m agenttrace.db.check`.

Runs a single `SELECT 1` and nothing else, only when invoked. It touches no tables, makes no
provider calls and has no side effects. Output never contains credentials: not the password, not
the user name, and not the driver's own error text (which can echo connection details).
Exit codes: 0 reachable, 1 not reachable, 2 configuration error.
"""

import sys
from collections.abc import Mapping
from typing import TextIO

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from agenttrace.db.config import DatabaseConfigurationError, DatabaseSettings
from agenttrace.db.engine import Database


class DatabaseConnectionError(RuntimeError):
    """The database could not be reached or rejected the connection. Carries no credentials."""


def _reason(exc: SQLAlchemyError) -> str:
    # SQLSTATE comes from the server, so it is a safe, stable way to tell failures apart.
    sqlstate = getattr(getattr(exc, "orig", None), "sqlstate", None)
    if sqlstate in ("28P01", "28000"):
        return "authentication failed (check AGENTTRACE_DB_USER and AGENTTRACE_DB_PASSWORD)"
    if sqlstate == "3D000":
        return "the database does not exist (check AGENTTRACE_DB_NAME)"
    if sqlstate is None:
        return "no response from the server (is PostgreSQL running? check host and port)"
    return f"the server refused the connection (SQLSTATE {sqlstate})"


def check_connection(database: Database) -> str:
    """Run `SELECT 1`. Returns a credential-free success description, or raises."""
    settings = database.settings
    try:
        with database.engine.connect() as connection:
            if connection.execute(text("SELECT 1")).scalar_one() != 1:
                raise DatabaseConnectionError("unexpected result from SELECT 1")
            version = connection.dialect.server_version_info
    except SQLAlchemyError as exc:
        # `from None`: the driver's message and traceback can include connection details.
        raise DatabaseConnectionError(
            f"cannot connect to PostgreSQL at {settings.location}: {_reason(exc)} "
            f"[{type(exc).__name__}]"
        ) from None
    shown = ".".join(str(part) for part in version) if version else "unknown version"
    return f"PostgreSQL {shown} reachable at {settings.location}"


def main(
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    try:
        settings = DatabaseSettings.from_env(environ)
    except DatabaseConfigurationError as exc:
        print(f"configuration error: {exc}", file=err)
        return 2
    database = Database(settings)
    try:
        print(f"OK: {check_connection(database)}", file=out)
        return 0
    except DatabaseConnectionError as exc:
        print(f"FAILED: {exc}", file=err)
        return 1
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
