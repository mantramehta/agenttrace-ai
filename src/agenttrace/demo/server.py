"""The public read-only demo server: ONE origin serving the built frontend and the read-only API.

    AGENTTRACE_PUBLIC=1                       required: the public server starts only in public mode
    AGENTTRACE_DB_*                           the SELECT-only demo role (never the seeding role)
    AGENTTRACE_PUBLIC_ALLOWLIST               default deploy/demo/evidence.toml
    AGENTTRACE_PUBLIC_STATIC_DIR              default frontend/dist (must hold index.html)
    AGENTTRACE_PUBLIC_MAX_CONCURRENCY         default 8, at most 10 (the database pool's size)
    AGENTTRACE_PUBLIC_HOST / _PORT            default 0.0.0.0 / $PORT / 8080 (a container)
    AGENTTRACE_DB_SSLMODE                     must be verify-full (TLS with certificate checks) ...
    AGENTTRACE_PUBLIC_ALLOW_PLAINTEXT_DB=1    ... unless set (local compose only)

    uv run python -m agenttrace.demo.server

Fail closed: the server refuses to start (exit 2, fixed reasons) unless the configuration is safe
(no provider key in the environment, allowlist and frontend present, concurrency bounded) AND the
database verifies (`verify.verify_public_database`: the role can only SELECT, the data is exactly
the approved runs, no unredacted provider signature, the seed manifest matches the allowlist).

Served: `/api/*` is the existing read-only API in public mode (server-side redaction, no OpenAPI
or Swagger UI); everything else is the built frontend, with `index.html` for client-side routes so
a browser refresh works. Every response carries the security headers below. At most N requests run
at once; the rest get an immediate 503. There is no route that can run an agent or a provider.
"""

import os
import sys
from collections.abc import Awaitable, Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agenttrace.api.app import create_app
from agenttrace.db.config import DatabaseConfigurationError
from agenttrace.db.engine import MAX_OVERFLOW, POOL_SIZE, Database
from agenttrace.demo.allowlist import Allowlist, AllowlistError, load_allowlist
from agenttrace.demo.verify import PublicConfigError, verify_public_database

DEFAULT_ALLOWLIST = "deploy/demo/evidence.toml"
DEFAULT_STATIC_DIR = "frontend/dist"
DEFAULT_CONCURRENCY = 8
MAX_CONCURRENCY = POOL_SIZE + MAX_OVERFLOW  # never more requests than database connections
MAX_URL_BYTES = 2048
# Provider credentials must never exist in the public environment: nothing here can use them.
FORBIDDEN_ENV_PREFIXES = ("ANTHROPIC_", "VOYAGE_", "AGENTTRACE_LLM_")

# `style-src 'self'` only: the trace timeline sets its bars through the CSSOM, which CSP allows
# (checked in a real browser by the M6.2 verification); no inline style attributes are needed.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": CSP,
    "Strict-Transport-Security": "max-age=31536000",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


@dataclass(frozen=True)
class PublicSettings:
    allowlist: Allowlist
    static_dir: Path
    max_concurrency: int
    host: str
    port: int


def load_public_settings(environ: Mapping[str, str]) -> PublicSettings:
    """Every configuration check that needs no database. Raises `PublicConfigError`."""
    problems: list[str] = []
    if environ.get("AGENTTRACE_PUBLIC") != "1":
        problems.append("AGENTTRACE_PUBLIC is not set to 1")
    for name, value in environ.items():
        if value and name.upper().startswith(FORBIDDEN_ENV_PREFIXES):
            problems.append(f"provider setting present in the public environment: {name}")
    allowlist: Allowlist | None = None
    try:
        allowlist = load_allowlist(
            Path(environ.get("AGENTTRACE_PUBLIC_ALLOWLIST", DEFAULT_ALLOWLIST))
        )
    except AllowlistError as exc:
        problems.append(str(exc))
    static_dir = Path(environ.get("AGENTTRACE_PUBLIC_STATIC_DIR", DEFAULT_STATIC_DIR))
    if not (static_dir / "index.html").is_file():
        problems.append("the built frontend (index.html) was not found")
    elif any(static_dir.rglob("*.map")):
        problems.append("the built frontend ships source maps")
    try:
        concurrency = int(environ.get("AGENTTRACE_PUBLIC_MAX_CONCURRENCY", DEFAULT_CONCURRENCY))
    except ValueError:
        concurrency = 0
    if not 1 <= concurrency <= MAX_CONCURRENCY:
        problems.append(f"AGENTTRACE_PUBLIC_MAX_CONCURRENCY must be 1 to {MAX_CONCURRENCY}")
    try:
        port = int(environ.get("AGENTTRACE_PUBLIC_PORT") or environ.get("PORT") or 8080)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        problems.append("AGENTTRACE_PUBLIC_PORT is not a valid port")
    if environ.get("AGENTTRACE_DB_SSLMODE") != "verify-full" and (
        environ.get("AGENTTRACE_PUBLIC_ALLOW_PLAINTEXT_DB") != "1"
    ):
        problems.append("the database connection must use AGENTTRACE_DB_SSLMODE=verify-full")
    if problems or allowlist is None:
        raise PublicConfigError(problems)
    return PublicSettings(
        allowlist=allowlist,
        static_dir=static_dir,
        max_concurrency=concurrency,
        host=environ.get("AGENTTRACE_PUBLIC_HOST", "0.0.0.0"),  # noqa: S104  (a container's address)
        port=port,
    )


