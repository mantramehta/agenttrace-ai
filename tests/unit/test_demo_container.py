"""M6.2: the demo container's build configuration. Offline text checks, so a careless edit to the
Dockerfile, .dockerignore or compose file fails CI instead of shipping a private artifact."""

import fnmatch
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
DOCKERIGNORE = (ROOT / ".dockerignore").read_text(encoding="utf-8")
COMPOSE = (ROOT / "deploy" / "demo" / "docker-compose.yml").read_text(encoding="utf-8")


def stages() -> dict[str, str]:
    """Stage name -> its instructions (comments removed)."""
    out: dict[str, list[str]] = {}
    current = ""
    for raw in DOCKERFILE.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"FROM\s+\S+\s+AS\s+(\S+)", line, flags=re.IGNORECASE)
        if match:
            current = match.group(1)
            out[current] = []
        if current:
            out[current].append(line)
    return {k: "\n".join(v) for k, v in out.items()}


def instructions(stage: str) -> str:
    return stages()[stage]


# --- the Dockerfile --------------------------------------------------------------------------


def test_the_build_has_the_expected_stages_and_ends_with_the_public_runtime() -> None:
    assert list(stages()) == ["frontend", "python-build", "base", "seed", "runtime"]
    last = [m for m in re.findall(r"^FROM\s+\S+\s+AS\s+(\S+)", DOCKERFILE, flags=re.MULTILINE)][-1]
    assert last == "runtime"  # `docker build .` must produce the public server, never the seeder


def test_images_run_as_a_non_root_user() -> None:
    base = instructions("base")
    assert re.search(r"useradd .*--uid 10001", base) and re.search(
        r"^USER 10001$", base, flags=re.MULTILINE
    )
    for stage in ("seed", "runtime"):
        assert "USER root" not in instructions(stage) and "USER 0" not in instructions(stage)


def test_base_images_are_pinned_and_nothing_is_added_wholesale() -> None:
    for image in re.findall(r"^FROM\s+(\S+)", DOCKERFILE, flags=re.MULTILINE):
        if image in stages():  # an earlier stage of this file, not an external image
            continue
        assert ":" in image and not image.endswith(":latest"), image
    assert "@sha256:" in DOCKERFILE  # the uv image is pinned by digest
    assert not re.search(
        r"^(COPY|ADD)\s+(--\S+\s+)*\.\s", DOCKERFILE, flags=re.MULTILINE
    )  # no `COPY . .`
    assert not re.search(r"^ADD\s", DOCKERFILE, flags=re.MULTILINE)  # no remote or archive ADD


def test_dependencies_come_from_the_lockfile_without_dev_tooling() -> None:
    assert "uv sync --locked --no-dev --no-editable" in instructions("python-build")
    assert "npm ci" in instructions("frontend") and "npm run build" in instructions("frontend")


def test_the_runtime_has_no_evidence_and_the_seed_has_only_approved_directories() -> None:
    runtime = instructions("runtime")
    assert "evidence" not in runtime.replace(
        "evidence.toml", ""
    )  # the server needs only the allowlist
    copies = re.findall(
        r"^COPY\s+(?:--\S+\s+)*(\S+)\s+\S+$", instructions("seed"), flags=re.MULTILINE
    )
    assert copies == ["evidence/baselines", "evidence/demo"]  # never runs/, never candidates
    assert "evidence/candidates" not in DOCKERFILE and "runs" not in " ".join(copies)


def test_no_credential_or_provider_setting_is_baked_into_an_image() -> None:
    for line in DOCKERFILE.splitlines():
        if re.match(r"\s*(ENV|ARG)\b", line):
            assert not re.search(
                r"PASSWORD|SECRET|TOKEN|API_KEY|ANTHROPIC|VOYAGE|AGENTTRACE_LLM", line
            ), line
    assert "AGENTTRACE_PUBLIC=1" in instructions("runtime")  # public mode is explicit


def test_the_runtime_exposes_one_port_and_a_health_check_and_starts_the_public_server() -> None:
    runtime = instructions("runtime")
    assert re.findall(r"^EXPOSE (\d+)$", runtime, flags=re.MULTILINE) == ["8080"]
    assert "HEALTHCHECK" in runtime and "/api/health" in runtime
    assert 'CMD ["python", "-m", "agenttrace.demo.server"]' in runtime


# --- .dockerignore: deny by default ----------------------------------------------------------


def ignore_rules() -> list[str]:
    return [
        line.strip()
        for line in DOCKERIGNORE.splitlines()
        if line.strip() and not line.startswith("#")
    ]


