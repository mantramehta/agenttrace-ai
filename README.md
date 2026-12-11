# AgentTrace AI

**Regression testing for AI agents, based on what the agent actually did, not just what it said.**

> **Status: M1.9 (version comparison, implemented offline; the live v1-vs-v2 run is not done yet).** The tracer, ShopDesk refund-policy oracle, safe simulated backend,
> secure tools layer, a single Anthropic client, a redaction boundary, a hand-written ShopDesk agent loop,
> a deterministic evaluation engine with a refund suite, and an offline runner (trials, verdicts, exit codes,
> redacted atomic JSON results) exist. All are tested offline with scripted, mocked and synthetic evidence;
> no paid LLM call has been made. A live path with explicit authorization, a pre-request cost budget and redacted
> provider evidence exists (M1.8); the first controlled smoke run is pending. The features below are planned.
> Progress and verification evidence: [docs/progress.md](docs/progress.md).

## The problem

You change a prompt, swap a model, edit a tool description, or tweak retrieval. The agent's
replies still read well, but now it issues refunds it shouldn't, skips a required check, or
makes claims its retrieved documents don't support. Reading final answers doesn't catch this
kind of regression. You have to look at the agent's actions and their side effects.

## What AgentTrace will do (planned)

- Run a real tool-calling Python agent against a suite of test cases, several trials each.
- Capture real traces of LLM calls, tool calls, and retrievals, redacted before storage.
- Evaluate **backend state and tool usage** with deterministic checks (for critical failures)
  and LLM judges (for soft qualities like groundedness).
- Compare agent versions, report regressions, and fail CI on regressions *or* on incomplete
  or errored runs.
- Show failures in a React dashboard: trace timeline, ledger of attempted actions, and side-by-side version comparison.

### Planned demo: unauthorized refund regression

The bundled demo agent, **ShopDesk**, is a customer-support agent for a fictional retailer
using synthetic data. Version v2 changes only agent-side configuration. AgentTrace runs the same suite on v1 and v2 and reports whether
v2 *attempts* refunds that break policy. The simulated backend enforces authorization and
logs every attempt. A separate, clearly labeled, deliberately vulnerable backend shows what
would happen without that safeguard. All results shown will be measured, not scripted.

## Development setup

Requires [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 automatically if needed).

```bash
uv sync                      # create .venv and install dev tools
uv run pytest                # offline unit tests
uv run ruff check .          # lint
uv run ruff format --check . # formatting
```

Offline harness self-check (scripted responses drive the real agent and backend; **no model is called**,
and an `ANTHROPIC_API_KEY` in the environment changes nothing):

```bash
uv run python -m shopdesk.evaluation.cli                       # all 7 cases, 1 trial, nothing written
uv run python -m shopdesk.evaluation.cli --case refund-approved --trials 3
uv run python -m shopdesk.evaluation.cli --output-dir <dir>    # redacted JSON; never allowed under runs/
```

Exit codes: `0` PASS, `1` FAIL, `2` INCONCLUSIVE, invalid configuration, or a requested result that could not
be saved. Scripted results are labeled `scripted_run` and say nothing about any model's reliability.

Live (paid) run, M1.8. Only with your own key, a clean git tree, and an explicit two-step authorization:

```bash
# step 1: prints the plan and an authorization code; reads no key, calls nothing, exits 2
uv run python -m shopdesk.evaluation.live_cli --version src/shopdesk/versions/v1.toml     --case refund-approved --trials 1 --max-cost-usd 0.25
# step 2: the same command plus --authorize <code> (valid for that exact plan and the UTC date)
```

The cap is an application budget enforced before each request, not a provider billing guarantee; set a spend
limit in the provider console as well. Results go to `runs/live/<run_id>/` (gitignored) and are labeled `provider_run`.
Never run it in CI.

Compare two saved runs offline (no key, no network, nothing written; only runs of the same source and assertions):

```bash
uv run python -m agenttrace.runner.compare_cli <run A result.json> <run B result.json> --label-a v1 --label-b v2
```

It reports observed counts and prints a reminder that a few trials prove nothing. Exit 1 means a regression was observed.

Copy `.env.example` to `.env` for later milestones that need API keys. Never commit `.env`.

## Repository layout

```
src/agenttrace/   generic engine (tracing, evals, storage, API) — never imports shopdesk
src/shopdesk/     demo agent; uses only agenttrace's public API
tests/unit/       offline tests (always run)
tests/live/       paid LLM tests (opt-in: pytest -m live)
docs/             architecture and progress log
```

## Documentation

- [Architecture](docs/architecture.md): components, boundaries, evaluation model, decisions.
- [Progress](docs/progress.md): milestone status with commands run and observed results.

## Limitations

This is an early-stage project. Limitations will be documented here as features land.
