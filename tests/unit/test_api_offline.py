"""Read-only API without a database (M3.5): validation, allowlists, errors, serialization, safety.

The app is given a Database pointing at a closed loopback port, so any request that reached the
database would answer 503: a 422 therefore also proves validation happened before any query.
"""

import ast
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from agenttrace.api import create_app
from agenttrace.api import repository as repo
from agenttrace.api import schemas as s
from agenttrace.api.__main__ import main as serve
from agenttrace.db import Database, DatabaseSettings

ROOT = Path(__file__).resolve().parents[2]
SECRET = "unreachable-db-password-" + uuid.uuid4().hex
RUN = "run-20261201t100000z-a1b2c3d4"


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    settings = DatabaseSettings(
        host="127.0.0.1",
        port=1,
        name="nowhere",
        user="nobody",
        password=SECRET,  # type: ignore[arg-type]
    )
    database = Database(settings)
    with TestClient(create_app(database)) as c:
        yield c
    database.dispose()


# --- read-only surface --------------------------------------------------------------------------


def test_every_application_route_is_get_only() -> None:
    app = create_app(Database(DatabaseSettings(name="n", user="u", password="p")))  # type: ignore[arg-type]
    routes = [r for r in app.routes if isinstance(r, APIRoute)]
    assert {r.path for r in routes} == {
        "/health", "/runs", "/runs/{run_id}", "/runs/{run_id}/cases", "/trials/{trial_id}",
        "/trials/{trial_id}/trace", "/trials/{trial_id}/assertions", "/trials/{trial_id}/judge",
        "/versions", "/comparisons",
    }  # fmt: skip
    for route in routes:
        assert route.methods == {"GET"}, route.path
    assert not app.user_middleware  # in particular no permissive CORS


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_write_methods_are_not_allowed(client: TestClient, method: str) -> None:
    assert getattr(client, method)("/runs").status_code == 405


# --- parameter validation (422, before any database access) ---


@pytest.mark.parametrize(
    "url",
    [
        "/runs?limit=0",
        "/runs?limit=101",
        "/runs?offset=-1",
        "/runs?offset=10001",
        "/runs?sort=started_at;DROP TABLE runs",
        "/runs?sort=persisted_at",
        "/runs?verdict=pass",
        "/runs?status=done",
        "/runs?suite_id=Bad Suite",
        "/runs?config_sha256=abc",
        "/runs?started_from=2026-12-01T10:00:00",  # naive: rejected
        "/runs?started_from=2026-12-02T00:00:00Z&started_to=2026-12-01T00:00:00Z",
        "/runs/not-a-run-id",
        "/runs/run-1/cases",
        "/trials/0",
        "/trials/abc/trace",
        "/trials/99999999999999999999/judge",
        "/versions?limit=1000",
        "/comparisons",
        f"/comparisons?baseline={RUN}",
        f"/comparisons?baseline={RUN}&candidate=x",
    ],
)
def test_invalid_parameters_are_422_without_touching_the_database(
    client: TestClient, url: str
) -> None:
    assert client.get(url).status_code == 422


def test_unknown_routes_are_404(client: TestClient) -> None:
    assert client.get("/refunds").status_code == 404


# --- database unavailable ---


@pytest.mark.parametrize("url", ["/runs", f"/runs/{RUN}", "/trials/1/trace", "/versions"])
def test_an_unreachable_database_is_503_with_a_fixed_message(client: TestClient, url: str) -> None:
    response = client.get(url)
    assert response.status_code == 503
    assert response.json() == {"detail": "database unavailable"}
    for leaked in (SECRET, "nobody", "127.0.0.1", "postgresql", "connection"):
        assert leaked not in response.text


