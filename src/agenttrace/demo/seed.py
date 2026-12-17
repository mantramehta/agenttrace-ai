"""Trusted, one-off seeding of the public demo database.

    AGENTTRACE_DB_*   (the OWNER / seeding role of the demo database; never the public API's role)
    AGENTTRACE_DEMO_RO_USER / AGENTTRACE_DEMO_RO_PASSWORD   (the SELECT-only role to create)

    uv run python -m agenttrace.demo.seed --allowlist deploy/demo/evidence.toml --root .

Order (nothing is written before every check has passed):
  1. load the allowlist; for EVERY approved directory: safe path (no symlink, inside --root, under
     evidence/), the exact SHA-256 tree digest, the full persistence validation, the allowlisted
     run id / suite / verdict, and no unredacted provider thinking-block signature;
  2. the target database must be EMPTY (no tables), or already at the Alembic head with no runs.
     A database that holds anything else is refused: this is an initial seed, not a merge;
  3. migrate, import each run with the existing importer, record the manifest (allowlist
     fingerprint and every directory digest) as the database comment;
  4. verify the data; create the read-only role; reconnect AS that role and run the complete
     public verification (privileges and data).
`runs/` is never read: paths outside `evidence/` are refused by the allowlist itself. Messages are
fixed text, run ids and codes; never evidence values or credentials. If a step after the first
import fails, the database is partly seeded: drop it and start over (nothing is ever deleted here).
"""

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from agenttrace.db import migrations
from agenttrace.db.config import DatabaseConfigurationError, DatabaseSettings
from agenttrace.db.engine import Database
from agenttrace.demo.allowlist import (
    REDACTION_MARKER,
    AllowedRun,
    Allowlist,
    AllowlistError,
    load_allowlist,
)
from agenttrace.demo.roles import RoleError, provision_readonly_role
from agenttrace.demo.verify import PublicConfigError, verify_data, verify_public_database
from agenttrace.gate.evidence import Evidence, load_evidence
from agenttrace.gate.pr_config import UnsafePath, check_tree
from agenttrace.persistence import ImportError_, ImportRejected, import_rows, map_run
from agenttrace.persistence.store import expected_revision


class SeedRefused(RuntimeError):
    """The seed was refused before or while writing. Fixed text, run ids and codes only."""


def unredacted_signatures(directory: Path) -> int:
    """Provider thinking-block signatures that are not the documented redaction marker."""
    count = 0

    def walk(value: Any) -> None:
        nonlocal count
        if isinstance(value, dict):
            for key, item in value.items():
                if (
                    key == "signature"
                    and isinstance(item, str)
                    and not item.startswith(REDACTION_MARKER)
                ):
                    count += 1
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    for path in sorted(directory.rglob("*.json")):
        walk(json.loads(path.read_text(encoding="utf-8")))
    return count


def validate_approved(root: Path, entry: AllowedRun) -> Evidence:
    """Every check for one approved directory. Raises `SeedRefused`; writes nothing."""
    try:
        directory = check_tree(root, entry.path, directory=True)
        evidence = load_evidence(directory)
    except UnsafePath:
        raise SeedRefused(
            f"{entry.run_id}: the directory is missing, unsafe or outside evidence/"
        ) from None
    except ImportRejected as exc:
        raise SeedRefused(f"{entry.run_id}: the evidence failed validation ({exc})") from None
    if evidence.tree_sha256 != entry.tree_sha256:
        raise SeedRefused(f"{entry.run_id}: the directory does not match its approved digest")
    result = evidence.run.result
    if (result.run_id, result.suite_id, result.verdict.value) != (
        entry.run_id,
        entry.suite_id,
        entry.verdict,
    ):
        raise SeedRefused(f"{entry.run_id}: the run differs from its allowlist entry")
    if unredacted_signatures(directory):
        raise SeedRefused(f"{entry.run_id}: the evidence holds an unredacted provider signature")
    return evidence


def _migrate(database: Database) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(migrations.__file__).parent))
    config.attributes["configure_logger"] = False
    with database.engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "head")


def _require_empty(database: Database) -> bool:
    """True when the schema must be created; `SeedRefused` if the database is not empty."""
    with database.engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
                )
            )
        }
        if not tables:
            return True
        if "evaluation_runs" not in tables or "alembic_version" not in tables:
            raise SeedRefused("the database is not empty: refusing to seed over other tables")
        if (
            conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
            != expected_revision()
        ):
            raise SeedRefused("the database schema is not at the current head: refusing to seed")
        if conn.execute(text("SELECT count(*) FROM evaluation_runs")).scalar_one():
            raise SeedRefused(
                "the database already holds runs: refusing to seed (initial seed only)"
            )
    return False


def _record_manifest(database: Database, allowlist: Allowlist) -> None:
    quoted = database.engine.dialect.identifier_preparer.quote(database.settings.name)
    manifest = json.dumps(allowlist.manifest(), sort_keys=True, separators=(",", ":"))
    with database.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql(
            f"COMMENT ON DATABASE {quoted} IS '{manifest.replace(chr(39), chr(39) * 2)}'"
        )


def seed_demo(
    *,
    allowlist: Allowlist,
    root: Path,
    database: Database,
    readonly_role: str | None = None,
    readonly_password: SecretStr | None = None,
) -> list[str]:
    """Validate everything, then seed. Returns the imported run ids."""
    approved = [
        (entry, validate_approved(root, entry)) for entry in allowlist.runs
    ]  # nothing written yet
    if _require_empty(database):
        _migrate(database)
    for entry, evidence in approved:
        try:
            import_rows(database, map_run(evidence.run))
        except ImportError_ as exc:
            raise SeedRefused(
                f"{entry.run_id}: the import was refused ({exc}); recreate the database"
            ) from None
    _record_manifest(database, allowlist)
    if verify_data(database, allowlist):
        raise SeedRefused("the seeded data failed verification; recreate the database")
    if readonly_role is not None:
        if readonly_password is None:
            raise SeedRefused("a read-only role needs AGENTTRACE_DEMO_RO_PASSWORD")
        provision_readonly_role(database.engine, role=readonly_role, password=readonly_password)
        public = Database(
            database.settings.model_copy(
                update={"user": readonly_role, "password": readonly_password}
            )
        )
        try:
            verify_public_database(public, allowlist)
        finally:
            public.dispose()
    return [entry.run_id for entry, _ in approved]


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(prog="python -m agenttrace.demo.seed")
    parser.add_argument("--allowlist", type=Path, required=True)
    parser.add_argument(
        "--root", type=Path, required=True, help="the repository root holding evidence/"
    )
    args = parser.parse_args(argv)
    try:
        allowlist = load_allowlist(args.allowlist)
        settings = DatabaseSettings.from_env(env)
    except (AllowlistError, DatabaseConfigurationError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    role = env.get("AGENTTRACE_DEMO_RO_USER") or None
    password = (
        SecretStr(env["AGENTTRACE_DEMO_RO_PASSWORD"])
        if env.get("AGENTTRACE_DEMO_RO_PASSWORD")
        else None
    )
    database = Database(settings)
    try:
        run_ids = seed_demo(
            allowlist=allowlist, root=args.root, database=database,
            readonly_role=role, readonly_password=password,
        )  # fmt: skip
    except (SeedRefused, RoleError, PublicConfigError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:  # never show driver text: it can name hosts and users
        print(
            f"refused: database error ({type(exc).__name__}); nothing was verified", file=sys.stderr
        )
        return 1
    finally:
        database.dispose()
    print(f"seeded {len(run_ids)} approved run(s): {', '.join(run_ids)}")
    if role:
        print(f"read-only role {role}: created and verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
