"""Engine and session management (synchronous SQLAlchemy 2.0 + Psycopg 3).

One `Database` owns one `Engine` (and so one connection pool) and hands out short-lived
`Session`s. There is no module-level engine and no global session: the application creates a
`Database` once at startup, and every independent operation takes its own session.

    db = Database.from_env()
    with db.session() as session:          # one session per independent operation
        session.execute(...)
        session.commit()                   # commit only when you mean it

Leaving the block without `commit()` discards the work. An exception rolls back first, then the
session is always closed, which returns its connection to the pool.

Creating an engine does not connect; the first connection happens on first use.
"""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Self

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from agenttrace.db.config import DatabaseSettings

POOL_SIZE = 5  # steady connections kept open
MAX_OVERFLOW = 5  # extra connections allowed under burst, closed when returned
POOL_TIMEOUT_SECONDS = 30  # how long a caller waits for a free connection
POOL_RECYCLE_SECONDS = 1800  # replace connections older than this (idle-timeout proxies)
CONNECT_TIMEOUT_SECONDS = 5  # TCP + authentication, so an unreachable server fails fast


def create_db_engine(settings: DatabaseSettings) -> Engine:
    """Build an engine with a bounded connection pool. Does not connect."""
    return create_engine(
        settings.sqlalchemy_url,
        pool_size=POOL_SIZE,
        max_overflow=MAX_OVERFLOW,
        pool_timeout=POOL_TIMEOUT_SECONDS,
        pool_recycle=POOL_RECYCLE_SECONDS,
        pool_pre_ping=True,  # a stale pooled connection is replaced instead of failing a caller
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
    )


class Database:
    def __init__(self, settings: DatabaseSettings) -> None:
        self._settings = settings
        self._engine = create_db_engine(settings)
        # expire_on_commit=False: objects stay readable after commit instead of silently
        # reloading (and failing once the session is closed).
        self._sessions = sessionmaker(bind=self._engine, expire_on_commit=False)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self:
        return cls(DatabaseSettings.from_env(environ))

    @property
    def settings(self) -> DatabaseSettings:
        return self._settings

    @property
    def engine(self) -> Engine:
        return self._engine

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A new session for one independent operation. Never commits by itself."""
        session = self._sessions()
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        """Close all pooled connections. Call at shutdown."""
        self._engine.dispose()
