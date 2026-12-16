"""Import saved evaluation evidence (a run directory of sanitized JSON files) into PostgreSQL.

The JSON files stay the authoritative record; the database is an additional, queryable copy.
Layers, each usable on its own:

  artifacts  discovery and reading of one run directory (read-only)
  validate   parsing with the existing Pydantic models plus cross-file consistency checks
  mapping    validated evidence -> plain row dictionaries for the eight tables
  store      one PostgreSQL transaction per run: insert, or verify an identical earlier import
  cli        `python -m agenttrace.persistence.cli <run_dir>`

Nothing here runs an agent, calls a provider, or connects on import. See docs/architecture.md §5.3.
"""

from agenttrace.persistence.artifacts import RunArtifacts, read_run_directory
from agenttrace.persistence.errors import (
    ImportConflict,
    ImportDatabaseError,
    ImportError_,
    ImportRejected,
    SchemaNotCurrent,
)
from agenttrace.persistence.mapping import RunRows, map_run
from agenttrace.persistence.store import ImportOutcome, ImportStatus, import_rows
from agenttrace.persistence.validate import ValidatedRun, validate_run

__all__ = [
    "ImportConflict",
    "ImportDatabaseError",
    "ImportError_",
    "ImportOutcome",
    "ImportRejected",
    "ImportStatus",
    "RunArtifacts",
    "RunRows",
    "SchemaNotCurrent",
    "ValidatedRun",
    "import_rows",
    "map_run",
    "read_run_directory",
    "validate_run",
]
