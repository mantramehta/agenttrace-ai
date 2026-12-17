"""M6.2 against a real PostgreSQL. Marker `postgres`; excluded by default.

Each test gets a fresh, empty, disposable database (the guarded `db` fixture of
test_db_migrations). The approved demo evidence is seeded into it with the real trusted seeder, and
the public API runs on it as a real SELECT-only role. Roles are cluster-wide, so every role these
tests create is dropped afterwards. The development database is never touched.
"""

import json
import secrets
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from persistence_fixtures import Spec, build_run
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_db_migrations import alembic, assert_disposable, db  # noqa: F401  (fixtures)

from agenttrace.api import create_app
from agenttrace.api import schemas as s
from agenttrace.db import Database, DatabaseSettings
from agenttrace.demo import server
from agenttrace.demo.allowlist import REDACTION_MARKER, Allowlist, load_allowlist
from agenttrace.demo.roles import CONNECTION_LIMIT, provision_readonly_role
from agenttrace.demo.seed import SeedRefused, seed_demo
from agenttrace.demo.verify import (
    PublicConfigError,
    verify_data,
    verify_public_database,
    verify_role,
)
from agenttrace.gate.evidence import load_evidence, tree_digest
from agenttrace.persistence import import_rows, map_run

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = load_allowlist(ROOT / "deploy" / "demo" / "evidence.toml")
BASELINE = "run-20261214t120914z-38028e82"
CANDIDATE = "run-20261217t025934z-a510c6f8"
PRIVATE_DEV_RUN = "run-20261211t045524z-34fb9224"  # a run in the development database, not approved


@dataclass
class RoleHandle:
    name: str
    password: SecretStr
    database: Database  # connected AS the SELECT-only role


def public_database(admin: Database, name: str, password: SecretStr) -> Database:
    return Database(admin.settings.model_copy(update={"user": name, "password": password}))


@contextmanager
def readonly_role(admin: Database) -> Iterator[RoleHandle]:
    name = f"agenttrace_tmp_ro_{uuid.uuid4().hex[:10]}"
    password = SecretStr(secrets.token_urlsafe(24))
    provision_readonly_role(admin.engine, role=name, password=password)
    public = public_database(admin, name, password)
    try:
        yield RoleHandle(name, password, public)
    finally:
        public.dispose()
        with admin.engine.begin() as conn:
            conn.exec_driver_sql(f'DROP OWNED BY "{name}"')  # its grants in this database
        with admin.engine.begin() as conn:
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{name}"')


def seed(admin: Database, allowlist: Allowlist = ALLOWLIST, root: Path = ROOT) -> list[str]:
    return seed_demo(allowlist=allowlist, root=root, database=admin)


def scalar(database: Database, sql: str, **params: Any) -> Any:
    with database.engine.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def table_count(database: Database) -> int:
    return scalar(
        database, "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'"
    )


@pytest.fixture
def seeded(db: Database) -> Iterator[Database]:  # noqa: F811
    seed(db)
    yield db


# --- seeding -----------------------------------------------------------------------------------


def test_seeding_imports_exactly_the_approved_runs_and_records_the_manifest(db: Database) -> None:  # noqa: F811
    assert seed(db) == [BASELINE, CANDIDATE]
    assert scalar(db, "SELECT count(*) FROM evaluation_runs") == 2
    verdicts = dict(
        db.engine.connect().execute(text("SELECT run_id, verdict FROM evaluation_runs")).all()
    )
    assert verdicts == {BASELINE: "PASS", CANDIDATE: "INCONCLUSIVE"}
    recorded = scalar(
        db,
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
        "WHERE datname = current_database()",
    )
    assert json.loads(recorded) == ALLOWLIST.manifest()  # the digests that were imported
    assert verify_data(db, ALLOWLIST) == []


def test_a_nonempty_database_is_refused(db: Database) -> None:  # noqa: F811
    seed(db)
    with pytest.raises(SeedRefused, match="already holds runs"):
        seed(db)  # initial seed only: no merge, no re-seed
    assert scalar(db, "SELECT count(*) FROM evaluation_runs") == 2


def test_a_database_with_other_tables_is_refused_before_anything_is_written(db: Database) -> None:  # noqa: F811
    with db.engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE somebody_elses_data (id int)")
    with pytest.raises(SeedRefused, match="not empty"):
        seed(db)
    assert table_count(db) == 1  # only their table: nothing was created or imported