class SecurityHeaders:
    """Adds the security headers (and cache rules) to every HTTP response, errors included."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers: list[tuple[bytes, bytes]] = [
                    (k, v) for k, v in message.get("headers", []) if k.lower() not in _OWN
                ]
                for name, value in SECURITY_HEADERS.items():
                    headers.append((name.lower().encode(), value.encode()))
                cache = _cache_policy(path)
                headers.append((b"cache-control", cache.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


_OWN = {name.lower().encode() for name in (*SECURITY_HEADERS, "Cache-Control", "Server")}


def _cache_policy(path: str) -> str:
    if path.startswith("/api"):
        return "no-store"
    if path.startswith("/assets/"):
        return "public, max-age=31536000, immutable"  # content-hashed file names
    return "no-cache"


class RequestLimits:
    """At most `limit` HTTP requests run at once (the rest get an immediate 503), and URLs over
    MAX_URL_BYTES are refused (414). Counted per process on the event loop, so no lock is needed."""

    def __init__(self, app: ASGIApp, limit: int) -> None:
        self.app = app
        self.limit = limit
        self.active = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if len(scope.get("raw_path") or b"") + len(scope.get("query_string", b"")) > MAX_URL_BYTES:
            await _reply(scope, receive, send, 414, "request URL too long", {})
            return
        if self.active >= self.limit:
            await _reply(scope, receive, send, 503, "server busy", {"Retry-After": "1"})
            return
        self.active += 1
        try:
            await self.app(scope, receive, send)
        finally:
            self.active -= 1


async def _reply(
    scope: Scope, receive: Receive, send: Send, status: int, detail: str, headers: dict[str, str]
) -> None:
    from starlette.responses import JSONResponse

    await JSONResponse({"detail": detail}, status_code=status, headers=headers)(
        scope, receive, send
    )


class SPAStaticFiles(StaticFiles):
    """The built frontend. Unknown paths return index.html so client-side routes and a browser
    refresh work, but never under /api (a missing API route stays a JSON 404)."""

    async def get_response(self, path: str, scope: MutableMapping[str, Any]) -> Response:
        path = path.replace("\\", "/")  # Starlette normalizes with the OS separator (Windows: "\\")
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404)
        try:
            return await super().get_response(path, scope)
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            return await super().get_response("index.html", scope)


def assemble_public_app(settings: PublicSettings, database: Database) -> FastAPI:
    """The app WITHOUT database verification (verification is `create_public_app`'s job; this exists
    so the HTTP behaviour can be tested on its own)."""
    app = create_app(database, public=True, api_prefix="/api")
    app.mount("/", SPAStaticFiles(directory=settings.static_dir, check_dir=True), name="frontend")
    app.add_middleware(RequestLimits, limit=settings.max_concurrency)
    app.add_middleware(SecurityHeaders)  # added last = outermost: it also decorates the 503/414
    return app


def create_public_app(settings: PublicSettings, database: Database) -> FastAPI:
    """Verify the database (role and data), then build the app. Raises `PublicConfigError`."""
    verify_public_database(database, settings.allowlist)
    return assemble_public_app(settings, database)


Runner = Callable[..., Awaitable[None] | None]


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    run: Runner | None = None,
) -> int:
    env = os.environ if environ is None else environ
    try:
        settings = load_public_settings(env)
        database = Database.from_env(env)
    except (PublicConfigError, DatabaseConfigurationError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    try:
        app = create_public_app(settings, database)
        if run is None:
            import uvicorn

            run = uvicorn.run
        run(
            app,
            host=settings.host,
            port=settings.port,
            server_header=False,
            timeout_keep_alive=5,
            h11_max_incomplete_event_size=16384,
        )
    except PublicConfigError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    finally:
        database.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
