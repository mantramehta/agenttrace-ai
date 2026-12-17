"""M6.2: the public demo server's HTTP behaviour and its fail-closed configuration. Offline: the
database is a closed port, so `/api` answers 503 (headers must still be present)."""

import ast
import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.types import Message, Receive, Scope, Send

from agenttrace.api import create_app
from agenttrace.db import Database, DatabaseSettings
from agenttrace.demo import server
from agenttrace.demo.allowlist import load_allowlist
from agenttrace.demo.verify import PublicConfigError

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / "deploy" / "demo" / "evidence.toml"
INDEX = "<!doctype html><title>AgentTrace AI</title><div id=root></div>"


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    site = tmp_path / "site"
    (site / "assets").mkdir(parents=True)
    (site / "index.html").write_text(INDEX, encoding="utf-8")
    (site / "assets" / "app-abc123.js").write_text("console.log(1)", encoding="utf-8")
    (site / "secret.txt").write_text("outside-assets file", encoding="utf-8")
    (tmp_path / "private.txt").write_text("PRIVATE", encoding="utf-8")  # a sibling of the site
    return site


def settings(static_dir: Path, concurrency: int = 4) -> server.PublicSettings:
    return server.PublicSettings(
        allowlist=load_allowlist(ALLOWLIST), static_dir=static_dir, max_concurrency=concurrency,
        host="127.0.0.1", port=8080,
    )  # fmt: skip


@pytest.fixture
def client(static_dir: Path) -> Iterator[TestClient]:
    closed = Database(DatabaseSettings(host="127.0.0.1", port=1, name="n", user="u", password="p"))  # type: ignore[arg-type]
    with TestClient(server.assemble_public_app(settings(static_dir), closed)) as running:
        yield running


# --- headers ---------------------------------------------------------------------------------

EXPECTED = {
    "content-security-policy": server.CSP,
    "strict-transport-security": "max-age=31536000",
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("/", 200),
        ("/runs/run-20261214t120914z-38028e82", 200),  # a client-side route
        ("/assets/app-abc123.js", 200),
        ("/api/health", 503),  # database unreachable: still decorated
        ("/api/runs", 503),
        ("/api/runs/not-a-run-id", 422),
        ("/api/nope", 404),
        ("/assets/missing.js", 200),  # SPA fallback: index.html
    ],
)
def test_every_response_carries_the_security_headers(
    client: TestClient, path: str, status: int
) -> None:
    response = client.get(path)
    assert response.status_code == status
    for name, value in EXPECTED.items():
        assert response.headers[name] == value, (path, name)
    assert "server" not in response.headers or response.headers["server"] != "uvicorn"
    assert "camera=()" in response.headers["permissions-policy"]


def test_the_csp_blocks_third_parties_framing_and_inline_script() -> None:
    directives = {
        d.strip().split(" ", 1)[0]: d.strip().split(" ", 1)[1] for d in server.CSP.split(";")
    }
    assert directives["default-src"] == "'none'" and directives["script-src"] == "'self'"
    assert directives["frame-ancestors"] == "'none'" and directives["base-uri"] == "'none'"
    assert "unsafe-inline" not in server.CSP and "unsafe-eval" not in server.CSP
    assert "http" not in server.CSP  # no external host anywhere


def test_cache_rules_follow_the_kind_of_response(client: TestClient) -> None:
    assert client.get("/api/health").headers["cache-control"] == "no-store"
    assert (
        client.get("/assets/app-abc123.js").headers["cache-control"]
        == "public, max-age=31536000, immutable"
    )
    assert client.get("/").headers["cache-control"] == "no-cache"


# --- same origin, SPA navigation, no documentation ------------------------------------------


def test_the_spa_serves_index_for_client_routes_and_refresh(client: TestClient) -> None:
    for path in (
        "/",
        "/runs",
        "/runs/run-20261214t120914z-38028e82",
        "/trials/44",
        "/comparisons?baseline=a&candidate=b",
    ):
        response = client.get(path)
        assert response.status_code == 200 and "AgentTrace AI" in response.text, path


