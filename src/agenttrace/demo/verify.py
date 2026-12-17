"""Startup verification of the public demo database: what the connecting role can do, and what the
database holds. The public server refuses to start unless every check passes (fail closed).

`verify_role` asks PostgreSQL for the role's EFFECTIVE privileges (including inherited and PUBLIC
grants), so it does not matter how the role was created. `verify_data` checks the approved-data
invariants: exactly the allowlisted runs, with the allowlisted suite, verdict and source; no
unredacted provider thinking-block signature anywhere; the manifest recorded at seeding (the
allowlist fingerprint and every directory digest) equal to the current allowlist; the schema at
the Alembic head. Problems are reported as fixed codes and run ids only, never data.
"""

import json

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from agenttrace.db import models as m
from agenttrace.db.engine import Database
from agenttrace.demo.allowlist import REDACTION_MARKER, Allowlist
from agenttrace.persistence.store import expected_revision

WRITE_PRIVILEGES = ("INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
EXPECTED_TABLES = frozenset(m.Base.metadata.tables) | {"alembic_version"}
# JSONB columns that can carry provider content (signatures hide in message blocks).
SIGNATURE_COLUMNS = (
    ("spans", "input"),
    ("spans", "output"),
    ("spans", "attributes"),
    ("trials", "evidence"),
)


# `table` and `column` come from SIGNATURE_COLUMNS above, never from input.
_SIGNATURE_QUERY = (
    "SELECT count(*) FROM {table} WHERE jsonb_path_exists({column}, "
    "('$.**.signature ? (@.type() == \"string\" && !(@ like_regex \"^' || :marker || '\"))')"
    "::jsonpath)"
)
_MANIFEST_QUERY = (
    "SELECT shobj_description(d.oid, 'pg_database') FROM pg_database d "
    "WHERE d.datname = current_database()"
)


MAX_SHOWN = 8  # problems printed in a message


class PublicConfigError(RuntimeError):
    """The public demo must not start. `problems` are fixed codes, never data."""

    def __init__(self, problems: list[str]) -> None:
        shown = "; ".join(problems[:MAX_SHOWN])
        more = f"; and {len(problems) - MAX_SHOWN} more" if len(problems) > MAX_SHOWN else ""
        super().__init__(shown + more)
        self.problems = problems  # always the complete list


def verify_role(database: Database) -> list[str]:
    problems: list[str] = []
    with database.engine.connect() as conn:
        role = conn.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = current_user"
            )
        ).one()
        for name, flag in zip(
            ("superuser", "createdb", "createrole", "replication", "bypassrls"), role, strict=True
        ):
            if flag:
                problems.append(f"role_has_{name}")
        if conn.execute(
            text(
                "SELECT count(*) FROM pg_auth_members "
                "WHERE member = (SELECT oid FROM pg_roles WHERE rolname = current_user)"
            )
        ).scalar_one():
            problems.append("role_is_member_of_other_roles")
        for privilege in ("CREATE", "TEMPORARY"):
            if conn.execute(
                text("SELECT has_database_privilege(current_user, current_database(), :p)"),
                {"p": privilege},
            ).scalar_one():
                problems.append(f"database_{privilege.lower()}_privilege")
        for (schema,) in conn.execute(
            text(
                "SELECT nspname FROM pg_namespace "
                "WHERE nspname !~ '^pg_' AND nspname <> 'information_schema' "
                "AND has_schema_privilege(current_user, nspname, 'CREATE')"
            )
        ):
            problems.append(f"schema_create_privilege:{schema}")
        tables = conn.execute(
            text(
                "SELECT c.relname, c.relkind, has_table_privilege(current_user, c.oid, 'SELECT') "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
            )
        ).all()
        names = {name for name, _, _ in tables}
        if names != EXPECTED_TABLES:
            problems.append("unexpected_or_missing_tables")
        for name, _, can_select in tables:
            if not can_select:
                problems.append(f"no_select:{name}")
            for privilege in WRITE_PRIVILEGES:
                if conn.execute(
                    text("SELECT has_table_privilege(current_user, :t, :p)"),
                    {"t": f"public.{name}", "p": privilege},
                ).scalar_one():
                    problems.append(f"{privilege.lower()}_privilege:{name}")
        for (sequence,) in conn.execute(
            text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind = 'S' AND ("
                "has_sequence_privilege(current_user, c.oid, 'UPDATE') OR "
                "has_sequence_privilege(current_user, c.oid, 'USAGE'))"
            )
        ):
            problems.append(f"sequence_privilege:{sequence}")
        # The role-level defaults that make a client without the API's guard read-only too.
        if (
            conn.execute(
                text("SELECT current_setting('default_transaction_read_only')")
            ).scalar_one()
            != "on"
        ):
            problems.append("default_transaction_not_read_only")
        if conn.execute(text("SELECT current_setting('statement_timeout')")).scalar_one() in (
            "0",
            "0ms",
        ):
            problems.append("no_statement_timeout")
        limit = conn.execute(
            text("SELECT rolconnlimit FROM pg_roles WHERE rolname = current_user")
        ).scalar_one()
        if limit < 1:
            problems.append("no_connection_limit")
    return problems


def verify_data(database: Database, allowlist: Allowlist) -> list[str]:
    problems: list[str] = []
    with database.engine.connect() as conn:
        revision = conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
        if revision != expected_revision():
            problems.append("schema_not_at_head")
        runs = conn.execute(
            text("SELECT run_id, suite_id, verdict, source FROM evaluation_runs")
        ).all()
        approved = {r.run_id: r for r in allowlist.runs}
        found = {row.run_id for row in runs}
        for run_id in sorted(found - approved.keys()):
            problems.append(f"unexpected_run:{run_id}")
        for run_id in sorted(approved.keys() - found):
            problems.append(f"missing_run:{run_id}")
        for row in runs:
            entry = approved.get(row.run_id)
            if entry is None:
                continue
            if (row.suite_id, row.verdict) != (entry.suite_id, entry.verdict):
                problems.append(f"run_differs_from_allowlist:{row.run_id}")
            if row.source != "provider_run":
                problems.append(f"unexpected_source:{row.run_id}")
        for table, column in SIGNATURE_COLUMNS:
            unredacted = conn.execute(
                text(_SIGNATURE_QUERY.format(table=table, column=column)),
                {"marker": REDACTION_MARKER},
            ).scalar_one()
            if unredacted:
                problems.append(f"unredacted_signature:{table}.{column}")
        recorded = conn.execute(text(_MANIFEST_QUERY)).scalar()
        try:
            manifest = json.loads(recorded) if recorded else None
        except ValueError:
            manifest = None
        if manifest != allowlist.manifest():
            problems.append("seed_manifest_differs_from_allowlist")
    return problems


def verify_public_database(database: Database, allowlist: Allowlist) -> None:
    """Raise `PublicConfigError` unless the role AND the data are exactly what was approved."""
    try:
        problems = verify_role(database)  # first and alone: the data checks need a sane role
        if not problems:
            problems = verify_data(database, allowlist)
    except SQLAlchemyError as exc:
        raise PublicConfigError([f"database_unavailable:{type(exc).__name__}"]) from None
    if problems:
        raise PublicConfigError(problems)
