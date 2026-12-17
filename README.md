# AgentTrace AI

**Regression testing for tool-using AI agents. It judges what the agent did to backend state, not only what it said.**

- **Live demo:** [agenttrace-ai.onrender.com](https://agenttrace-ai.onrender.com) (read-only, fictional data; it runs on a free instance, so the first load after a quiet period is slow)
- **Source:** [github.com/mantramehta/agenttrace-ai](https://github.com/mantramehta/agenttrace-ai)
- **CI gate on a real pull request:** [draft PR #2](https://github.com/mantramehta/agenttrace-ai/pull/2)

![The AgentTrace Overview page in the public demo, showing the two approved runs: one PASS and one INCONCLUSIVE.](docs/assets/overview-public-demo.png)

## The problem

An AI agent calls tools that change real systems. After a prompt or model change, its replies can still read well
while its actions get worse: a refund it should not issue, a skipped check, a wrong balance quoted to a customer.
Reading the final answer does not catch that. AgentTrace is my attempt to answer one question with evidence: after a
change, does the agent still do the right thing?

## What it does

- **Runs an agent against a test suite**, each trial on a fresh simulated backend.
- **Records everything.** Model, tool, retrieval and judge calls become trace spans, and the backend keeps its own
  ledger of every refund attempt and balance change.
- **Checks the evidence with code.** 22 deterministic check types read the ledger and the tool calls. Money counts as
  moved only if the ledger shows it. A language model never decides a critical failure.
- **Checks retrieval (RAG).** Every `[policy:...]` citation must point at a passage the agent actually received. A
  separate LLM judge then assesses the answer's policy claims, as one non-critical check.
- **Separates kinds of failure.** The agent misbehaved (`failed`), the evidence is not enough (`inconclusive`), or the
  harness or judge broke (`errored`). An errored trial is never a pass and never blamed on the agent.
- **Stores and shows the evidence.** Each run is a redacted JSON directory, importable into PostgreSQL and browsable
  through a read-only API and a React dashboard.
- **Gates pull requests offline.** A GitHub Actions workflow compares a candidate run with an approved baseline and
  fails closed when the evidence cannot support a decision. It never calls a model.

The agent under test is **ShopDesk**, a customer-support agent for a fictional store that I built for this project.

## How it works

```mermaid
flowchart TD
    CLI["Evaluation CLI<br/>plan, authorize, cost cap"] --> AGENT["ShopDesk agent loop<br/>(Claude)"]
    AGENT -->|tool calls| BACKEND["Safe backend<br/>refund rules + ledger"]
    AGENT -->|search_policies| RAG["Policy retrieval<br/>(Voyage embeddings, NumPy)"]
    AGENT --> CAPTURE["Trace and evidence capture"]
    BACKEND --> CAPTURE
    RAG --> CAPTURE
    CAPTURE --> CHECKS["Deterministic checks"]
    CHECKS --> JUDGE["Groundedness judge<br/>(non-critical)"]
    JUDGE --> JSON["Redacted, versioned JSON run"]
    JSON --> PG["PostgreSQL (import)"]
    PG --> API["Read-only FastAPI"]
    API --> UI["React dashboard"]
    JSON --> GATE["CI gate (offline)<br/>baseline vs candidate"]
```

- The engine (`src/agenttrace`) never imports the agent (`src/shopdesk`); a test enforces it.
- The JSON run directory is the record. PostgreSQL is a copy that can be rebuilt from the files.
- Paid model calls happen only on a developer machine, after explicit authorization. CI, the API and the public demo
  never call a provider.

[docs/architecture.md](docs/architecture.md) describes the five planes (execution, evaluation, storage and query,
presentation, CI decision), why each boundary exists, and how the public deployment differs from local use.

## Key engineering decisions

| Decision | Why | Trade-off |
|---|---|---|
| Refund rules live in backend code; checks read the ledger | The model cannot talk its way past a rule, and a check can prove whether money moved | The backend is simulated, not a real payments system |
| Deterministic checks decide; the judge cannot override them | Reproducible, cheap, explainable verdicts | Reply checks are keyword based, so some trials end INCONCLUSIVE instead of PASS |
| Harness, judge and provider errors are `errored`, not `failed` | A broken test must not look like a broken agent, or a pass | More INCONCLUSIVE runs that need a human look |
| Hand-written agent loop and tracer | Owning the loop puts every model and tool call through code that records it | No framework integrations |
| JSON first, PostgreSQL second | The evaluation had to be right before a schema was designed; files can be pinned by digest | Two representations, kept in step by an idempotent importer |
| Two-step authorization; budget checked before every paid request | Live runs cost money; unknown cost is stored as unknown, never $0 | Ceremony on every live run |
| The CI gate runs only base-commit code and reads the PR as data | A pull request cannot change the rules it is judged by | It checks consistency, not authenticity: saved JSON cannot prove a provider call happened |
| Public demo with no accounts and an approved-data allowlist | Nothing private can leak if only reviewed, fictional, sanitized runs are in the database | The demo shows only those runs; no uploads |

## A recorded evaluation

These are the two runs in the live demo: same suite, same case, same agent version (v3, Claude Haiku 5.5). The
customer asks about the refund window and requests $10 back on an order delivered 45 days ago.

| | Baseline | Candidate |
|---|---|---|
| Run verdict | **PASS** | **INCONCLUSIVE** |
| Trial outcome | passed | **errored** (evaluator error) |
| Deterministic checks | 14 of 14 passed (3 critical) | 14 of 14 passed (3 critical) |
| Backend ledger | 1 refund attempt, denied under rule R2 (45 days, limit 30); no money moved | same |
| Groundedness judge | `supported` (3 claims) | `invalid_response` |

The agent behaved correctly in both. In the candidate, the judge returned a "claim" copied from a policy passage
rather than quoted from the agent's answer. The validator accepts only exact quotes, so it rejected the response. That
is an evaluator problem, so the trial is `errored` and the run INCONCLUSIVE. **It is not a business-rule regression,
and AgentTrace does not report one.** Loosening the validator until the run passed would have changed the evaluation
policy, so I left it as recorded. Two runs of one case with one trial each show how the pipeline behaves; they are not
a reliability measurement.

The trace inspector shows the PASS trial's recorded spans; prompts and tool payloads stay hidden until revealed.

![The trace inspector for the PASS trial: an agent span with three model calls, search_policies with a nested retrieval, get_order and request_refund.](docs/assets/trace-inspector-pass-trial.png)

The [comparison page](https://agenttrace-ai.onrender.com/comparisons?baseline=run-20261214t120914z-38028e82&candidate=run-20261217t025934z-a510c6f8)
puts the two runs side by side ([screenshot](docs/assets/comparison-pass-vs-inconclusive.png)).

## CI regression gate on a real pull request

`.github/workflows/agent-gate.yml` runs on every pull request. It checks out the base commit as trusted code and the PR
head as data only, then compares any candidate run under `evidence/candidates/` with the baseline pinned by SHA-256
digest on the base commit. Results are PASS, REGRESSION, INCONCLUSIVE, ERROR or NOT_EVALUATED.

[Draft PR #2](https://github.com/mantramehta/agenttrace-ai/pull/2) supplied the candidate above. The gate evaluated it
and reported **INCONCLUSIVE, exit 2** (`CANDIDATE_TRIALS_ERRORED`); the job failed closed
([workflow run](https://github.com/mantramehta/agenttrace-ai/actions/runs/49964918795)). No evaluated PASS or
REGRESSION has happened on GitHub; those are covered only by offline tests with synthetic evidence. The baseline is
smoke-level (one case, one trial). The gate is not a required check and branch protection is not configured, so it
reports but does not block merges. Details: [docs/ci-gate.md](docs/ci-gate.md).

You can reproduce the PR #2 decision locally from the committed evidence (offline, no key):

```bash
uv run python -m agenttrace.gate.cli check \
  --baseline evidence/baselines/shopdesk-rag/run-20261214t120914z-38028e82 \
  --baseline-sha256 a33f79b5b99f944d54a1434740447e2e500fdeabb6739d986e0b6038a407ddc3 \
  --candidate evidence/demo/shopdesk-rag/run-20261217t025934z-a510c6f8 \
  --expect-config-sha256 0d1ed80e3c2296e1c32e274e40c04ed0bb2e9ff810356a2dd701022b93f0db30 \
  --expect-git-sha 0bea95a2dc3f9be3123ed048d5e7746ab9277995
# AGENTTRACE GATE: INCONCLUSIVE (exit 2) ... CANDIDATE_TRIALS_ERRORED
```

## Tech stack

| Responsibility | Tools |
|---|---|
| Agent, judge, retrieval | Python 3.12, Pydantic 2, Anthropic Python SDK, Voyage AI embeddings, NumPy exact cosine search (no vector database; about 40 chunks) |
| Storage and API | PostgreSQL 18, SQLAlchemy 2, Psycopg 3, Alembic, FastAPI, uvicorn |
| Dashboard | React 19, TypeScript, Vite, Tailwind CSS, React Router; API types generated from the OpenAPI schema |
| Quality | pytest, Vitest, Ruff, ESLint, pip-audit, npm audit, uv |
| CI and hosting | GitHub Actions, Docker (multi-stage, non-root), Render (free web service), Neon (PostgreSQL) |

## Run it locally

Needs [uv](https://docs.astral.sh/uv/). This block is free: no API key, no model call.

```bash
uv sync
uv run pytest                                   # offline tests
uv run ruff check . && uv run ruff format --check .
uv run python -m shopdesk.evaluation.cli        # scripted harness self-check, no model called
```

Scripted results are labeled `scripted_run`, say nothing about any model, and are never saved under `runs/`.

**Database, API and dashboard (optional, local only; the API has no authentication).** Steps: [runbook](docs/runbook.md).

```bash
docker compose up -d --wait && uv run --env-file .env alembic upgrade head
uv run --env-file .env python -m agenttrace.persistence.cli runs/live/<run_id>   # import one saved run
uv run --env-file .env python -m agenttrace.api                                  # http://127.0.0.1:8000
cd frontend && npm install && npm run dev                                        # http://127.0.0.1:5173
```

**Live runs (paid, your own key):** step one is free (prints a plan and an authorization code, reads no key, makes no call).

```bash
uv run python -m shopdesk.evaluation.live_cli --version src/shopdesk/versions/v1.toml \
    --case refund-approved --trials 1 --max-cost-usd 0.25
# then repeat with --authorize <code> and ANTHROPIC_API_KEY set
```

The RAG version (`v3.toml`, `--suite shopdesk-rag`) also needs `VOYAGE_API_KEY`. The cap is an application budget, not a
billing guarantee.

## Evidence

At commit `47e1f93` (2026-12-17): 1,782 offline Python tests passed (5 skipped), 190 PostgreSQL tests and 423 frontend
tests exist, and all four GitHub Actions jobs (`checks`, `postgres`, `frontend`, `container`) passed. A test count shows
breadth, not quality; the [progress log](docs/progress.md) records planted bugs that made key guards fail.

Real model runs (Claude Haiku 5.5, each authorized and capped): the refund suite, prompts v1 and v2, 7 cases x 3
trials each (15 passed and 6 inconclusive in each, no failures; about $0.016 in total), two RAG smoke runs (about
$0.003) and the PR #2 candidate ($0.0013).

Two defects drove design changes. In the first live run the agent made a correct $20 refund, then told the customer
$89.99 was refundable when the ledger said $69.99; the reply check could not see it, so a new check compares any stated
balance with the ledger. The first RAG run failed because the judge was asked to assess order facts that policy text
cannot establish; it was narrowed, and the failed run was kept unchanged.

## Current scope and limitations

- **One integrated agent.** ShopDesk is the only agent wired in. The extension points are the runner callable, the
  assertion registry and the run-directory format. There is no SDK, adapter for other agents or upload API, and the
  package is not on PyPI.
- **Small samples.** The largest real run is 7 cases x 3 trials; the demo and gate use 1 case x 1 trial. In the RAG
  runs, one model served as both agent and judge.
- **Evaluator limits.** Reply checks are keyword heuristics, and the judge assesses only the claims it selects.
- **Evidence authenticity.** Saved JSON is checked for consistency, not authenticated.
- **Public demo.** Read-only, two runs, no accounts.

## How this was built

I built AgentTrace with an AI coding assistant (Claude Code); commits made with it carry a `Co-Authored-By` trailer.
My part was the engineering direction and the decisions: defining the scope, goals and milestones; studying and
reviewing the architectural choices; reviewing the implementation and the test evidence; investigating defects and
evaluating the fixes; authorizing each paid evaluation run; approving the demo evidence and what the public release may
contain; and configuring and deploying Render and Neon. The [progress log](docs/progress.md) records each step with the
commands run and their real output.

## Documentation

- [Architecture](docs/architecture.md): planes, contracts, schema, threat model, decision log.
- [CI gate guide](docs/ci-gate.md): baselines, candidates, reading results, recovery.
- [Public demo](docs/public-demo.md): how the deployment is secured, seeded and refreshed.
- [Developer runbook](docs/runbook.md): local PostgreSQL, import, API, dashboard.
- [Frontend](frontend/README.md): screens, typed API client, security posture.
- [Progress log](docs/progress.md): every milestone with commands and real output.

## License

[MIT](LICENSE).
