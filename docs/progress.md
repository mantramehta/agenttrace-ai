# AgentTrace AI — Progress

Rule: a task is **done** only when its evidence (commands run + real output) is recorded here.

## Status

| Task | Description | Status | Date | Evidence |
|---|---|---|---|---|
| M0 | Repository setup, tooling, docs, offline CI | done | 2026-11-24 | [M0 log](#m0--repository-setup) |
| M1.1 | Trace model + tracer | not started | | |
| M1.2 | Policy oracle + safe backend | not started | | |
| M1.3 | Tools layer | not started | | |
| M1.4 | Config, LLM client, redaction | not started | | |
| M1.5 | Agent loop (fake client tests) | not started | | |
| M1.6 | Suites + assertions | not started | | |
| M1.7 | Runner, outcomes, atomic storage, exit codes | not started | | |
| M1.8 | Model/cost decision gate + live smoke | not started | | |
| M1.9 | v2 + measured comparison | not started | | |
| M2 | RAG + groundedness judge | not started | | |
| M3 | PostgreSQL + API + compare | not started | | |
| M4 | Live regression workflow | not started | | |
| M5 | Dashboard | not started | | |
| M6 | Read-only deployment + docs | not started | | |

## M0 — Repository setup

**Built:** git repo at `C:\dev\agenttrace-ai` (outside OneDrive), uv project (`pyproject.toml`, `uv.lock`,
`.python-version`), skeleton packages `agenttrace` and `shopdesk`, boundary + smoke tests, ruff config,
`.gitignore`/`.gitattributes`/`.env.example`, CLAUDE.md, README, architecture and progress docs, offline CI workflow.
No runtime dependencies yet.

**Environment:** Windows 11, uv 0.13.9 (installed via winget), CPython 3.12.7. Dev tools resolved by uv: pytest 9.2.0, ruff 0.17.6.

**Evidence (2026-11-24, local):**

```
$ uv run python -c "import agenttrace, shopdesk; print(agenttrace.__version__)"
0.0.1

$ uv run pytest -v
collected 5 items
tests/unit/test_boundaries.py::test_detector_catches_violations PASSED
tests/unit/test_boundaries.py::test_detector_ignores_lookalikes PASSED
tests/unit/test_boundaries.py::test_agenttrace_never_imports_shopdesk PASSED
tests/unit/test_package.py::test_agenttrace_importable_with_version PASSED
tests/unit/test_package.py::test_shopdesk_importable PASSED
5 passed in 0.02s

$ uv run ruff check .
All checks passed!

$ uv run ruff format --check .
8 files already formatted
```

**Boundary test checked against a real violation:** temporarily added `src/agenttrace/_tmp_violation.py`
containing `from shopdesk import agent`, then removed it:

```
E  AssertionError: agenttrace must not import shopdesk: {'_tmp_violation.py': [1]}
FAILED tests/unit/test_boundaries.py::test_agenttrace_never_imports_shopdesk
```

The first attempt exposed a bug: a file saved with a UTF-8 BOM (PowerShell 5.1's default) caused a
`SyntaxError` instead of a clean check. Fixed by reading sources with `utf-8-sig`, then re-verified as above.

**GitHub + CI (2026-11-24):** pushed `main` to `https://github.com/mantramehta/agenttrace-ai`.
CI run: https://github.com/mantramehta/agenttrace-ai/actions/runs/45357038689

```
$ gh run view 45357038689 --json status,conclusion,headSha,workflowName,jobs
workflowName: CI   status: completed   conclusion: success
headSha: 7686a9114ea49076c3cdc7a164e8806ea87a3a1a
job "checks": success (08:32:42Z → 08:32:53Z UTC)
  steps, all success: checkout · Install uv · Install dependencies (fails if uv.lock is out of date)
                      · Lint · Format check · Unit tests (live tests excluded by default)
```

Local re-check at the same commit (clean tree, `main` up to date with `origin/main`): `5 passed in 0.02s`,
`All checks passed!`, `8 files already formatted`.
