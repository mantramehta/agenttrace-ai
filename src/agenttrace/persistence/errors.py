"""Import failures. Messages are fixed text plus file names, field names and identifiers that are
already public in the run (run id, case id, trial index); never evidence values, which can be
sensitive even after redaction, and never database or driver error text."""


class ImportError_(Exception):  # trailing underscore: not the builtin ImportError
    """Base class: nothing was imported."""


class ImportRejected(ImportError_):
    """The evidence is missing, malformed, contradictory, or cannot be represented faithfully.
    Re-running will not help; the artifact (or this importer) needs attention."""


class ImportConflict(ImportRejected):
    """A run with this run id is already stored with different content."""


class ImportDatabaseError(ImportError_):
    """Infrastructure: the database was unreachable or failed. Not an evaluation outcome.
    The import was rolled back; re-running later is safe."""


class SchemaNotCurrent(ImportDatabaseError):
    """The database is not at the Alembic head revision this code expects."""