def test_a_wrong_digest_writes_nothing(db: Database) -> None:  # noqa: F811
    wrong = Allowlist(
        schema_version=1,
        runs=(ALLOWLIST.runs[0].model_copy(update={"tree_sha256": "0" * 64}), ALLOWLIST.runs[1]),
    )
    with pytest.raises(SeedRefused, match="approved digest"):
        seed(db, wrong)
    assert table_count(db) == 0  # validation happens before the schema is even created


def test_unsanitized_evidence_writes_nothing_even_with_a_matching_allowlist(
    db: Database,  # noqa: F811
    tmp_path: Path,
) -> None:
    for run in ALLOWLIST.runs:
        shutil.copytree(ROOT / run.path, tmp_path / run.path)
    trial = next((tmp_path / ALLOWLIST.runs[1].path / "trials").glob("*.json"))
    trial.write_text(
        trial.read_text(encoding="utf-8").replace(REDACTION_MARKER, "CAQS-real-signature", 1),
        encoding="utf-8",
    )
    forged = Allowlist(
        schema_version=1,
        runs=(
            ALLOWLIST.runs[0],
            ALLOWLIST.runs[1].model_copy(
                update={"tree_sha256": tree_digest(tmp_path / ALLOWLIST.runs[1].path)[0]}
            ),
        ),
    )
    with pytest.raises(SeedRefused, match="unredacted provider signature"):
        seed(db, forged, tmp_path)
    assert table_count(db) == 0


# --- the SELECT-only role ----------------------------------------------------------------------


def test_the_provisioned_role_passes_the_full_public_verification(seeded: Database) -> None:
    with readonly_role(seeded) as role:
        assert verify_role(role.database) == []
        verify_public_database(role.database, ALLOWLIST)  # role AND data


WRITES = [
    "INSERT INTO agent_versions (config_sha256, version, model) VALUES ('{h}', 'v', 'm')",
    "UPDATE evaluation_runs SET verdict = 'PASS'",
    "DELETE FROM spans",
    "TRUNCATE trials CASCADE",
    "DROP TABLE spans",
    "CREATE TABLE scratch (id int)",
    "CREATE TEMP TABLE scratch (id int)",
    "CREATE SCHEMA scratch",
    "ALTER TABLE spans ADD COLUMN x int",
    "COMMENT ON DATABASE {d} IS 'x'",
    "CREATE ROLE intruder LOGIN",
    "ALTER ROLE {r} SUPERUSER",
    "COPY spans TO PROGRAM 'echo x'",
]


@pytest.mark.parametrize("statement", WRITES)
def test_the_public_role_cannot_write_even_with_the_read_only_guard_switched_off(
    seeded: Database, statement: str
) -> None:
    """A client that skips every application guard AND the role's read-only default still lacks the
    PRIVILEGE: the session is made read-write outside any transaction, as an attacker would."""
    with readonly_role(seeded) as role:
        quoted_db = seeded.engine.dialect.identifier_preparer.quote(seeded.settings.name)
        sql = statement.format(h="a" * 64, d=quoted_db, r=f'"{role.name}"')
        with role.database.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE")
            assert conn.exec_driver_sql("SHOW default_transaction_read_only").scalar() == "off"
            with pytest.raises(DBAPIError) as refused:
                conn.exec_driver_sql(sql)
            assert isinstance(refused.value.orig, psycopg.errors.InsufficientPrivilege), sql
        assert scalar(seeded, "SELECT count(*) FROM evaluation_runs") == 2  # nothing changed
        assert (
            scalar(
                seeded, "SELECT count(*) FROM information_schema.tables WHERE table_name='scratch'"
            )
            == 0
        )


def test_a_grant_by_the_public_role_is_a_no_op(seeded: Database) -> None:
    """PostgreSQL only WARNS when a non-owner has no grant option, and grants nothing."""
    with readonly_role(seeded) as role:
        with role.database.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("SET SESSION CHARACTERISTICS AS TRANSACTION READ WRITE")
            conn.exec_driver_sql("GRANT ALL ON spans TO PUBLIC")
            conn.exec_driver_sql(f'GRANT ALL ON spans TO "{role.name}"')
        public_grants = scalar(
            seeded,
            "SELECT count(*) FROM pg_class c, aclexplode(c.relacl) a "
            "WHERE c.relnamespace = 'public'::regnamespace AND a.grantee = 0",
        )
        assert public_grants == 0
        role.database.engine.dispose()  # the attack session changed its own settings
        assert verify_role(role.database) == []  # still SELECT only


