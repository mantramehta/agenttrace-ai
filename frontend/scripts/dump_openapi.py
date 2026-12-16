"""Print the read-only API's OpenAPI schema as stable JSON (used by scripts/api-types.mjs).

Builds the FastAPI app object only: no server, no database connection, no environment variables.
The Database below is a placeholder that is never used to connect (the app opens nothing until
its lifespan runs, and this script never runs it); its values are not real credentials.
"""

import json
import sys

from agenttrace.api import create_app
from agenttrace.db import Database, DatabaseSettings

placeholder = Database(
    DatabaseSettings(host="localhost", name="openapi", user="openapi", password="not-a-secret")  # type: ignore[arg-type]
)
sys.stdout.write(json.dumps(create_app(placeholder).openapi(), indent=2, sort_keys=True) + "\n")
