"""The frontend's API contract snapshot must match the API (M4.1).

`frontend/openapi.json` is the OpenAPI schema the TypeScript types are generated from
(`npm run api:generate` in frontend/). If an API change alters the schema, this offline test fails
in the existing CI until the snapshot (and so the types) is regenerated: the frontend can never
silently drift from the backend, even where Node is not installed.
"""

import json
from pathlib import Path

from agenttrace.api import create_app
from agenttrace.db import Database, DatabaseSettings

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def current_schema() -> str:
    placeholder = Database(
        DatabaseSettings(host="localhost", name="openapi", user="openapi", password="not-a-secret")  # type: ignore[arg-type]
    )
    return json.dumps(create_app(placeholder).openapi(), indent=2, sort_keys=True) + "\n"


def test_the_committed_openapi_snapshot_matches_the_api() -> None:
    committed = (FRONTEND / "openapi.json").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert committed == current_schema(), (
        "the API's OpenAPI schema changed: run `npm run api:generate` in frontend/ "
        "and commit openapi.json and src/api/schema.d.ts"
    )


def test_the_dump_script_prints_exactly_what_this_test_compares() -> None:
    script = (FRONTEND / "scripts" / "dump_openapi.py").read_text(encoding="utf-8")
    assert (
        'json.dumps(create_app(placeholder).openapi(), indent=2, sort_keys=True) + "\\n"' in script
    )


def test_the_snapshot_describes_only_read_operations() -> None:
    spec = json.loads((FRONTEND / "openapi.json").read_text(encoding="utf-8"))
    assert {m for path in spec["paths"].values() for m in path} == {"get"}
    assert len(spec["paths"]) == 10