def included(path: str) -> bool:
    """A close-enough model of Docker's rules: the LAST matching rule wins; `!` re-includes."""
    excluded = False
    for rule in ignore_rules():
        negate = rule.startswith("!")
        pattern = rule.lstrip("!").rstrip("/")
        parts = path.split("/")
        prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
        if pattern == "*":
            hit = True  # every top-level entry, and so everything below it
        elif pattern.startswith("**/"):
            tail = pattern[3:]
            hit = any(fnmatch.fnmatch(part, tail) for part in parts) or fnmatch.fnmatch(path, tail)
        else:
            hit = any(fnmatch.fnmatch(prefix, pattern) for prefix in prefixes)
        if hit:
            excluded = not negate
    return not excluded


def test_the_build_context_is_deny_by_default() -> None:
    assert ignore_rules()[0] == "*"
    top_level = {p.name for p in ROOT.iterdir()} - {".git"}
    allowed_top = {
        "pyproject.toml",
        "uv.lock",
        "README.md",
        "src",
        "frontend",
        "deploy",
        "evidence",
    }
    for name in sorted(top_level - allowed_top):
        assert not included(name), f"{name} must not enter the build context"


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "frontend/.env",
        "runs/live/run-20261214t120914z-38028e82/manifest.json",
        "runs/live/x/trials/y.json",
        ".git/config",
        ".github/workflows/ci.yml",
        "docs/runbook.md",
        "tests/unit/test_demo_server.py",
        "evidence/candidates/run-20261217t025934z-a510c6f8/manifest.json",
        "frontend/node_modules/react/index.js",
        "frontend/dist/index.html",
        "frontend/dist/assets/index.js.map",
        "src/agenttrace/__pycache__/x.cpython-312.pyc",
        "deploy/demo/docker-compose.yml",
        "alembic.ini",
        "docker-compose.yml",
        "backups/dump.sql",
        "agenttrace_dev.sql",
    ],
)
def test_private_and_unneeded_files_never_enter_the_build_context(path: str) -> None:
    assert not included(path), path


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "uv.lock",
        "README.md",
        "src/agenttrace/demo/server.py",
        "src/agenttrace/db/migrations/versions/20261216_7751e3481bb0_initial_schema.py",
        "frontend/package.json",
        "frontend/package-lock.json",
        "frontend/src/theme.ts",
        "frontend/public/theme-init.js",
        "deploy/demo/evidence.toml",
        "evidence/baselines/shopdesk-rag/run-20261214t120914z-38028e82/manifest.json",
        "evidence/demo/shopdesk-rag/run-20261217t025934z-a510c6f8/manifest.json",
    ],
)
def test_everything_the_build_needs_is_in_the_context(path: str) -> None:
    assert included(path), path


# --- the local compose stack ---------------------------------------------------------------------


def service(name: str) -> str:
    match = re.search(rf"^  {name}:\n((?:    .*\n|\n)+)", COMPOSE, flags=re.MULTILINE)
    assert match, name
    return match.group(1)


def test_the_database_publishes_no_port_and_sits_on_a_private_network() -> None:
    db = service("demo-db")
    assert "ports:" not in db.replace("# NO `ports:` section", "")
    assert "networks: [private]" in db
    assert not re.search(r"^\s*-\s*\"?\d+:5432", COMPOSE, flags=re.MULTILINE)


def test_the_app_publishes_only_loopback_and_holds_only_the_read_only_credentials() -> None:
    app = service("app")
    assert re.findall(r'^\s*-\s*"([^"]+)"$', app, flags=re.MULTILINE)[0] == "127.0.0.1:8080:8080"
    assert "AGENTTRACE_DB_USER: agenttrace_demo_ro" in app and "DEMO_RO_PASSWORD" in app
    assert "OWNER" not in app and "ANTHROPIC" not in app and "VOYAGE" not in app
    assert "read_only: true" in app and "cap_drop: [ALL]" in app and "no-new-privileges" in app


def test_only_the_seed_service_holds_the_owner_credentials_and_it_is_opt_in() -> None:
    assert "DEMO_OWNER_PASSWORD" in service("seed") and 'profiles: ["seed"]' in service("seed")
    assert "DEMO_OWNER_PASSWORD" not in service("app")


def test_compose_has_no_default_secrets() -> None:
    for name in re.findall(r"\$\{(DEMO_[A-Z_]+)([^}]*)\}", COMPOSE):
        assert name[1].startswith(":?"), name  # required, with no fallback value
