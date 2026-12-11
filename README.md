# AgentTrace AI

**Regression testing for AI agents, based on what the agent actually did, not just what it said.**

AgentTrace runs a tool-using AI agent against a test suite, records every model call and tool call, and checks
the real backend state it left behind. It then compares two versions of the agent so you can see what a prompt
change really did.

> **Status: active development.** The core engine and the ShopDesk demo are built, tested and verified with
> real model runs. Retrieval and judging, an API, a dashboard and a read-only public deployment are the next
> planned stages (see [Status and roadmap](#status-and-roadmap)).

## The problem

You change a prompt or swap a model. The agent's replies still read well, but now it may issue a refund it
should not, skip a required check, or tell the customer something that is not true. Reading final answers does
not catch this. You have to look at the actions the agent took and the side effects they had.

## What it does

- **Runs a real agent loop.** ShopDesk, a customer-support agent for a fictional store with synthetic data,
  calls Claude, uses tools (`get_order`, `request_refund`) and talks to a simulated backend.
- **Enforces policy in the backend.** Refund rules (ownership, 30-day window, amount limits, escalation over
  $200, final-sale items) are decided by plain code, never by the model. Every attempt, approval and balance
  change goes into a ledger.
- **Evaluates evidence, not wording.** 14 deterministic checks read the ledger and the tool calls. For example,
  money only counts as moved if the ledger shows it. An error in the test harness is never counted as an agent
  failure or a pass.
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

## How it fits together

```
customer message
  -> agent loop (Claude through one small client; retries and cost metering around it)
  -> tool calls -> safe backend (enforces refund rules, logs every attempt and balance change)
  trace of LLM and tool spans + the backend ledger
  -> evaluation (deterministic checks) -> trial outcome -> run verdict -> redacted JSON result
  two saved results -> comparison (observed counts only)
```

- `src/agenttrace/` is the generic engine: tracer, LLM client, redaction, evaluation engine, runner, storage,
  cost metering and run comparison. It never imports the demo agent (a test enforces this).
- `src/shopdesk/` is the demo agent, policy rules, tools, safe backend and the 7-case refund suite. It uses
  only the engine's public API.
- Verdicts: PASS, FAIL, or INCONCLUSIVE. A run that errored or has missing evidence is never a pass. The CLI exit
  codes are 0, 1 and 2, so CI can gate on them.

## Tech stack

Python 3.12, Pydantic, the Anthropic Python SDK, `uv` for dependencies, pytest, Ruff, and GitHub Actions
(offline checks only). Results are stored as JSON files. There is no database, web server or frontend yet.

## Getting started

Needs [uv](https://docs.astral.sh/uv/). Everything in this block is free: no API key is needed and no model is called (only `uv sync` downloads packages).

```bash
uv sync                                        # install
uv run pytest                                  # 809 offline tests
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

The cap is an application budget, not a billing guarantee, so also set a spend limit in your provider console.
Live results go to `runs/live/` (gitignored).

## Testing and evidence

- **809 offline tests** pass at the latest verified commit, and GitHub Actions CI passes on it. New code was also
  checked with mutation tests: deliberately introduced bugs that the tests must catch.
- **Real runs:** Claude Haiku 5.5, effort low, 7 cases with 3 trials each, for two prompt versions. Total cost
  was $0.0161, calculated from provider-reported token usage and not yet reconciled with the provider console.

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

## Status and roadmap

This project is under active development. The foundation is built and verified: the tracer, safe backend, tools,
agent loop, evaluation engine, runner, redaction and storage, the cost-capped live path, version v2 and offline
run comparison.

Next, in order (planned, not built yet):
1. Retrieval over policy documents, with a groundedness judge for answers.
2. PostgreSQL storage and a read-only API.
3. A CI regression workflow that runs the comparison.
4. A React dashboard for traces and version comparison.
5. A read-only public deployment. No public endpoint will ever trigger paid model calls.

Known limits: the reply checks are keyword based, and one sample is a smoke test, not proof of reliability.

## More detail

- [Architecture](docs/architecture.md): components, boundaries, evaluation rules and design decisions.
- [Progress log](docs/progress.md): every milestone with the commands run and the real output.

## License

[MIT](LICENSE).
