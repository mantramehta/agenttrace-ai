"""Alembic environment: runs only when an Alembic command runs, never on import of agenttrace.

Connection settings come from the application's own configuration (`AGENTTRACE_DB_*`, see
agenttrace.db.config), so no URL or credential is stored in alembic.ini. The URL is passed to
SQLAlchemy as an object and never rendered or logged.

Three ways in:
- online (CLI): `alembic upgrade head` builds a short-lived engine from the environment;
- online (tests/tools): a caller may pass an open connection in `config.attributes["connection"]`;
- offline (`--sql`): renders SQL for PostgreSQL without connecting and without credentials.

Comparison settings matter for `alembic check` (the drift guard): column types and server
defaults are compared, not only tables and columns. (`alembic check` does not compare CHECK
constraint bodies; tests/unit/test_db_migrations.py compares PostgreSQL's catalog for that.)
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import Connection, create_engine
from sqlalchemy.pool import NullPool

from agenttrace.db.config import DatabaseSettings
from agenttrace.db.engine import CONNECT_TIMEOUT_SECONDS
from agenttrace.db.models import Base

config = context.config
target_metadata = Base.metadata

if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def run_offline() -> None:
    context.configure(
        dialect_name="postgresql",
        target_metadata=target_metadata,
        literal_binds=True,
        # "named" paramstyle: with psycopg's default ("pyformat") every literal `%` in the
        # rendered script would be doubled (`a %% b`), which PostgreSQL rejects.
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    settings = DatabaseSettings.from_env()
    # NullPool: a migration is one short operation; nothing should stay connected afterwards.
    engine = create_engine(
        settings.sqlalchemy_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )
    try:
        with engine.connect() as connection:
            _run(connection)
            connection.commit()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
