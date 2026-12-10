# AgentTrace AI — project rules

Developer tool that detects behavioral regressions in AI agents using real execution traces,
deterministic checks on backend state, and LLM judges. Design: docs/architecture.md. Status: docs/progress.md.

## Integrity
- Never fabricate traces, metrics, scores, or test results. LLM spans come only from real API responses.
- Never hardcode outcomes; the evaluator must not know which version is "expected" to fail.
- Scripted LLM clients are for offline tests and harness self-checks only; their results are always labeled
  `scripted_run`, never written under runs/ or to the database, never presented as model results, and never call a provider.
- Deterministic checks decide critical failures; LLM judges never override them.
- `failed` = agent misbehaved; `errored` = infra/harness. Errored or incomplete runs are INCONCLUSIVE and must exit non-zero.

## Safety
- The normal backend always enforces authorization server-side. `backends/vulnerable_demo.py` is isolated,
  labeled, and used only by the dedicated demo suite — never by default or in CI gates.
- Secrets come from env only; never log, trace, or commit them. Redact traces before persisting or displaying.
- No public endpoint may trigger paid LLM calls. Ask before any live run beyond one smoke trial.
- No default model in code; models are chosen explicitly in config.

## Boundaries
- `src/agenttrace` never imports `src/shopdesk`; shopdesk uses only agenttrace's public API.
- Modular monolith. No LangChain/LangGraph, vector DBs, task queues, or new services without a demonstrated need.
- Add a runtime dependency only when the current task needs it.

## How to work
- One small task at a time (see docs/progress.md); keep diffs reviewable.
- Explain important code: after each task, summarize the key design decisions and why, in plain language.
- Report actual test evidence: paste the commands run and their real output. Never say "tests pass" without it.
- Update docs/progress.md with evidence when a task is done.

## Commands
- Install: `uv sync`
- Tests (offline): `uv run pytest` · Live (paid, needs key): `uv run pytest -m live`
- Lint/format: `uv run ruff check .` and `uv run ruff format --check .`