def test_the_role_can_read_and_its_limits_are_set_on_the_role_itself(seeded: Database) -> None:
    with readonly_role(seeded) as role:
        assert scalar(role.database, "SELECT count(*) FROM evaluation_runs") == 2
        assert scalar(role.database, "SHOW statement_timeout") == "10s"
        assert scalar(role.database, "SHOW default_transaction_read_only") == "on"
        assert (
            scalar(role.database, "SELECT rolconnlimit FROM pg_roles WHERE rolname = current_user")
            == CONNECTION_LIMIT
        )
        role.database.engine.dispose()  # release the pool's connections: count only ours
        settings = role.database.settings
        url = (
            f"host={settings.host} port={settings.port} dbname={settings.name} "
            f"user={role.name} password={role.password.get_secret_value()}"
        )
        opened: list[psycopg.Connection[Any]] = []
        try:
            for _ in range(CONNECTION_LIMIT):
                opened.append(psycopg.connect(url, connect_timeout=5))
            with pytest.raises(psycopg.OperationalError, match="too many connections"):
                psycopg.connect(url, connect_timeout=5)  # the eleventh
        finally:
            for c in opened:
                c.close()
        with (
            role.database.engine.connect() as conn
        ):  # a runaway query is cancelled by the role's timeout
            conn.exec_driver_sql("SET statement_timeout = '100ms'")
            with pytest.raises(DBAPIError, match="statement timeout"):
                conn.exec_driver_sql("SELECT pg_sleep(2)")


@pytest.mark.parametrize(
    ("grant", "problem"),
    [
        ("GRANT INSERT ON evaluation_runs TO {r}", "insert_privilege:evaluation_runs"),
        ("GRANT UPDATE ON trials TO {r}", "update_privilege:trials"),
        ("GRANT DELETE ON spans TO {r}", "delete_privilege:spans"),
        ("GRANT TRUNCATE ON judge_results TO {r}", "truncate_privilege:judge_results"),
        ("GRANT CREATE ON SCHEMA public TO {r}", "schema_create_privilege:public"),
        ("GRANT TEMPORARY ON DATABASE {d} TO {r}", "database_temporary_privilege"),
        ("GRANT CREATE ON DATABASE {d} TO {r}", "database_create_privilege"),
        ("GRANT pg_read_all_data TO {r}", "role_is_member_of_other_roles"),
        ("ALTER ROLE {r} SUPERUSER", "role_has_superuser"),
        ("ALTER ROLE {r} CREATEDB", "role_has_createdb"),
        ("ALTER ROLE {r} CREATEROLE", "role_has_createrole"),
        ("ALTER ROLE {r} REPLICATION", "role_has_replication"),
        ("ALTER ROLE {r} RESET default_transaction_read_only", "default_transaction_not_read_only"),
        ("ALTER ROLE {r} RESET statement_timeout", "no_statement_timeout"),
        ("ALTER ROLE {r} CONNECTION LIMIT -1", "no_connection_limit"),
        ("REVOKE SELECT ON spans FROM {r}", "no_select:spans"),
    ],
)
def test_an_overprivileged_role_is_refused_at_startup(
    seeded: Database, grant: str, problem: str
) -> None:
    with readonly_role(seeded) as role:
        quoted_db = seeded.engine.dialect.identifier_preparer.quote(seeded.settings.name)
        with seeded.engine.begin() as conn:
            conn.exec_driver_sql(grant.format(r=f'"{role.name}"', d=quoted_db))
        assert problem in verify_role(role.database)
        with pytest.raises(PublicConfigError) as refused:
            verify_public_database(role.database, ALLOWLIST)
        assert problem in refused.value.problems


def test_a_missing_table_privilege_or_an_extra_table_is_refused(seeded: Database) -> None:
    with readonly_role(seeded) as role:
        with seeded.engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE extra_data (id int)")
            conn.exec_driver_sql(f'GRANT SELECT ON extra_data TO "{role.name}"')
        assert "unexpected_or_missing_tables" in verify_role(role.database)


def test_the_owner_role_is_not_a_valid_public_credential(seeded: Database) -> None:
    problems = verify_role(seeded)  # the seeding/owner role the tests connect with
    assert problems  # owner: can create, write and (here) is a superuser or owns every table
    with pytest.raises(PublicConfigError):
        verify_public_database(seeded, ALLOWLIST)


