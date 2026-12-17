"""Read-only FastAPI application over the persisted evaluations (M3.5).

Lifecycle: the `Database` (engine + pool) is created when the app starts (lifespan) and
disposed when it stops; nothing connects at import or startup. Each request gets its own
Session; its transaction is set READ ONLY in PostgreSQL itself on first use and is never
committed, so a GET cannot write even through a bug. Only GET routes exist. No provider calls,
no imports, no agent execution.

Not production-secure on its own: there is NO authentication. Before exposing it beyond the
local machine, add authentication and connect with a least-privilege, read-only database role.
No CORS middleware is installed (browsers on other origins cannot call it by default).

Errors: 404 with a fixed message for a missing run or trial; 422 for invalid parameters
(FastAPI validation, before any database access); 503 with a fixed message when the database
is unreachable or fails. Driver messages, hosts and credentials are never returned.
"""

import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from alembic.runtime.migration import MigrationContext
from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime
from sqlalchemy import Connection, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction

from agenttrace.api import public_scrub as scrub
from agenttrace.api import repository as repo
from agenttrace.api import schemas as s
from agenttrace.db.engine import Database
from agenttrace.persistence.store import expected_revision
from agenttrace.runner.compare import ComparisonError, compare_runs
from agenttrace.runner.models import RunStatus, Verdict

RUN_ID = r"^run-[0-9]{8}t[0-9]{6}z-[0-9a-f]{8}$"
SLUG = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
SHA256 = r"^[0-9a-f]{64}$"
MAX_TRIAL_ID = 2**63 - 1
DB_UNAVAILABLE = "database unavailable"
# A query that runs longer is cancelled by PostgreSQL (and answered with a 503), so one slow or
# runaway request cannot hold a worker and a connection indefinitely. Applied per transaction.
STATEMENT_TIMEOUT_MS = 10_000
LOG = logging.getLogger("agenttrace.api")

RunIdPath = Annotated[str, Path(pattern=RUN_ID)]
TrialIdPath = Annotated[int, Path(ge=1, le=MAX_TRIAL_ID)]
Limit = Annotated[int, Query(ge=1, le=repo.MAX_LIMIT)]
Offset = Annotated[int, Query(ge=0, le=repo.MAX_OFFSET)]


def _guard(connection: Connection) -> None:
    """First statements of every request transaction (and of /health): refuse writes, bound time."""
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    connection.exec_driver_sql(f"SET LOCAL statement_timeout = {int(STATEMENT_TIMEOUT_MS)}")


def _read_only(session: Session, transaction: SessionTransaction, connection: Connection) -> None:
    _guard(connection)


def get_session(request: Request) -> Iterator[Session]:
    """One Session per request. Lazy: nothing connects until the first query, so requests
    rejected by validation never touch the database. Never committed."""
    database: Database = request.app.state.database
    with database.session() as session:
        event.listen(session, "after_begin", _read_only)
        yield session


SessionDep = Annotated[Session, Depends(get_session)]