def test_a_missing_api_route_is_a_json_404_not_the_app_shell(client: TestClient) -> None:
    for path in ("/api/nope", "/api/runs/x/y/z", "/api"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.headers["content-type"].startswith("application/json"), path


def test_api_documentation_and_openapi_are_not_served(client: TestClient) -> None:
    for path in (
        "/docs",
        "/redoc",
        "/openapi.json",
        "/api/docs",
        "/api/openapi.json",
        "/docs/oauth2-redirect",
    ):
        response = client.get(path)
        assert "swagger" not in response.text.lower() and "openapi" not in response.text.lower(), (
            path
        )
        assert "cdn.jsdelivr" not in response.text, path
    assert client.get("/api/openapi.json").status_code == 404
    assert client.get("/api/docs").status_code == 404


def test_static_serving_cannot_leave_its_directory(client: TestClient) -> None:
    for path in (
        "/../private.txt",
        "/%2e%2e/private.txt",
        "/assets/../../private.txt",
        "/..%2fprivate.txt",
    ):
        assert "PRIVATE" not in client.get(path).text, path


def test_only_get_and_head_are_accepted_anywhere(client: TestClient) -> None:
    for method in ("post", "put", "patch", "delete"):
        for path in ("/", "/api/runs", "/api/health", "/anything"):
            assert getattr(client, method)(path).status_code in (405, 404, 422), (method, path)
            assert getattr(client, method)(path).status_code != 200, (method, path)
    assert client.head("/").status_code == 200


def test_the_public_app_exposes_only_the_read_only_get_routes_under_api(static_dir: Path) -> None:
    closed = Database(DatabaseSettings(host="127.0.0.1", port=1, name="n", user="u", password="p"))  # type: ignore[arg-type]
    app = server.assemble_public_app(settings(static_dir), closed)
    routes = [r for r in app.routes if isinstance(r, APIRoute)]
    assert routes and all(r.path.startswith("/api/") and r.methods == {"GET"} for r in routes)
    assert {r.path for r in routes} == {
        "/api/health", "/api/runs", "/api/runs/{run_id}", "/api/runs/{run_id}/cases",
        "/api/trials/{trial_id}", "/api/trials/{trial_id}/trace",
        "/api/trials/{trial_id}/assertions", "/api/trials/{trial_id}/judge",
        "/api/versions", "/api/comparisons",
    }  # fmt: skip


def test_local_development_behaviour_is_unchanged() -> None:
    app = create_app(Database(DatabaseSettings(name="n", user="u", password="p")))  # type: ignore[arg-type]
    assert app.docs_url == "/docs" and app.openapi_url == "/openapi.json"
    assert {r.path for r in app.routes if isinstance(r, APIRoute)} >= {"/health", "/runs"}
    assert not app.user_middleware  # no headers middleware, no limits: exactly as before
    assert app.state.__dict__ is not None


# --- request limits --------------------------------------------------------------------------


def test_overlong_urls_are_refused(client: TestClient) -> None:
    response = client.get("/api/runs?" + "a=1&" * 600)
    assert response.status_code == 414 and response.headers["x-content-type-options"] == "nosniff"
    assert client.get("/?x=" + "a" * 100).status_code == 200


def test_the_concurrency_cap_rejects_the_excess_immediately_and_recovers() -> None:
    gate = asyncio.Event()

    async def slow(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await gate.wait()
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

    limited = server.SecurityHeaders(server.RequestLimits(slow, limit=2))

    async def scenario() -> tuple[list[int], dict[str, str], list[int]]:
        transport = httpx.ASGITransport(app=limited)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            tasks = [asyncio.create_task(http.get("/")) for _ in range(2)]
            await asyncio.sleep(0.05)  # both are now running and blocked
            busy = await asyncio.wait_for(http.get("/"), timeout=1)  # must not wait for them
            gate.set()
            first = [r.status_code for r in await asyncio.gather(*tasks)]
            after = await http.get("/")
            return [busy.status_code, *first], dict(busy.headers), [after.status_code]

    statuses, headers, after = asyncio.run(scenario())
    assert statuses == [503, 200, 200] and after == [
        200
    ]  # the third was refused, slots were released
    assert headers["retry-after"] == "1" and headers["x-frame-options"] == "DENY"


def test_a_failing_request_releases_its_slot() -> None:
    async def boom(scope: Scope, receive: Receive, send: Send) -> None:
        raise RuntimeError("handler failed")

    limits = server.RequestLimits(boom, limit=1)

    async def scenario() -> int:
        for _ in range(3):
            with pytest.raises(RuntimeError):
                await limits(
                    {"type": "http", "path": "/", "raw_path": b"/", "query_string": b""},
                    _never,
                    _ignore,
                )
        return limits.active

    async def _never() -> dict[str, Any]:
        return {"type": "http.request"}

    async def _ignore(message: Message) -> None:
        return None

    assert asyncio.run(scenario()) == 0


# --- fail-closed configuration ----------------------------------------------------------------


def good_env(static_dir: Path) -> dict[str, str]:
    return {
        "AGENTTRACE_PUBLIC": "1",
        "AGENTTRACE_PUBLIC_ALLOWLIST": str(ALLOWLIST),
        "AGENTTRACE_PUBLIC_STATIC_DIR": str(static_dir),
        "AGENTTRACE_DB_HOST": "127.0.0.1",
        "AGENTTRACE_DB_NAME": "demo",
        "AGENTTRACE_DB_USER": "agenttrace_demo_ro",
        "AGENTTRACE_DB_PASSWORD": "x" * 20,
        "AGENTTRACE_DB_SSLMODE": "verify-full",
    }


def test_a_safe_configuration_is_accepted(static_dir: Path) -> None:
    loaded = server.load_public_settings(good_env(static_dir))
    assert (loaded.max_concurrency, loaded.port) == (8, 8080) and len(loaded.allowlist.runs) == 2


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"AGENTTRACE_PUBLIC": "0"}, "AGENTTRACE_PUBLIC is not set to 1"),
        ({"AGENTTRACE_PUBLIC": ""}, "AGENTTRACE_PUBLIC is not set to 1"),
        ({"ANTHROPIC_API_KEY": "sk-ant-synthetic"}, "provider setting present"),
        ({"VOYAGE_API_KEY": "pa-synthetic"}, "provider setting present"),
        ({"ANTHROPIC_BASE_URL": "http://x"}, "provider setting present"),
        ({"AGENTTRACE_LLM_TIMEOUT_SECONDS": "5"}, "provider setting present"),
        ({"AGENTTRACE_PUBLIC_MAX_CONCURRENCY": "0"}, "AGENTTRACE_PUBLIC_MAX_CONCURRENCY"),
        ({"AGENTTRACE_PUBLIC_MAX_CONCURRENCY": "11"}, "AGENTTRACE_PUBLIC_MAX_CONCURRENCY"),
        ({"AGENTTRACE_PUBLIC_MAX_CONCURRENCY": "many"}, "AGENTTRACE_PUBLIC_MAX_CONCURRENCY"),
        ({"AGENTTRACE_PUBLIC_PORT": "0"}, "not a valid port"),
        ({"AGENTTRACE_PUBLIC_ALLOWLIST": "/nonexistent/evidence.toml"}, "allowlist"),
        ({"AGENTTRACE_PUBLIC_STATIC_DIR": "/nonexistent"}, "built frontend"),
    ],
)
def test_unsafe_configuration_is_refused(
    static_dir: Path, change: dict[str, str], reason: str
) -> None:
    with pytest.raises(PublicConfigError) as caught:
        server.load_public_settings({**good_env(static_dir), **change})
    assert reason in str(caught.value)


