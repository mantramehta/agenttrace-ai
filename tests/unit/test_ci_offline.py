"""CI and the default test run cannot spend money: no secrets, no live command, no live tests."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# Every workflow file must be approved here. M5.3 added the offline PR regression gate; a live
# (paid) workflow is still not approved.
APPROVED_WORKFLOWS = ["agent-gate.yml", "ci.yml"]


def test_the_ci_workflows_have_no_secrets_no_key_and_no_live_command() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*"))
    assert [w.name for w in workflows] == APPROVED_WORKFLOWS  # anything else needs approval
    for workflow in workflows:
        text = workflow.read_text(encoding="utf-8")
        for forbidden in ("secrets.", "ANTHROPIC", "live_cli", "-m live", "max-cost"):
            assert forbidden not in text, (workflow.name, forbidden)


def test_the_default_pytest_run_excludes_live_tests_and_none_exist_yet() -> None:
    config = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "-m 'not live and not postgres'" in config  # M3.1: real-database tests are opt-in too
    marked = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "tests").rglob("*.py")
        if p.name != Path(__file__).name
        and re.search(r"pytest\.mark\.live|mark\.live", p.read_text("utf-8"))
    ]
    assert marked == []  # M1.8 adds no paid pytest tests; the smoke goes through the CLI


def test_run_output_is_gitignored() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "runs/" in lines and ".env" in lines


def test_ci_runs_migrations_drift_guard_and_postgres_tests() -> None:
    """M3.3: the PostgreSQL job must keep migrating, checking for drift, and running the tests,
    with throwaway credentials in the workflow rather than repository secrets."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for required in (
        "image: postgres:18",
        "--health-cmd",
        "uv run alembic upgrade head",
        "uv run alembic check",
        "uv run pytest -m postgres",
        "AGENTTRACE_DB_PASSWORD: ci-only-throwaway-password",
    ):
        assert required in text, required


def test_ci_checks_the_frontend_without_databases_or_secrets() -> None:
    """M4.1: a separate frontend job typechecks, lints, tests, checks the API contract and builds,
    on a supported Node LTS, and needs no database service, credentials or repository secret."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    jobs = re.findall(r"^  ([a-z]+):\n    runs-on:", text, flags=re.MULTILINE)
    assert jobs == [
        "checks",
        "postgres",
        "container",
        "frontend",
    ]  # frontend stays last; the rest are unchanged
    job = text.split("\n  frontend:\n", 1)[1]  # the frontend job is the last one in the file
    assert "runs-on: ubuntu-latest" in job
    assert "working-directory: frontend" in job
    assert (
        "uses: actions/setup-node@v4" in job and "node-version: 24" in job
    )  # current LTS (needs >=22.12)
    assert "cache-dependency-path: frontend/package-lock.json" in job
    commands = re.findall(r"^        run: (.+)$", job, flags=re.MULTILINE)
    assert commands == [
        "uv sync --locked",
        "npm ci",
        "npm run typecheck",
        "npm run lint",
        "npm test",
        "npm run api:check",
        "npm run build",
    ]  # in this order: install, then every check; each one fails the job
    code = "\n".join(line for line in job.splitlines() if not line.lstrip().startswith("#"))
    for forbidden in (
        "secrets",
        "AGENTTRACE_DB",
        "ANTHROPIC",
        "VOYAGE",
        "docker",
        "postgres",
        "services:",
        "env:",
    ):
        assert forbidden not in code, forbidden


def test_the_frontend_package_declares_the_node_versions_ci_and_vite_need() -> None:
    import json

    package = json.loads((ROOT / "frontend" / "package.json").read_text(encoding="utf-8"))
    assert package["engines"]["node"] == ">=22.12"  # Vite 8's floor on the 22 line
    assert package["scripts"]["test"] == "vitest run"  # the plain command: no loader workaround


def test_the_container_job_only_builds_and_inspects_the_demo_image() -> None:
    """M6.2: build only. No push, registry login, cloud, credentials or provider."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    job = text.split("\n  container:\n", 1)[1].split("\n  # The dashboard (M4.1):", 1)[0]
    code = "\n".join(line for line in job.splitlines() if not line.lstrip().startswith("#"))
    forbidden_words = (
        "push", "login", "registry", "ghcr", "aws", "gcloud", "az ", "secrets", "ANTHROPIC",
        "VOYAGE", "permissions", "environment:", "deploy",
    )  # fmt: skip
    for forbidden in forbidden_words:
        assert forbidden not in code, forbidden
    commands = re.findall(r"docker (build|run)\b[^\n]*", code)
    assert commands.count("build") == 2 and "--target runtime" in code and "--target seed" in code
    assert "--tag demo-runtime:ci" in code  # a local tag, never a registry name