def create_app(
    database: Database | None = None, *, public: bool = False, api_prefix: str = ""
) -> FastAPI:
    """With `database=None` the app builds its own from AGENTTRACE_DB_* at startup and disposes
    it at shutdown; a caller-provided database is left to the caller to dispose.

    `public=True` (M6.2, used only by agenttrace.demo.server): the interactive documentation and
    the OpenAPI document are not served (Swagger UI loads third-party assets), trace, judge and
    assertion responses pass through the server-side redaction in `public_scrub`, and /health says
    `public`. `api_prefix` mounts the routes under e.g. "/api" so one origin can also serve the
    frontend. The defaults leave the local developer API exactly as it was.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        db = database if database is not None else Database.from_env()
        app.state.database = db
        try:
            yield
        finally:
            if database is None:  # only what this app created
                db.dispose()

    app = FastAPI(
        title="AgentTrace AI (read-only)",
        description=(
            "Read-only access to persisted evaluation runs. No authentication: local use only."
        ),
        version="0.0.1",
        lifespan=lifespan,
        docs_url=None if public else "/docs",
        redoc_url=None if public else "/redoc",
        openapi_url=None if public else "/openapi.json",
    )

    @app.exception_handler(SQLAlchemyError)
    async def _database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        # Operators get the exception TYPE only: driver text can carry hosts and user names.
        LOG.warning("database error on %s: %s", request.url.path, type(exc).__name__)
        return JSONResponse(status_code=503, content={"detail": DB_UNAVAILABLE})

    def not_found(what: str) -> HTTPException:
        return HTTPException(status_code=404, detail=f"{what} not found")

    @app.get(f"{api_prefix}/health", response_model=s.Health, responses={503: {"model": s.Health}})
    def health(request: Request) -> Any:
        expected = expected_revision()
        database: Database = request.app.state.database
        try:
            with database.engine.connect() as conn:
                _guard(conn)  # read-only and time-bounded, like every request session
                conn.execute(text("SELECT 1"))
                current = MigrationContext.configure(conn).get_current_revision()
        except SQLAlchemyError:
            body = s.Health(
                status="unavailable",
                database="unavailable",
                schema_revision=None,
                expected_revision=expected,
                public=public,
            )
            return JSONResponse(status_code=503, content=body.model_dump(mode="json"))
        status = "ok" if current == expected else "schema_mismatch"
        body = s.Health(
            status=status,
            database="ok",
            schema_revision=current,
            expected_revision=expected,
            public=public,
        )
        return JSONResponse(
            status_code=200 if status == "ok" else 503, content=body.model_dump(mode="json")
        )

    @app.get(f"{api_prefix}/runs", response_model=s.RunPage)
    def list_runs(
        session: SessionDep,
        verdict: Verdict | None = None,
        status: RunStatus | None = None,
        suite_id: Annotated[str | None, Query(pattern=SLUG)] = None,
        config_sha256: Annotated[str | None, Query(pattern=SHA256)] = None,
        version: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
        started_from: AwareDatetime | None = None,
        started_to: AwareDatetime | None = None,
        sort: repo.RunSort = repo.RunSort.NEWEST,
        limit: Limit = 20,
        offset: Offset = 0,
    ) -> s.RunPage:
        if started_from is not None and started_to is not None and started_from > started_to:
            raise HTTPException(status_code=422, detail="started_from is after started_to")
        filters = repo.RunFilters(
            verdict=verdict.value if verdict else None,
            status=status.value if status else None,
            suite_id=suite_id,
            config_sha256=config_sha256,
            version=version,
            started_from=started_from,
            started_to=started_to,
        )
        return repo.list_runs(session, filters, sort, limit, offset)

    @app.get(f"{api_prefix}/runs/{{run_id}}", response_model=s.RunDetail)
    def get_run(run_id: RunIdPath, session: SessionDep) -> s.RunDetail:
        return repo.get_run(session, run_id) or _raise(not_found("run"))

    @app.get(f"{api_prefix}/runs/{{run_id}}/cases", response_model=s.RunCases)
    def get_run_cases(run_id: RunIdPath, session: SessionDep) -> s.RunCases:
        return repo.get_run_cases(session, run_id) or _raise(not_found("run"))

    @app.get(f"{api_prefix}/trials/{{trial_id}}", response_model=s.TrialDetail)
    def get_trial(trial_id: TrialIdPath, session: SessionDep) -> s.TrialDetail:
        return repo.get_trial(session, trial_id) or _raise(not_found("trial"))

    @app.get(f"{api_prefix}/trials/{{trial_id}}/trace", response_model=s.TrialTraces)
    def get_trial_trace(trial_id: TrialIdPath, session: SessionDep) -> s.TrialTraces:
        traces = repo.get_trial_traces(session, trial_id) or _raise(not_found("trial"))
        return scrub.scrub_traces(traces) if public else traces

    @app.get(f"{api_prefix}/trials/{{trial_id}}/assertions", response_model=s.TrialAssertions)
    def get_trial_assertions(trial_id: TrialIdPath, session: SessionDep) -> s.TrialAssertions:
        found = repo.get_trial_assertions(session, trial_id) or _raise(not_found("trial"))
        return scrub.scrub_assertions(found) if public else found

    @app.get(f"{api_prefix}/trials/{{trial_id}}/judge", response_model=s.TrialJudge)
    def get_trial_judge(trial_id: TrialIdPath, session: SessionDep) -> s.TrialJudge:
        found = repo.get_trial_judge(session, trial_id) or _raise(not_found("trial"))
        return scrub.scrub_judge(found) if public else found

    @app.get(f"{api_prefix}/versions", response_model=s.VersionPage)
    def list_versions(session: SessionDep, limit: Limit = 20, offset: Offset = 0) -> s.VersionPage:
        return repo.list_versions(session, limit, offset)

    @app.get(f"{api_prefix}/comparisons", response_model=s.ComparisonView)
    def compare(
        baseline: Annotated[str, Query(pattern=RUN_ID)],
        candidate: Annotated[str, Query(pattern=RUN_ID)],
        session: SessionDep,
    ) -> s.ComparisonView:
        a = repo.load_run_result(session, baseline) or _raise(not_found("baseline run"))
        b = repo.load_run_result(session, candidate) or _raise(not_found("candidate run"))
        try:
            comparison = compare_runs(
                a[0], b[0], label_a="baseline", label_b="candidate", cost_a=a[1], cost_b=b[1]
            )
        except ComparisonError as exc:  # fixed text: the runs cannot be compared honestly
            raise HTTPException(status_code=422, detail=f"not comparable: {exc}") from None
        return s.ComparisonView(
            baseline_run_id=baseline,
            candidate_run_id=candidate,
            comparison=comparison,
            cost_difference=repo.cost_difference(a[1], b[1]),
        )

    return app


def _raise(exc: HTTPException) -> Any:
    raise exc


__all__ = ["create_app"]
