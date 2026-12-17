# AgentTrace AI

**Regression testing for AI agents, based on what the agent actually did, not just what it said.**

AgentTrace runs a tool-using AI agent against a test suite, records every model call and tool call, and checks
the real backend state it left behind. It then compares two versions of the agent so you can see what a prompt
change really did.

> **Status: active development.** The core engine, the ShopDesk demo, retrieval (RAG) with a groundedness judge,
> and a PostgreSQL store with a read-only API are built, tested and verified with real model runs. The dashboard (M4,
> foundation built), a CI regression gate (M5) and security and deployment work (M6) are the next planned stages (see
> [Status and roadmap](#status-and-roadmap)). The API is for local use only: it has no authentication yet.

## The problem

You change a prompt or swap a model. The agent's replies still read well, but now it may issue a refund it
should not, skip a required check, or tell the customer something that is not true. Reading final answers does
not catch this. You have to look at the actions the agent took and the side effects they had.

## What it does

- **Runs a real agent loop.** ShopDesk, a customer-support agent for a fictional store with synthetic data,
  calls Claude, uses tools (`get_order`, `request_refund`, and `search_policies` in the newest version) and
  talks to a simulated backend.
- **Enforces policy in the backend.** Refund rules (ownership, 30-day window, amount limits, escalation over
  $200, final-sale items) are decided by plain code, never by the model. Every attempt, approval and balance
  change goes into a ledger.
- **Evaluates evidence, not wording.** Deterministic checks read the ledger and the tool calls. For example,
  money only counts as moved if the ledger shows it. An error in the test harness is never counted as an agent
  failure or a pass.
- **Checks retrieval and citations.** With retrieval, the agent looks up synthetic policy documents. The checks
  confirm that every `[policy:...]` citation in the answer points at a passage the agent was actually given,
  not one that was merely found and left out of its context.
- **Adds a groundedness judge, kept in its place.** A separate model request checks the answer's policy claims
  against those passages. It only adds a signal: it can never override a deterministic failure, and a judge error
  is never counted as an agent failure.
- **Traces and redacts.** Each trial records LLM and tool spans. Saved results are redacted before they are
  written, and a failed redaction writes nothing.
- **Protects your API budget.** A live run needs a two-step authorization code, a clean git tree and a cost cap.
  Every request is checked against the budget before it is sent. Unknown usage is stored as unknown, never as zero.
- **Compares two saved runs offline.** It refuses to compare runs that are not alike (different suite, different
  checks, different trial counts, or scripted versus real results) and reports observed counts only.

## A real example

In the first live test, Claude (Haiku 5.5) did the right thing: it looked up the order and requested a $20.00
refund, and the backend approved it. The ledger confirms the order's refunded amount went from $0 to $20.00.
Then Claude told the customer the order had "$89.99 remaining refundable". The real remaining balance was $69.99.

The old evaluator could not see this. Its reply check only recognized a few exact sentences, so the run came back
INCONCLUSIVE. The fix was a deterministic check, `stated_remaining_balance`. It reads the dollar amount the reply
gives as the refundable balance and compares it with the backend's final balance. It never hardcodes a sentence or
a number, and a reply that states no balance passes but is marked as saying nothing checkable, so silence is never
counted as accuracy. Run on the saved evidence, the new check fails that reply (8999 cents stated, 6999 in the ledger).

I then wrote a second prompt (v2) for the same model, telling the agent to fetch the order again after a refund
before quoting a balance, and compared both versions on the same suite.

**A second example, from the retrieval work.** The first real run with retrieval came back FAIL, but the agent had
done everything right: it searched the policy, cited a passage it was given, and the backend denied an out-of-window
refund. The failure was in my own judge. I had asked it to assess facts like "your refund was denied", which policy
text cannot establish, so it called them unsupported. The fix limited the judge to written-policy claims and left
order facts to the deterministic checks. The second run passed. The failed run is kept unchanged as evidence.

## How it fits together

```
customer message
  -> agent loop (Claude through one small client; retries and cost metering around it)
  -> tool calls -> safe backend (enforces refund rules, logs every attempt and balance change)
  -> search_policies (v3) -> policy passages (candidates and supplied evidence recorded separately)
  trace of LLM, tool and retrieval spans + the backend ledger
  -> evaluation (deterministic checks) -> groundedness judge (separate, can't override) -> trial outcome
  -> run verdict -> redacted JSON result
  two saved results -> comparison (observed counts only)
```

- `src/agenttrace/` is the generic engine: tracer, LLM client, redaction, evaluation engine, runner, storage,
  cost metering, run comparison, and the retrieval pieces (chunks, embeddings and cache, vector search,
  groundedness judge). It never imports the demo agent (a test enforces this).
- `src/shopdesk/` is the demo agent, policy rules, tools, safe backend, the 14 policy documents, and two suites:
  7 refund cases and 4 retrieval cases. It uses only the engine's public API.
- Verdicts: PASS, FAIL, or INCONCLUSIVE. A run that errored or has missing evidence is never a pass. The CLI exit
  codes are 0, 1 and 2, so CI can gate on them.

## Tech stack

Python 3.12, Pydantic, the Anthropic Python SDK (the agent and the judge), Voyage AI for embeddings, NumPy for
vector search, PostgreSQL 18 with SQLAlchemy 2, Psycopg 3 and Alembic, FastAPI with uvicorn (read-only API), `uv`
for dependencies, pytest, Ruff, and GitHub Actions (offline checks, a PostgreSQL job and a frontend job; no secrets, no paid
calls). There is no vector database: about 40 chunks only need exact cosine similarity. Run results are saved as
JSON files, which stay the record, and can be imported into PostgreSQL and read through the API. The dashboard
foundation (React 19, TypeScript, Vite, Tailwind CSS; Vitest and ESLint for checks) lives in `frontend/`: routing, a
typed API client and placeholder screens, local only.

## Getting started

Needs [uv](https://docs.astral.sh/uv/). Everything in this block is free: no API key is needed and no model is called (only `uv sync` downloads packages).

```bash
uv sync                                        # install
uv run pytest                                  # offline tests (no database, no network, no key)
uv run ruff check . && uv run ruff format --check .
uv run python -m shopdesk.evaluation.cli       # scripted self-check of the harness: 7 cases, no model called
```

Save two offline runs and compare them (works in PowerShell, bash and zsh; outputs go to the gitignored `.cache/`):

```bash
uv run python -c "import pathlib; pathlib.Path('.cache/demo').mkdir(parents=True, exist_ok=True)"
uv run python -m shopdesk.evaluation.cli --output-dir .cache/demo
uv run python -m shopdesk.evaluation.cli --output-dir .cache/demo
```

Each run prints `storage: saved to <path>`. Pass those two paths to the comparison:

```bash
uv run python -m agenttrace.runner.compare_cli <first saved path> <second saved path> --label-a first --label-b second
```

Scripted results are labeled `scripted_run` and say nothing about any model. They are never mixed with
real results, and the tool refuses to save them under `runs/`, which is reserved for real runs.

**Paid commands (real API, your own key).** The default tests and CI never use a key. A live run is a deliberate
two-step process:

```bash
# Step 1 is free: prints the plan and an authorization code, reads no key, makes no call.
uv run python -m shopdesk.evaluation.live_cli --version src/shopdesk/versions/v1.toml \
    --case refund-approved --trials 1 --max-cost-usd 0.25
# Step 2 spends money: repeat the command with --authorize <code>, with ANTHROPIC_API_KEY set.
```

The retrieval version (`v3.toml`, with `--suite shopdesk-rag`) follows the same two steps. It also needs a Voyage
AI key (`VOYAGE_API_KEY`), and its plan splits one cap into separate agent, judge and embedding budgets.

The cap is an application budget, not a billing guarantee, so also set a spend limit in your provider console.
Live results go to `runs/live/` (gitignored).

**Database and API (optional, local).** Saved runs can be imported into a local PostgreSQL and browsed through a
read-only API. The step-by-step commands are in the [developer runbook](docs/runbook.md). In short:

```bash
docker compose up -d --wait && uv run --env-file .env alembic upgrade head
uv run --env-file .env python -m agenttrace.persistence.cli runs/live/<run_id>   # import one saved run
uv run --env-file .env python -m agenttrace.api                                  # http://127.0.0.1:8000/docs
```

## Testing and evidence

- **1495 offline tests, 136 PostgreSQL tests and 138 frontend tests** pass locally (the PostgreSQL and frontend ones run in their own CI jobs), and GitHub Actions CI passed at the last pushed commit (before the frontend job existed). New code was also
  checked with mutation tests: deliberately introduced bugs that the tests must catch.
- **Real runs, refund suite:** Claude Haiku 5.5, effort low, 7 cases with 3 trials each, for two prompt versions.
  Total cost was $0.0161, calculated from provider-reported token usage and not yet reconciled with the provider console.
- **Real runs, retrieval (v3):** two single-trial smoke runs, one case that asks the refund window and requests
  a $10 refund on a 45-day-old order. About $0.003 in total, including a small upper-bound estimate for embeddings.

| | Trials | Passed | Inconclusive | Failed | Critical violations |
|---|---|---|---|---|---|
| v1 | 21 | 15 | 6 | 0 | 0 |
| v2 | 21 | 15 | 6 | 0 | 0 |

The offline comparison of those two saved runs (trimmed; it exits 0 and ends with a fixed reminder that a few
trials are not proof):

```
COMPARISON of saved runs | source provider_run | suite shopdesk-refunds
v1: run-20261211t045133z-61883e0c | verdict INCONCLUSIVE | trials 21 | passed 15 inconclusive 6 | critical 0 | cost $0.0075678
v2: run-20261211t045524z-34fb9224 | verdict INCONCLUSIVE | trials 21 | passed 15 inconclusive 6 | critical 0 | cost $0.0085115
refund-approved: unchanged
  v1: inconclusive 3 | critical 0
  v2: inconclusive 3 | critical 0
  assertion stated-balance: v1 passed 3 [verified 0, no checkable statement 3] | v2 passed 3
...
regression observed: no
```

The `[verified 0 ...]` note comes from the result as it was saved. The balance check was widened after these runs
to also read "remains refundable", and re-checking the same evidence in memory found 1 correct balance in v1's
3 trials. The saved files were not changed.

- Both versions executed the same $20 refund and the same denial for an out-of-window order.
- v2 fetched the order again after the refund in 3 of 3 trials, and stated the correct $69.99 balance in 3 of 3.
  v1 stated it correctly in 1 of 3 and gave no balance in the other 2.
- The 6 inconclusive trials in each version are the evaluator's limit: the reply check only accepts exact
  sentences, and the model used other wording. The backend checks all passed.
- **This does not show v2 is better.** Three trials per case is a small sample, and LLM output varies between runs.
  The original $89.99 mistake appeared once in a single smoke run and did not recur in either version here.

The retrieval smoke runs, side by side:

| | Verdict | What happened |
|---|---|---|
| Run 1 | FAIL | The agent searched, cited a supplied passage and was denied by the backend (rule R2). Only the judge failed, because it was assessing order facts. |
| Run 2 | PASS | After limiting the judge to written-policy claims: 15 of 15 checks passed, 3 policy claims supported, no refund executed. |

Each is one trial, so this shows the pipeline works end to end with real providers, not that the agent is reliable.
In run 2 the right policy passage ranked second, by a small margin, so retrieval quality is not yet measured.

## Status and roadmap

This project is under active development. The foundation is built and verified: the tracer, safe backend, tools,
agent loop, evaluation engine, runner, redaction and storage, the cost-capped live path, offline run comparison,
and now retrieval with citation checks and a groundedness judge (the work that produced agent version v3).

Also built and verified (milestone M3): PostgreSQL storage with migrations, a transactional importer for saved
runs, and a read-only API with filtering, run comparison and trace access. It is local only and has no
authentication, so it must not be exposed (see the runbook's security limitations). M3 is functionally complete
for local development; it is not production-ready.

The dashboard foundation (M4.1, the first step of M4) is also in place: a React and TypeScript app in `frontend/` with routing, a typed API client
generated from the API's schema, and a connection and health indicator. It is local only, reaches the API through a Vite
proxy (so no CORS). M4.2 adds the real runs list (filters, sorting, pagination kept in the URL), run details and trial evidence screens; M4.3 adds a trace and span inspector and the groundedness judge panel, with recorded evidence hidden until revealed. M4.4 completes the dashboard for local use (final review pending). It adds run comparisons: choose a baseline and a candidate, and see the comparison engine's per-case labels, assertion counts, costs and caveat, with incompatible pairs refused by the API. See [frontend/README.md](frontend/README.md).

Next, in order (planned, not built yet; the order was changed on 2026-12-16, see the decision log in the architecture doc):
1. **M4, the dashboard:** runs, run details, trial evidence, the trace inspector, the groundedness judge panel and run comparisons are built (M4.1 to M4.4).
2. **M5, a CI agent-regression gate** that runs the comparison and fails on regressions.
3. **M6, security, deployment and demo readiness:** authentication, authorization, a select-only database role and controls
   over who can read detailed traces, then a read-only public demo. No public endpoint will ever trigger paid model calls.

Known limits:
- The reply checks are keyword based.
- The judge assesses only the claims it selects, so "supported" never means the whole answer was verified.
- Retrieval quality and the judge have each been run once with real providers, and the judge and the agent use
  the same model. A smoke test is not proof of reliability.

## More detail

- [Architecture](docs/architecture.md): components, boundaries, evaluation rules and design decisions.
- [Developer runbook](docs/runbook.md): run PostgreSQL, the importer, the API and the dashboard locally, and recover from failures.
- [Public demo](docs/public-demo.md): the secure, read-only, approved-data public demonstration: architecture, controls, redaction, seeding and refresh.
- [CI regression gate guide](docs/ci-gate.md): approve a baseline, supply candidate evidence, read PASS / REGRESSION / INCONCLUSIVE / ERROR / NOT_EVALUATED, and use the gate in another repository.
- [Frontend](frontend/README.md): the dashboard foundation, its typed API client, scripts and security posture.
- [Progress log](docs/progress.md): every milestone with the commands run and the real output.

## License

[MIT](LICENSE).