def test_render_port_is_used_and_the_explicit_setting_wins(static_dir: Path) -> None:
    env = good_env(static_dir)
    loaded = server.load_public_settings({**env, "PORT": "10000"})
    assert (loaded.host, loaded.port) == ("0.0.0.0", 10000)
    assert (
        server.load_public_settings({**env, "PORT": "10000", "AGENTTRACE_PUBLIC_PORT": "9"}).port
        == 9
    )
    with pytest.raises(PublicConfigError, match="not a valid port"):
        server.load_public_settings({**env, "PORT": "nope"})


@pytest.mark.parametrize("mode", [None, "disable", "require", "verify-ca"])
def test_the_public_server_refuses_anything_but_verified_tls(
    static_dir: Path, mode: str | None
) -> None:
    env = good_env(static_dir)
    env.pop("AGENTTRACE_DB_SSLMODE")
    if mode:
        env["AGENTTRACE_DB_SSLMODE"] = mode
    with pytest.raises(PublicConfigError, match="verify-full"):
        server.load_public_settings(env)
    # the explicit local-only opt-out (the compose stack) is the sole exception
    assert server.load_public_settings({**env, "AGENTTRACE_PUBLIC_ALLOW_PLAINTEXT_DB": "1"})


def test_source_maps_in_the_frontend_are_refused(static_dir: Path) -> None:
    (static_dir / "assets" / "app.js.map").write_text("{}", encoding="utf-8")
    with pytest.raises(PublicConfigError, match="source maps"):
        server.load_public_settings(good_env(static_dir))


def test_main_refuses_without_starting_a_server(
    static_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[Any] = []
    env = {**good_env(static_dir), "ANTHROPIC_API_KEY": "sk-ant-synthetic-secret-0000"}
    assert server.main([], environ=env, run=lambda *a, **k: started.append(a)) == 2
    err = capsys.readouterr().err
    assert started == [] and "provider setting present" in err
    assert "sk-ant-synthetic-secret" not in err  # names, never values
    assert server.main([], environ={}, run=lambda *a, **k: started.append(a)) == 2 and started == []


def test_main_refuses_when_the_database_cannot_be_verified(
    static_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[Any] = []
    env = {**good_env(static_dir), "AGENTTRACE_DB_PORT": "1"}  # closed port
    assert server.main([], environ=env, run=lambda *a, **k: started.append(a)) == 2
    assert started == [] and "database_unavailable" in capsys.readouterr().err


# --- nothing here can reach a provider ----------------------------------------------------------

FORBIDDEN_IMPORTS = {"anthropic", "voyageai", "httpx", "requests", "urllib", "socket", "shopdesk"}
DEMO_FILES = sorted((ROOT / "src" / "agenttrace" / "demo").glob("*.py"))


@pytest.mark.parametrize("path", DEMO_FILES, ids=lambda p: p.name)
def test_the_demo_package_imports_no_provider_client_or_network_library(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not {n.split(".")[0] for n in names} & FORBIDDEN_IMPORTS, path.name
    assert not {
        n for n in names if n.startswith(("agenttrace.llm", "agenttrace.rag", "agenttrace.config"))
    }


def test_no_public_route_or_setting_can_start_a_provider_run() -> None:
    assert all(
        p.startswith(("ANTHROPIC_", "VOYAGE_", "AGENTTRACE_LLM_"))
        for p in server.FORBIDDEN_ENV_PREFIXES
    )
    text = (ROOT / "src" / "agenttrace" / "demo" / "server.py").read_text(encoding="utf-8")
    assert "live_cli" not in text and "run_suite" not in text and "messages.create" not in text
