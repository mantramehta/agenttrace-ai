# syntax=docker/dockerfile:1
#
# The public read-only demo (M6.2). Two targets share one base:
#   runtime (default)  the public server: built frontend + API, the allowlist, NO evidence files
#   seed               the one-off trusted seeder: adds the approved evidence directories
# Build context is filtered by .dockerignore (deny by default): no .env, runs/, .git, local
# databases, tests, docs or node_modules can enter an image. Nothing here holds a credential;
# all configuration arrives as environment variables from the platform's secret settings.

# --- build the frontend (typecheck + production bundle, no source maps) ---------------------
FROM node:24-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# --- install the Python application from the lockfile ---------------------------------------
FROM python:3.12-slim-bookworm AS python-build
COPY --from=ghcr.io/astral-sh/uv@sha256:85d4cb1afa769a7338e095b927bee941cf5ec92266c7424b3f6c0f2748567248 /usr/local/bin/uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# --locked: the lockfile must be current. --no-dev: no test or lint tooling. --no-editable: the
# application is installed into the venv, so the source tree is not needed at runtime.
RUN uv sync --locked --no-dev --no-editable

# --- the shared runtime base: non-root user, the venv, nothing else -------------------------
FROM python:3.12-slim-bookworm AS base
RUN useradd --system --uid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin agenttrace
WORKDIR /app
COPY --from=python-build /app/.venv /app/.venv
COPY deploy/demo/evidence.toml /app/deploy/demo/evidence.toml
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    AGENTTRACE_PUBLIC_ALLOWLIST=/app/deploy/demo/evidence.toml
USER 10001

# --- the one-off seeder (needs the OWNER database role; run by a trusted operator) -----------
FROM base AS seed
COPY --chown=10001:10001 evidence/baselines /app/evidence/baselines
COPY --chown=10001:10001 evidence/demo /app/evidence/demo
CMD ["python", "-m", "agenttrace.demo.seed", "--allowlist", "/app/deploy/demo/evidence.toml", "--root", "/app"]

# --- the public server (the default target: it must stay the LAST stage) ---------------------
FROM base AS runtime
COPY --from=frontend /build/frontend/dist /app/frontend/dist
ENV AGENTTRACE_PUBLIC=1 AGENTTRACE_PUBLIC_STATIC_DIR=/app/frontend/dist
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/api/health' % (os.environ.get('PORT') or '8080'), timeout=4).status == 200 else 1)"]
CMD ["python", "-m", "agenttrace.demo.server"]