# --- approved-data invariants --------------------------------------------------------------------


def test_data_that_is_not_exactly_the_approved_set_is_refused(
    seeded: Database, tmp_path: Path
) -> None:
    with readonly_role(seeded) as role:
        verify_public_database(role.database, ALLOWLIST)
        extra = build_run(tmp_path, Spec(run_id="run-20261201t100000z-aaaa0001"))
        import_rows(seeded, map_run(load_evidence_safe(extra)))
        assert "unexpected_run:run-20261201t100000z-aaaa0001" in verify_data(
            role.database, ALLOWLIST
        )


def load_evidence_safe(directory: Path) -> Any:
    from agenttrace.persistence import read_run_directory, validate_run

    return validate_run(read_run_directory(directory))


@pytest.mark.parametrize(
    ("sql", "problem"),
    [
        (
            'UPDATE spans SET output = \'{"content": [{"provider_raw": '
            '{"signature": "CAQSreal"}}]}\' '
            "WHERE span_id = (SELECT span_id FROM spans LIMIT 1)",
            "unredacted_signature:spans.output",
        ),
        (
            'UPDATE trials SET evidence = \'{"agent": {"signature": "CAQSreal"}}\' '
            f"WHERE run_id = '{BASELINE}'",
            "unredacted_signature:trials.evidence",
        ),
        (
            f"UPDATE evaluation_runs SET verdict = 'PASS' WHERE run_id = '{CANDIDATE}'",
            f"run_differs_from_allowlist:{CANDIDATE}",
        ),
        (f"DELETE FROM evaluation_runs WHERE run_id = '{CANDIDATE}'", f"missing_run:{CANDIDATE}"),
        (
            "COMMENT ON DATABASE {d} IS '{\"tampered\": true}'",
            "seed_manifest_differs_from_allowlist",
        ),
        ("COMMENT ON DATABASE {d} IS NULL", "seed_manifest_differs_from_allowlist"),
    ],
)
def test_tampered_demo_data_is_refused_at_startup(seeded: Database, sql: str, problem: str) -> None:
    with readonly_role(seeded) as role:
        quoted_db = seeded.engine.dialect.identifier_preparer.quote(seeded.settings.name)
        with seeded.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(sql.replace("{d}", quoted_db))
        assert problem in verify_data(role.database, ALLOWLIST)
        with pytest.raises(PublicConfigError):
            verify_public_database(role.database, ALLOWLIST)


