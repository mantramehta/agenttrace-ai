"""Read-only HTTP API over persisted evaluations (M3.5): `create_app()`; start with
`python -m agenttrace.api`. See docs/architecture.md §5.4."""

from agenttrace.api.app import create_app

__all__ = ["create_app"]