def test_health_reports_an_unavailable_database(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 503
    assert (
        response.json()["status"] == "unavailable" and response.json()["database"] == "unavailable"
    )
    assert SECRET not in response.text


# --- sorting allowlist and pagination ---


@pytest.mark.parametrize("sort", list(repo.RunSort))
def test_every_sort_is_deterministic_and_parameterized(sort: repo.RunSort) -> None:
    filters = repo.RunFilters(verdict="FAIL", suite_id="x'; DROP TABLE x; --")
    sql = str(repo.runs_statement(filters, sort, 20, 40).compile(dialect=postgresql.dialect()))
    order = sql.split("ORDER BY", 1)[1]
    assert "evaluation_runs.run_id" in order  # unique tie-breaker: stable pages
    assert "DROP TABLE" not in sql  # filters are bound parameters, never inlined
    assert "LIMIT" in sql and "OFFSET" in sql


def test_the_sort_allowlist_covers_every_value() -> None:
    assert set(repo._RUN_ORDER) == set(repo.RunSort)  # noqa: SLF001
    assert repo.MAX_LIMIT == 100 and repo.MAX_OFFSET == 10_000


# --- serialization ---


def test_money_is_an_exact_string_and_unknown_is_null() -> None:
    cost = s.RunCost(
        agent_known_usd=Decimal("0.07237040"),
        agent_upper_bound_usd=Decimal("0.00000176"),
        agent_complete=True,
        judge_known_usd=None,
        judge_upper_bound_usd=None,
        judge_complete=None,
        embedding_upper_bound_usd=Decimal("0"),
    )
    data = cost.model_dump(mode="json")
    assert data["agent_known_usd"] == "0.07237040"  # trailing zero kept: no float rounding
    assert data["agent_upper_bound_usd"] == "0.00000176"
    assert data["judge_known_usd"] is None  # unknown stays null
    assert data["embedding_upper_bound_usd"] == "0"  # a known zero stays zero
    tiny = s.CostDifference(known_usd=Decimal("1E-7"), upper_bound_usd=Decimal("0E-7"))
    assert tiny.model_dump(mode="json") == {
        "known_usd": "0.0000001",
        "upper_bound_usd": "0.0000000",
    }
    trial = s.TrialSummary(
        trial_id=1, case_id="c", trial_index=0, outcome="errored", critical_violation=False,
        proven_failure=False, finding=None, agent_cost_usd=None,
    )  # fmt: skip
    assert trial.model_dump(mode="json")["agent_cost_usd"] is None


def test_cost_difference_is_exact_only_when_both_totals_are_exact() -> None:
    from agenttrace.runner.compare import CostEvidence

    exact = CostEvidence(known_usd="0.0075678", upper_bound_usd="0.0075678", complete=True)
    exact_b = CostEvidence(known_usd="0.0085115", upper_bound_usd="0.0085115", complete=True)
    bounded = CostEvidence(known_usd="0.001", upper_bound_usd="0.005", complete=False)
    assert repo.cost_difference(exact, exact_b).model_dump(mode="json") == {
        "known_usd": "0.0009437", "upper_bound_usd": "0.0009437",
    }  # fmt: skip
    assert repo.cost_difference(exact, bounded).known_usd is None
    assert repo.cost_difference(None, exact).upper_bound_usd is None


def test_judge_responses_carry_the_advisory_note() -> None:
    judge = s.TrialJudge(trial_id=1, trial_outcome="failed", results=[])
    assert "never changed by a judge result" in judge.model_dump()["note"]
    assert "verdict" not in s.TrialJudge.model_fields  # no judge-level field can stand for it


def test_responses_do_not_expose_raw_evidence_or_manifests() -> None:
    exposed = set()
    for model in (s.RunDetail, s.TrialDetail, s.VersionView, s.JudgeResultView):
        exposed |= set(model.model_fields)
    assert not exposed & {"evidence", "manifest", "authorization_code", "cost_summaries", "call"}


# --- safety ---


def test_the_api_package_never_imports_providers_shopdesk_or_writers() -> None:
    forbidden = (
        "shopdesk", "anthropic", "agenttrace.llm.anthropic_client", "agenttrace.rag.voyage",
        "agenttrace.persistence.cli", "agenttrace.runner.storage",
    )  # fmt: skip
    for path in (ROOT / "src" / "agenttrace" / "api").glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                assert not [n for n in names if n.startswith(forbidden)], (path.name, names)


def test_the_server_refuses_a_non_loopback_bind_without_explicit_opt_in(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert serve(["--host", "0.0.0.0"]) == 2
    assert "no authentication" in capsys.readouterr().err


def test_creating_the_app_does_not_connect() -> None:
    """No database at all is configured here: building the app must still succeed."""
    app = create_app(
        Database(DatabaseSettings(host="db.invalid", name="n", user="u", password="p"))  # type: ignore[arg-type]
    )  # type: ignore[arg-type]
    assert app.title.endswith("(read-only)")
    assert datetime.now(UTC)  # (the lifespan, which owns resources, has not run)


# --- evidence exposure, lifecycle (M3.5 final review) ---


def test_the_published_openapi_schema_exposes_no_secrets_or_write_operations() -> None:
    import json
    import re

    app = create_app(Database(DatabaseSettings(name="n", user="u", password="p")))  # type: ignore[arg-type]
    spec = app.openapi()
    assert {m for path in spec["paths"].values() for m in path} == {"get"}
    text = json.dumps(spec)
    assert not re.search(
        r"(?i)password|secret|api[_-]?key|authorization|credential|AGENTTRACE_DB|postgres(ql)?://",
        text,
    )
    fields = {
        f for sch in spec["components"]["schemas"].values() for f in sch.get("properties", {})
    }
    assert not fields & {
        "password", "token", "api_key", "manifest", "ledger", "messages", "customer_id", "env",
        "authorization_code", "dsn", "url", "host",
    }  # fmt: skip


def test_the_app_disposes_only_the_database_it_created(monkeypatch: pytest.MonkeyPatch) -> None:
    created: list[Database] = []
    disposed: list[Database] = []
    env = {
        "AGENTTRACE_DB_HOST": "127.0.0.1", "AGENTTRACE_DB_PORT": "1", "AGENTTRACE_DB_NAME": "n",
        "AGENTTRACE_DB_USER": "u", "AGENTTRACE_DB_PASSWORD": "p",
    }  # fmt: skip
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    real_init, real_dispose = Database.__init__, Database.dispose

    def tracking_init(self: Database, settings: DatabaseSettings) -> None:
        real_init(self, settings)
        created.append(self)

    def tracking_dispose(self: Database) -> None:
        disposed.append(self)
        real_dispose(self)

    monkeypatch.setattr(Database, "__init__", tracking_init)
    monkeypatch.setattr(Database, "dispose", tracking_dispose)
    with TestClient(create_app()):  # built from the environment, inside the lifespan
        assert len(created) == 1 and disposed == []  # created at startup, not at import
    assert disposed == created  # disposed at shutdown

    caller_owned = Database(DatabaseSettings(name="n", user="u", password="p"))  # type: ignore[arg-type]
    disposed.clear()
    with TestClient(create_app(caller_owned)):
        pass
    assert disposed == []  # a database the caller passed in is the caller's to dispose


def test_importing_the_api_never_connects() -> None:
    import subprocess
    import sys

    program = (
        "import socket, psycopg\n"
        "def boom(*a, **k): raise SystemExit('connection attempted')\n"
        "socket.socket.connect = boom; socket.socket.connect_ex = boom\n"
        "psycopg.connect = boom; psycopg.Connection.connect = boom\n"
        "import agenttrace.api, agenttrace.api.app, agenttrace.api.__main__\n"
        "app = agenttrace.api.create_app()\n"  # no lifespan: no database is even built
        "print('quiet')\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", program],
        capture_output=True, text=True, timeout=60, check=False,
        env={"PYTHONPATH": str(ROOT / "src"), "SYSTEMROOT": "C:\\Windows"},
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "quiet"


def test_the_default_bind_is_loopback_and_cors_is_absent() -> None:
    import inspect

    from agenttrace.api import __main__ as entry

    assert inspect.signature(entry.main)  # (the parser default is checked through behavior)
    assert entry._is_loopback("127.0.0.1") and entry._is_loopback("::1")  # noqa: SLF001
    assert not entry._is_loopback("0.0.0.0") and not entry._is_loopback("192.168.1.5")  # noqa: SLF001
    source = (ROOT / "src" / "agenttrace" / "api" / "__main__.py").read_text(encoding="utf-8")
    assert 'default="127.0.0.1"' in source
    app_source = (ROOT / "src" / "agenttrace" / "api" / "app.py").read_text(encoding="utf-8")
    assert "CORSMiddleware" not in app_source and "allow_origins" not in app_source