def test_a_database_holding_the_unsanitized_original_cannot_become_the_public_database(
    db: Database,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The private original shares the baseline's run id but holds a real provider signature."""
    alembic_head(db)
    shutil.copytree(ROOT / ALLOWLIST.runs[0].path, tmp_path / "private")
    trial = next((tmp_path / "private" / "trials").glob("*.json"))
    trial.write_text(
        trial.read_text(encoding="utf-8").replace(REDACTION_MARKER, "CAQS-real-signature"),
        encoding="utf-8",
    )
    import_rows(
        db, map_run(load_evidence(tmp_path / "private").run)
    )  # imported with the existing importer
    problems = verify_data(db, ALLOWLIST)
    assert {"unredacted_signature:spans.input", "unredacted_signature:trials.evidence"} <= set(
        problems
    )
    assert (
        "seed_manifest_differs_from_allowlist" in problems
        and f"missing_run:{CANDIDATE}" in problems
    )


def alembic_head(database: Database) -> None:
    from alembic import command

    alembic(database, command.upgrade, "head")


# --- the public API on the seeded database --------------------------------------------------------


@contextmanager
def public_client(seeded: Database, tmp_path: Path) -> Iterator[tuple[TestClient, TestClient]]:
    """(public app as the SELECT-only role, ordinary local app on the same data)."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(
        "<!doctype html><title>AgentTrace AI</title>", encoding="utf-8"
    )
    with readonly_role(seeded) as role:
        config = server.PublicSettings(
            allowlist=ALLOWLIST, static_dir=site, max_concurrency=4, host="127.0.0.1", port=8080
        )
        app = server.create_public_app(config, role.database)  # verifies role and data first
        with TestClient(app) as public, TestClient(create_app(role.database)) as local:
            yield public, local


def trial_ids(client: TestClient, prefix: str) -> list[int]:
    ids: list[int] = []
    for run in client.get(f"{prefix}/runs?limit=100").json()["items"]:
        for case in client.get(f"{prefix}/runs/{run['run_id']}/cases").json()["cases"]:
            ids += [t["trial_id"] for t in case["trials"]]
    return ids


def test_only_the_approved_runs_are_reachable(seeded: Database, tmp_path: Path) -> None:
    with public_client(seeded, tmp_path) as (public, _):
        listing = public.get("/api/runs").json()
        assert listing["total"] == 2 and {r["run_id"] for r in listing["items"]} == {
            BASELINE,
            CANDIDATE,
        }
        for run_id in (BASELINE, CANDIDATE):
            assert public.get(f"/api/runs/{run_id}").status_code == 200
        for unknown in (
            PRIVATE_DEV_RUN,
            "run-20300101t000000z-deadbeef",
            "run-20261211t033927z-c38fd461",
        ):
            assert public.get(f"/api/runs/{unknown}").status_code == 404, unknown
            assert public.get(f"/api/runs/{unknown}/cases").status_code == 404, unknown
        assert public.get("/api/trials/999999").status_code == 404
        assert (
            public.get(
                f"/api/comparisons?baseline={BASELINE}&candidate={PRIVATE_DEV_RUN}"
            ).status_code
            == 404
        )
        assert public.get("/api/versions").json()["total"] == 1  # both runs share one agent version
        assert public.get("/api/health").json() == {
            **public.get("/api/health").json(), "status": "ok", "public": True,
        }  # fmt: skip


def test_the_demo_runs_keep_their_recorded_outcomes(seeded: Database, tmp_path: Path) -> None:
    with public_client(seeded, tmp_path) as (public, _):
        baseline = public.get(f"/api/runs/{BASELINE}").json()
        candidate = public.get(f"/api/runs/{CANDIDATE}").json()
        assert (baseline["verdict"], candidate["verdict"]) == ("PASS", "INCONCLUSIVE")
        assert candidate["trials"] == {
            "planned": 1, "recorded": 1, "passed": 0, "failed": 0, "inconclusive": 0, "errored": 1,
        }  # fmt: skip
        assert candidate["critical_violations"] == 0 and baseline["trials"]["passed"] == 1
        (trial,) = candidate["trial_list"]
        assertions = public.get(f"/api/trials/{trial['trial_id']}/assertions").json()["assertions"]
        outcomes = {a["assertion_id"]: a["outcome"] for a in assertions}
        assert (
            outcomes.pop("groundedness") == "error"
            and set(outcomes.values()) == {"passed"}
            and len(outcomes) == 14
        )
        assert sum(a["critical"] and a["outcome"] == "passed" for a in assertions) == 3
        judge = public.get(f"/api/trials/{trial['trial_id']}/judge").json()
        (result,) = judge["results"]
        assert (result["status"], result["verdict"]) == ("invalid_response", None)
        assert result["problems"] == ["claim 4 does not occur in the answer"]
        assert "does count toward the trial outcome" in judge["note"]
        comparison = public.get(
            f"/api/comparisons?baseline={BASELINE}&candidate={CANDIDATE}"
        ).json()
        assert comparison["comparison"]["regression_observed"] is False  # observed counts only


FORBIDDEN_SUBSTRINGS = (
    "api.anthropic.com",
    "msg_01",
    "req_01",
    "CAQS",
    "server.address",
    "gen_ai.response.id",
)
FORBIDDEN_KEYS = {
    "request_id",
    "response_id",
    "gen_ai.response.id",
    "agenttrace.llm.request_id",
    "server.address",
}


def walk(value: Any, path: str = "") -> Iterator[tuple[str, str, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield path, key, item
            yield from walk(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from walk(item, path)


def test_every_endpoint_of_every_trial_is_redacted_server_side(
    seeded: Database, tmp_path: Path
) -> None:
    with public_client(seeded, tmp_path) as (public, local):
        ids = trial_ids(public, "/api")
        assert len(ids) == 2
        raw_total = 0
        for trial_id in ids:
            for endpoint in ("", "/trace", "/assertions", "/judge"):
                body = public.get(f"/api/trials/{trial_id}{endpoint}")
                assert body.status_code == 200, endpoint
                for needle in FORBIDDEN_SUBSTRINGS:
                    assert needle not in body.text, (endpoint, needle)
                for path, key, value in walk(body.json()):
                    if (
                        key in FORBIDDEN_KEYS
                    ):  # dropped, or kept as a null field for shape compatibility
                        assert value is None, (endpoint, key)
                    if key in ("provider_raw", "signature"):
                        assert value in (None, "[removed in the public demo: provider-opaque data]")
                    if key == "message" and path.endswith(".error"):
                        assert value == "[message withheld in the public demo]"  # error text only
                # the same endpoint through the ordinary local app still carries the raw fields,
                # so the sweep above proves the scrub did something (and local mode is unchanged)
                raw = local.get(f"/trials/{trial_id}{endpoint}").text
                raw_total += sum(
                    raw.count(n)
                    for n in ("msg_01", "req_01", "server.address", "REDACTED-FOR-PUBLICATION")
                )
        assert raw_total > 0


def test_redaction_keeps_the_demo_useful_and_the_response_shapes_unchanged(
    seeded: Database, tmp_path: Path
) -> None:
    with public_client(seeded, tmp_path) as (public, local):
        for trial_id in trial_ids(public, "/api"):
            shown = public.get(f"/api/trials/{trial_id}/trace").json()
            full = local.get(f"/trials/{trial_id}/trace").json()
            s.TrialTraces.model_validate(shown)  # still the published schema
            assert shown.keys() == full.keys() and shown["agent"].keys() == full["agent"].keys()
            assert [sp["span_id"] for sp in shown["agent"]["spans"]] == [
                sp["span_id"] for sp in full["agent"]["spans"]
            ]
            llm = next(sp for sp in shown["agent"]["spans"] if sp["kind"] == "llm")
            assert (
                "ShopDesk" in llm["input"]["system"]
                and llm["input"]["messages"][0]["role"] == "user"
            )
            assert any(b.get("type") == "tool_call" for b in llm["output"]["content"])
            assert llm["attributes"]["gen_ai.usage.input_tokens"] > 0  # tokens and timings stay
            judge = public.get(f"/api/trials/{trial_id}/judge").json()
            assert (
                judge["results"][0]["response_id"] is None
                and judge["results"][0]["template_version"]
            )
            assert (
                public.get(f"/api/trials/{trial_id}/assertions").json().keys()
                == local.get(f"/trials/{trial_id}/assertions").json().keys()
            )


def test_the_public_app_refuses_to_start_on_an_unverified_database(
    seeded: Database, tmp_path: Path
) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("x", encoding="utf-8")
    config = server.PublicSettings(
        allowlist=ALLOWLIST, static_dir=site, max_concurrency=4, host="h", port=1
    )
    with pytest.raises(PublicConfigError):
        server.create_public_app(config, seeded)  # the owner role: refused


def test_main_serves_only_with_the_read_only_role(seeded: Database, tmp_path: Path) -> None:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("x", encoding="utf-8")
    base = seeded.settings
    env = {
        "AGENTTRACE_PUBLIC": "1",
        "AGENTTRACE_PUBLIC_ALLOW_PLAINTEXT_DB": "1",  # the CI database has no TLS
        "AGENTTRACE_PUBLIC_ALLOWLIST": str(ROOT / "deploy" / "demo" / "evidence.toml"),
        "AGENTTRACE_PUBLIC_STATIC_DIR": str(site),
        "AGENTTRACE_DB_HOST": base.host,
        "AGENTTRACE_DB_PORT": str(base.port),
        "AGENTTRACE_DB_NAME": base.name,
    }
    started: list[Any] = []

    def run(app: Any, **kwargs: Any) -> None:
        started.append(kwargs)

    owner = {
        **env,
        "AGENTTRACE_DB_USER": base.user,
        "AGENTTRACE_DB_PASSWORD": base.password.get_secret_value(),
    }
    assert server.main([], environ=owner, run=run) == 2 and started == []  # refused, never served
    with readonly_role(seeded) as role:
        ro = {
            **env,
            "AGENTTRACE_DB_USER": role.name,
            "AGENTTRACE_DB_PASSWORD": role.password.get_secret_value(),
        }
        assert server.main([], environ=ro, run=run) == 0
    assert len(started) == 1 and started[0]["server_header"] is False


def test_the_disposable_database_guard_still_protects_the_development_database(
    db: Database,  # noqa: F811
) -> None:
    assert_disposable(db.settings.name, DatabaseSettings.from_env().name)
