"""Import ONE saved run directory into PostgreSQL.

    uv run --env-file .env python -m agenttrace.persistence.cli runs/live/<run_id>
    uv run python -m agenttrace.persistence.cli runs/live/<run_id> --validate-only

Reads the JSON files (never writes, moves or rewrites them), validates them completely, then
imports the run in a single transaction. No agent, provider, embedding or judge call is ever
made. Messages carry no evidence values, credentials or driver error text.

Exit codes:
  0  imported, or already present with identical content (no-op)
  1  rejected: missing, malformed, contradictory or conflicting evidence (nothing imported)
  2  configuration or infrastructure: database settings, connection, wrong schema revision
     (nothing imported; fix and re-run, the JSON evidence is unchanged)
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TextIO

from agenttrace.db.config import DatabaseConfigurationError, DatabaseSettings
from agenttrace.db.engine import Database
from agenttrace.persistence.artifacts import read_run_directory
from agenttrace.persistence.errors import ImportDatabaseError, ImportRejected
from agenttrace.persistence.mapping import map_run
from agenttrace.persistence.store import ImportStatus, import_rows
from agenttrace.persistence.validate import validate_run


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agenttrace.persistence.cli",
        description="Import one saved run directory into PostgreSQL (no provider calls).",
    )
    parser.add_argument("run_dir", type=Path, help="a saved run directory, e.g. runs/live/<id>")
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="validate and map the evidence without connecting to the database",
    )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    args = _parser().parse_args(argv)
    try:
        rows = map_run(validate_run(read_run_directory(args.run_dir)))
    except ImportRejected as exc:
        print(f"rejected: {exc}", file=err)
        return 1
    summary = ", ".join(f"{n} {k}" for k, n in rows.counts().items())
    if args.validate_only:
        print(f"valid: {rows.run_id} ({summary}); nothing was written", file=out)
        return 0
    try:
        settings = DatabaseSettings.from_env(environ)
    except DatabaseConfigurationError as exc:
        print(f"failed: configuration error: {exc}", file=err)
        return 2
    database = Database(settings)
    try:
        outcome = import_rows(database, rows)
    except ImportRejected as exc:  # includes ImportConflict
        print(f"rejected: {exc}", file=err)
        return 1
    except ImportDatabaseError as exc:  # includes SchemaNotCurrent
        print(f"failed: {exc}", file=err)
        return 2
    finally:
        database.dispose()
    if outcome.status is ImportStatus.IMPORTED:
        print(f"imported: {outcome.run_id} ({summary})", file=out)
    else:
        print(f"already present: {outcome.run_id} (identical content; nothing written)", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
