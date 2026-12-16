"""Generic PostgreSQL access: settings, engine and sessions.

The explicit connectivity check lives in `agenttrace.db.check` (run it with
`python -m agenttrace.db.check`). No tables or migrations exist yet, and nothing connects at
import time.
"""

from agenttrace.db.config import DatabaseConfigurationError, DatabaseSettings
from agenttrace.db.engine import Database, create_db_engine

__all__ = [
    "Database",
    "DatabaseConfigurationError",
    "DatabaseSettings",
    "create_db_engine",
]
