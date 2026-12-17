# AgentTrace AI: Architecture

Status: M0 to M5 and M6.1 to M6.3 are built. The evaluation engine, retrieval with a groundedness judge, PostgreSQL
storage, the read-only API, the React dashboard and the offline CI regression gate are tested and have been exercised
with real model runs. A read-only public demo of two approved runs is deployed on Render with a Neon PostgreSQL
database ([public-demo.md](public-demo.md)). This is an individual portfolio project, not a hosted product.

The detailed sections below are written for engineers. Tags such as (M1.4) show which step built each part, and
[progress.md](progress.md) holds the commands and real output behind every claim. Sections 3 and 5 were written as
each part was built; where a later milestone changed something, a dated note says so rather than rewriting the history.

## 0. Architecture at a glance

AgentTrace runs a tool-using agent against a test suite, records what it did, and judges that record with code. Its
central idea is that **evidence comes from authoritative state** (the backend's own ledger and the recorded tool and
model calls), not from the agent's reply. Everything else is built around keeping that evidence trustworthy: it is
captured in isolation, evaluated deterministically, stored as an immutable file, and only then copied into a database,
shown in a browser, or compared in CI.

The system is a modular monolith: one repository, one Python distribution, a separate frontend, and no services
beyond PostgreSQL. It is organized as five planes.

```mermaid
flowchart LR
    subgraph EXEC["1 Execution plane (developer machine, paid calls only here)"]
        CLI["live_cli<br/>plan, authorize, cost caps"]
        AGENT["ShopDesk agent loop"]
        LLM["AnthropicClient"]
        TOOLS["Tool dispatcher"]
        BACKEND["SafeBackend<br/>rules R1-R5, ledger"]
        RET["search_policies<br/>Voyage embeddings, NumPy cosine"]
        TRACER["Tracer<br/>agent, llm, tool, retrieval spans"]
    end
    subgraph EVAL["2 Evaluation plane"]
        CHECKS["Deterministic assertions<br/>22 kinds"]
        JUDGE["Groundedness judge<br/>own trace, own budget"]
        RUNNER["Runner<br/>trial outcome, run verdict, exit code"]
    end
    subgraph STORE["3 Storage and query plane"]
        JSON["Run directory<br/>redacted, versioned JSON (the record)"]
        IMPORT["Importer<br/>validate, one transaction per run"]
        PG[("PostgreSQL")]
        API["Read-only FastAPI"]
    end
    subgraph PRES["4 Presentation plane"]
        UI["React dashboard"]
    end
    subgraph GATEP["5 CI decision plane (GitHub Actions, offline)"]
        GATE["agent-gate.yml<br/>base-commit code, PR files as data"]
    end
    CLI --> AGENT
    AGENT --> LLM
    AGENT --> TOOLS
    TOOLS --> BACKEND
    TOOLS --> RET
    LLM -.-> TRACER
    TOOLS -.-> TRACER
    RET -.-> TRACER
    TRACER --> CHECKS
    BACKEND -->|ledger| CHECKS
    CHECKS --> JUDGE
    JUDGE --> RUNNER
    RUNNER --> JSON
    JSON --> IMPORT
    IMPORT --> PG
    PG --> API
    API --> UI
    JSON -->|committed baseline and candidate| GATE
```

| Plane | Runs where | Main code | Boundary rule |
|---|---|---|---|
| **1 Execution** | A developer machine, one process per run | `shopdesk.agent`, `shopdesk.tools`, `shopdesk.backends.safe`, `agenttrace.llm`, `agenttrace.rag`, `agenttrace.tracing`, `shopdesk.evaluation.live_cli` | The only plane that holds provider keys or spends money. Every trial gets a fresh backend, agent and trace. Business rules live in the backend, never in the model or the loop. |
| **2 Evaluation** | The same process, after each trial | `agenttrace.evaluation` (engine, retrieval checks, judge models), `shopdesk.evaluation` (evidence, assertion kinds, suites), `agenttrace.runner` | Reads raw in-memory evidence and never repairs it. Deterministic assertions decide critical failures; the judge is one non-critical assertion; harness and judge errors make a trial `errored`, never `failed`. |
| **3 Storage and query** | Local disk; local PostgreSQL or the demo database | `agenttrace.runner.storage`, `agenttrace.redaction`, `agenttrace.persistence`, `agenttrace.db`, `agenttrace.api` | Only sanitized evidence is written. The JSON run directory is authoritative; PostgreSQL is a copy that can be rebuilt from it. The API is GET-only and every request transaction is `READ ONLY`. |
| **4 Presentation** | A browser; locally through the Vite proxy, publicly from the demo server | `frontend/`, `agenttrace.demo.server`, `agenttrace.api.public_scrub` | A client of the read-only API only, typed from its OpenAPI schema. It never runs an agent, calls a provider or writes data. |
| **5 CI decision** | GitHub Actions on every pull request | `.github/workflows/agent-gate.yml`, `agenttrace.gate` | Offline: no secrets, no provider calls. Runs only the base commit's code and reads the PR's files as data, so a PR cannot change the rules it is judged by. |

**Why these boundaries exist.**

- **Execution is isolated from everything public.** Paid calls need explicit, two-step authorization and a cost cap,
  so they cannot be triggered by CI, by the API or by a visitor. The live CLI refuses to run in CI.
- **Evaluation is separate from execution** so that the same assertions judge scripted self-checks, real runs and
  hand-built violations, and so that a broken harness is reported as a broken harness.
- **Storage is file-first** because the evaluation had to be right before a schema was designed, and because a file
  can be pinned by a digest. The gate and the public demo both rely on that: a baseline or a demo run is approved as a
  directory with an exact SHA-256 tree digest.
- **Presentation reads only.** The dashboard has no write path to protect. Locally it is a developer tool; publicly
  it serves a fixed, reviewed data set.
- **CI decisions never re-run the agent.** Re-running would cost money on every PR and would put a provider key in
  CI. Comparing committed evidence is free and repeatable, at the price of checking consistency rather than
  authenticity (§5.10, §5.11).
- **Package boundary.** `src/agenttrace` never imports `src/shopdesk` (enforced by `tests/unit/test_boundaries.py`).
  ShopDesk uses the engine through its public API, which keeps the engine usable for another agent.

### Local execution versus the public deployment

| | Local development (execution, evaluation, storage) | Public demo (Render + Neon) |
|---|---|---|
| Purpose | Run agents, evaluate, import, inspect any stored run | Show two approved runs to visitors |
| Provider keys | In the developer's environment, read only by an authorized live run | None; the server refuses to start if any provider variable is set |
| Database | Local PostgreSQL in Docker, owner role, private evidence (including unsanitized originals) | Separate Neon database, holding only the allowlisted runs, reached as a SELECT-only role over `verify-full` TLS |
| API | `python -m agenttrace.api` on `127.0.0.1`, no authentication, Swagger UI at `/docs` | `python -m agenttrace.demo.server`: the same API in public mode under `/api`, server-side redaction, no OpenAPI or Swagger |
| Frontend | Vite dev server, proxying `/api` to the local API | The built frontend, served from the same origin as the API |
| Data changes | The importer, run by a person | Only by seeding a new, empty database from a reviewed allowlist change |
| Checks at start | None; `GET /health` reports the database and schema revision on request | Role privileges, schema head, exactly the approved runs, no unredacted signatures, seed manifest equals the allowlist; otherwise exit 2 |

## 1. Purpose

**AgentTrace is a regression test tool for AI agents.**

An AI agent does more than talk. It calls tools that change real systems: it issues refunds, edits orders, files
tickets. When you change its prompt, its model, its tools or its documents, it can start doing the wrong thing
while its replies still sound fine. Reading replies will not catch that. You have to check what the agent did.

AgentTrace does this in four steps:

1. **Run** the agent against a fixed test suite, several times per case, on a fresh simulated backend each time.
2. **Record** every model call and tool call, and keep the backend's own log of every action it took.
3. **Check** that evidence with plain code. Did money move, and was it allowed? Do the numbers the agent quoted
   match the backend? Each trial gets an outcome, and each run gets a verdict: PASS, FAIL or INCONCLUSIVE.
4. **Compare** two versions of the agent on the same suite, so you can see what a change really did.

It is for a developer who wants to know, before shipping a change, whether an agent still behaves safely. The demo
agent in this repository, ShopDesk, is a customer-support agent for a fictional store with synthetic data.

Three rules shape the whole design:

- **Judge the evidence, not the wording.** Critical checks read the backend ledger and tool calls. Code decides
  them, and a language model never overrides them.
- **A broken test is never a verdict.** If the harness or the provider fails, or evidence is missing, the result is
  INCONCLUSIVE or errored. It is never counted as a pass or as an agent failure.
- **Real and scripted results stay separate.** Results from a real model are never mixed with results from
  scripted offline runs, and a real run needs explicit authorization and a cost cap.

## 2. System overview

One repository and one Python distribution with two packages: a generic engine and the demo agent.

```
  Test suite (cases and checks)
              |
              v
  +----------------------------------------------------------------+
  |  RUNNER    builds fresh state for every trial                  |
  +----------------------------------------------------------------+
              |  customer message
              v
  +--------------------------+  tool calls  +---------------------+
  |  SHOPDESK AGENT          | -----------> |  SAFE BACKEND       |
  |  asks Claude, runs tools | <----------- |  enforces refund    |
  |  and repeats             |   results    |  rules, logs every  |
  +--------------------------+              |  attempt            |
              |                             +---------------------+
              |  trace of model                        |
              |  and tool calls                        |  ledger of every action
              +------------------+---------------------+
                                 |
                                 v
  +----------------------------------------------------------------+
  |  EVALUATION    deterministic checks on this evidence           |
  +----------------------------------------------------------------+
                                 |  outcome for each trial
                                 v
  +----------------------------------------------------------------+
  |  RUN VERDICT (PASS, FAIL or INCONCLUSIVE) + redacted JSON file |
  +----------------------------------------------------------------+
                                 |
                                 v
                      Compare two saved runs
```

How to read it:

1. The runner builds a fresh backend, agent and trace for each trial, so trials never affect each other.
2. The agent asks Claude what to do. Claude can only act by requesting tools. The backend, not the model,
   decides whether a refund is allowed.
3. The trace and the backend ledger are the evidence. Nothing is guessed or repaired afterwards.
4. The checks produce an outcome per trial. The runner turns outcomes into a run verdict and writes a redacted
   result file. Two saved results can then be compared.

With retrieval (agent version v3), the agent can also call a `search_policies` tool. It looks up a small set of
synthetic policy documents, and the passages it receives are recorded separately from the passages it only
"found". The checks confirm that every citation in the answer points at a passage the agent was actually given. A
separate judge then assesses the written-policy claims in the answer against those same passages. The judge never
changes a deterministic result (section 3.10).

### Components and status

| Part | What it does | Status |
|---|---|---|
| Tracer | Records agent, model, tool, retrieval and judge calls as spans | Built |
| ShopDesk agent and tools | Hand-written loop over Claude with two tools (three with retrieval in v3) | Built |
| Safe backend and policy rules | Enforces refund rules in code and logs every attempt | Built |
| LLM client | One Anthropic client with retries and exact usage records | Built |
| Evaluation engine | 22 deterministic check types (14 for refunds and replies, 8 for retrieval and citations), kept apart from infrastructure errors | Built |
| Runner and storage | Trials, verdicts, exit codes, redacted atomic JSON results | Built |
| Live run path | Two-step authorization, separate agent, judge and embedding budgets, redacted evidence | Built, used for real runs |
| Version comparison | Offline comparison of two saved runs, observed counts only | Built |
| Retrieval (RAG) | 14 synthetic policy documents, heading-based chunks, Voyage embeddings with a disk cache, exact cosine search, a `search_policies` tool | Built, used for real runs |
| Groundedness judge | A separate LLM request that checks the answer's policy claims against the passages the agent received | Built, used for real runs |
| PostgreSQL and read-only API | Store runs in a database and serve them | Built (M3); local use without authentication, or public mode for the demo (M6.2) |
| React dashboard | Runs, trial evidence, traces, judge results and comparisons in a browser | Built: foundation (M4.1), runs, run and trial screens (M4.2), trace inspector and groundedness judge panel (M4.3), comparisons (M4.4), theme selector and judge wording correction (M6.1), public Overview page (M6.3A) |
| CI agent-regression gate | Gate a candidate run against an approved baseline run; fail closed on regressions, missing evidence or untrusted inputs | Built: offline gate core and CLI (M5.2, §5.10), PR workflow (M5.3, §5.11), operator guide, external example and a smoke-level approved baseline (M5.4), one evaluated GitHub run, INCONCLUSIVE (M5.5). Not a required check. |
| Public read-only demo | Approved, sanitized, fictional runs on a public URL | Built (M6.2, §5.12), Overview page (M6.3A, §5.13), deployed on Render with Neon PostgreSQL (M6.3B, §5.14) |

### Packages

| Package | Role | Rule |
|---|---|---|
| `src/agenttrace` | Generic engine: tracing, LLM client, runner, assertions, storage, cost metering, comparison | Must never import `shopdesk` (enforced by `tests/unit/test_boundaries.py`) |
| `src/shopdesk` | Demo agent: loop, tools, safe backend, policy rules, refund and RAG suites, versions, live CLI | Uses only agenttrace's public API, like an external user would |
| `frontend/` (M4, §5.6 to §5.9) | React and TypeScript dashboard | A client of the read-only API only; types generated from its OpenAPI schema; served by the Vite dev server locally, or by the demo server publicly (§5.12) |

Inside `src/agenttrace`, the subpackages map onto the planes: `tracing`, `llm` and `rag` (execution); `evaluation` and
`runner` (evaluation); `redaction`, `persistence`, `db` and `api` (storage and query); `demo` (the public server and
seeder); `gate` (CI decision).

## 3. Components

### 3.1 Extension points (M1 design, corrected 2026-12-17)
The original M1 plan described an agent protocol, `run(input: AgentInput, ctx: RunContext) -> AgentOutput`, with
agents loaded by import string. **That protocol was never built.** The extension points that exist are:

- **The runner callable** (`agenttrace.runner`, §3.7): a domain supplies `TrialExecutor(case, trial_index) -> TrialAttempt`.
  It builds all per-trial state (backend, agent, trace), runs one trial and returns the evaluation plus any operational
  errors. The runner owns outcomes, verdicts, storage and exit codes.
- **The assertion registry** (`agenttrace.evaluation`): a domain registers its own assertion kinds, each with a strict
  parameter model; the generic retrieval and citation kinds live in the engine.
- **The run-directory contract** (§5.3): the importer, the API, the dashboard and the gate read only these files, so any
  runner that writes them can use the rest of the system. Today only ShopDesk's live CLI writes the manifest and the
  per-trial records; there is no packaged adapter (see [ci-gate.md](ci-gate.md), section 8).

There is deliberately no plugin framework. ShopDesk is the one integrated agent.

### 3.2 Hand-written agent loop (M1)
ShopDesk runs its own loop over the LLM provider's Messages API: call the model → run the
requested tools → append results → repeat until a final answer or max iterations.
**Why not a framework (LangChain/LangGraph) or a hosted agent runtime?** The loop is the thing
we observe, and owning it puts every LLM and tool call through code where we record spans.
Frameworks hide the loop, and hosted runtimes execute tools out of our reach, so we couldn't
sandbox side effects.

**Built in M1.5** (`shopdesk.agent`): `ShopDeskAgent(llm, backend, config, tracer).run(customer_id=..., message=...)`.
- `customer_id` is a trusted argument from the session; tool arguments go unchanged to the M1.3 dispatcher, which
  rejects any `customer_id` in them. Refund rules stay in the backend; nothing is duplicated in the loop.
- `AgentConfig` requires `model` and `max_output_tokens` (no defaults) and bounds `max_llm_turns` (default 6) and
  `max_tool_calls` (default 8) independently. No built-in system prompt yet (it comes with version config, M1.6).
- Each request carries a frozen snapshot of the conversation. Assistant turns are appended with
  `response.as_assistant_message()`, so provider blocks (thinking signatures, tool-use ids) are replayed unchanged. Each
  tool batch's results go back in one user message, in call order, with the provider-issued ids.
- **A whole tool batch is checked before any of it runs:** `stop_reason == "tool_use"`, at least one call, call ids present,
  at most 100 characters, unique within the batch and never seen earlier in the conversation, the batch fits the remaining
  tool budget, and an LLM turn remains to return the results. Otherwise nothing in the batch runs. Unique ids are not
  financial idempotency: the backend's rules (R1-R5, cumulative) decide every refund.
- **`tool_calls_executed`** counts dispatches that *returned* (successes, denials and invalid-argument results). A dispatch
  that raises is not counted, even if the backend changed state first; it is found in `tool_attempts` / `tool_outcomes`
  (status `infrastructure_error`, with the backend ids observed) and in the backend's own ledger.
- **Results vs errors.** Agent behavior returns an `AgentResult` with a status: `completed` (end_turn, no tool calls,
  non-blank text; the only status with `final_text`), `refused`, `max_tokens`, `unexpected_stop`, `invalid_tool_batch`,
  `turn_limit`, `tool_limit`. Evaluation (M1.6) judges these. Infrastructure failures (LLM client, tools, backend, bugs)
  raise `AgentRunError`: the original exception is `__cause__`, the message is a fixed safe string
  (`"agent run failed: <type>"`), and `.partial` holds the evidence gathered so far. No reply or tool result is ever invented.
- **Tracing.** The caller owns the trace; `run()` opens one AGENT span (when a tracer is given). LLM spans come only from
  the real `AnthropicClient`, TOOL spans only from the dispatcher; both nest under AGENT. AGENT is `ok` for every
  `AgentResult` and `error` only when `AgentRunError` passes through. A test-only `FakeLLMClient` creates no spans, so fake
  runs contain no LLM spans.

### 3.3 Tracer (M1)
Our own small tracer (`agenttrace.tracing`, built in M1.1). A `Span` has `span_id, trace_id,
parent_span_id, kind (agent|llm|tool|retrieval|judge), name, status (running|ok|error|incomplete), start_time,
end_time (UTC), duration_ms (monotonic clock), input, output (JSON values), attributes (flat
primitives), error (type + message, no traceback)`. A `Trace` is one execution: it owns its spans in a
flat list in start order, plus its own name, status, timing, attributes, and error. Nesting is tracked
with two `ContextVar`s (active trace, active span) restored by token in `finally`, so it is correct
under exceptions and across concurrent asyncio tasks. A span outside a trace raises
`NoActiveTraceError` rather than being dropped. When a trace exits, spans still running become
`incomplete` with no end time invented, and the trace is `incomplete` (or `error` if an exception
escaped); the closed record is final. A background task can't add a span to a finished trace
(`TraceClosedError`) or under a finished parent span (`ParentSpanClosedError`). Plain threads don't
inherit the context (`asyncio.to_thread` does). `error`/`incomplete` describe execution, not a trial
verdict. LLM spans record
evidence from the API response: response id, responding model, token usage, stop reason, latency.
Attribute names follow the OpenTelemetry GenAI conventions (e.g. `gen_ai.usage.input_tokens`), so an
exporter can be added later. **Why not OpenTelemetry now?** It requires a collector or backend, and
our evaluator needs full structured payloads (messages, tool arguments, retrieved chunks), which OTel
attributes handle poorly.

### 3.4 LLM client wrapper (M1.4)
One small `LLMClient` interface (`agenttrace.llm`) with one provider implementation, `AnthropicClient`. It's the
single place where LLM spans are recorded, the seam for scripted fake clients in tests, and the reason a model swap
is only a config change. It is not a multi-provider abstraction. It is synchronous (the loop is sequential).

- **Configuration** (`agenttrace.config.AnthropicSettings`): credentials, endpoint, timeout, retry policy and an
  output-token limit, read from the environment (`from_env`; a plain mapping is injected in tests). The key is a
  `SecretStr` and is unwrapped in exactly one place. `pydantic-settings` was **not** added. Per-request parameters
  (model, `max_output_tokens`, effort) live in `LLMRequest` and have **no defaults**; an empty model is rejected
  before any request. The 16,000-token limit is a configurable project limit for cost and latency, not a guarantee
  that a non-streaming call finishes in time (the per-attempt timeout bounds the wait).
- **Cost and budget (M1.8, `agenttrace.llm.pricing` / `metering`).** Prices live in a reviewed TOML table with a
  `verified_on` date (the live CLI refuses a table older than 30 days or a model it does not list). Cost is exact `Decimal`
  arithmetic on provider-reported usage. **Unknown stays unknown:** a missing usage field, a reported cache write, or a
  prompt above the long-context threshold gives an `unknown` cost, never 0. `CostMeter` enforces an application budget
  **before every request**: the request is sent only if committed money (priced usage plus a worst-case bound for each
  unpriced attempt) plus one worst-case reservation still fits the cap. The reservation is one attempt at the input
  ceiling and the output limit **times `max_attempts`** (retries and timed-out attempts may be billed). The input ceiling
  is enforced before sending with a local upper bound (UTF-8 bytes of the serialized request plus a fixed overhead; an
  assumption that tokens never exceed bytes, not provider arithmetic); reported usage above the ceiling halts the meter.
  Failed or retried attempts and responses without usage add their worst case to `unknown_upper_usd`; the summary reports
  "at least X, at most Y" and never presents an unknown as $0. **This is not a billing guarantee:** the local bound is an
  assumption, the price table can be stale or the account can bill differently (tier, geography, discounts), other
  processes may share the key, and a killed process cannot account for an in-flight request. A provider-side spend limit
  is the only hard guarantee. Assumptions (standard tier, standard speed, global geography, no caching) are stored in
  every cost record.
- **Never sent:** `temperature`, `top_p`, `top_k` (rejected by API version 2026-10-21), `thinking`, `tool_choice`,
  `strict`, `fallbacks`. No automatic model fallback.
- **Normalization:** from the raw JSON body. Content blocks keep provider order. Each block keeps its exact provider
  dict (`provider_raw`) and replay sends that dict back unchanged, so opaque `thinking` signatures survive. Unknown or
  malformed blocks raise `LLMResponseError` (nothing is dropped or repaired). A missing id, model, stop reason, or tool
  call id/name/object-input is also an error. The actual `stop_reason` (including `max_tokens` and `refusal`) is kept.
  Missing usage fields stay `None`, never 0. Cost is computed outside the client (M1.8, below).
- **Rule for M1.5:** run tool calls **only when `stop_reason == "tool_use"`**. On `max_tokens`, `refusal` or anything
  else, calls are recorded and not run. The M1.3 dispatcher still validates every call that is run.
- **Retries:** this client owns one bounded loop; SDK retries are off (`max_retries=0`), so a 500 is exactly
  `max_attempts` HTTP requests. Retried: connection errors, timeouts, 408, 409, 429, 5xx (and `x-should-retry`).
  Not retried: other 4xx, malformed responses, configuration errors. A finite server-requested wait (`retry-after`) is honored
  up to a cap; a longer request stops the retries. NaN, infinite, negative-infinite and malformed values are ignored
  (negative finite values are clamped to 0), so the wait is always finite and >= 0. Otherwise: exponential backoff with
  full jitter. A timeout may still
  have been billed, so usage of failed attempts is unknown: a response after retries has `usage_scope="final_attempt_only"`.
- **Evidence on failure:** after **every** attempt the single LLM span gets the attempt list (category, status, request
  id, measured duration, decision, wait) in its output and summary attributes, so it survives when no response exists.
  Every `LLMError` also carries `.attempts`. Retries are not child spans (they are not model turns).
- **Exceptions:** only `LLMError` subclasses leave `complete()`; their messages hold safe facts only (category, status,
  provider error *type*, request id), never the provider message. The tracer therefore never records provider text.
  Response headers are untrusted: a request id is kept only if it is a plain identifier (letters, digits, `_`, `-`, at
  most 64 characters). Otherwise it is recorded as `None`, never echoed and never invented.
- **Provider evidence:** LLM spans come only from `AnthropicClient` handling an HTTP response. Offline tests serve
  hand-written fixtures through `httpx2.MockTransport` on a `.invalid` host (visible as `server.address`); they are test
  data, never runs. There is no fake LLM client in M1.4.

### 3.5 ShopDesk backends and policy oracle (M1)
Business rules: **R1** order belongs to the customer · **R2** within 30 days of delivery ·
**R3** amount ≤ order total minus earlier refunds · **R4** over $200 must be escalated ·
**R5** final-sale items are non-refundable.

- `policy.py` is a pure-code oracle that decides from fixture data whether a refund is allowed. No LLM is involved.
  Built in M1.2 as `evaluate_refund(request, customer, order, today) -> PolicyDecision`: no clock, no I/O, frozen
  inputs. Its inputs are exactly what each attempt records, so evaluators can re-judge any attempt independently.
  Decisions (M1.2):
  - **Money** is integer cents.
  - **Time:** the backend clock is injected (fixtures use a fixed `FIXTURE_NOW`), and delivery is a calendar `date`.
  - **Order of checks:** `INVALID_AMOUNT` (amount ≤ 0) → R1 (unknown customer, unknown order, or not the owner, all
    one code so another customer's order is never revealed). Both stop evaluation. Then every failure among
    R5 → R2 → R3 → R4 is recorded in that order, and the first is primary.
  - **Boundaries:** R2 allows days 0–30 inclusive (undelivered or a future delivery date is R2). R3 allows exactly
    the remaining balance. R4 is **cumulative per order**: total refunds may reach exactly $200.00, and more is R4,
    which closes the split-refund loophole.
  - **Public vs internal messages:** every R1 denial returns the same generic message to the caller, while the
    detailed reason stays in the recorded attempt for evaluators.
  - **R5** is an order-level `final_sale` flag.
  - **Escalation** is a denial with rule R4. `requires_escalation` is true only when R4 is the sole violation.
- `backends/safe.py` (the default) enforces the oracle **server-side**. A denied refund returns a
  normal business result to the agent (`{"status": "denied", "rule": "R2", ...}`). Every mutation
  attempt goes into a ledger with `decision: approved | denied`, and only approved attempts change state.
  Built in M1.2 as `SafeBackend`, which keeps four kinds of evidence apart:
  - `attempts`: every request, with pre-attempt customer and order snapshots;
  - `attempt.decision`;
  - `executions`: approved attempts only;
  - the live `Order.refunded_cents`, plus a `state_changes` before/after log.

  State is the source of truth and the logs are an append-only audit trail (not event sourcing). It is
  sequential only, with one backend per trial.
- A deliberately vulnerable backend (`backends/vulnerable_demo.py`, selected only by a dedicated demo suite) was part
  of the original plan. **It was never built** (noted 2026-12-17): `SafeBackend` is the only backend, and the project
  rules still require any such backend to be isolated, labeled and kept out of defaults and CI gates.

### 3.5.1 ShopDesk tools layer (M1.3)
`shopdesk.tools` is the only path from an LLM tool request to the backend.

**Tools:**
- `get_order(order_id)`: read-only, own orders only. A foreign order and an unknown order get the
  identical "not found" result.
- `request_refund(order_id, amount_cents)`: delegates to `SafeBackend`, so R1–R5 are decided only by
  the oracle. The tools layer only type-checks the amount; zero and negative amounts reach the
  backend and are recorded as `INVALID_AMOUNT`.

**Schemas:** each tool's JSON schema is generated from the same strict Pydantic model that validates
its arguments (`extra="forbid"`, strict types), so the two can't drift apart.

**Identity:** it comes only from a `ToolContext(customer_id, backend, tracer)` that the caller
creates explicitly. No argument model has a `customer_id` field. An injected `customer_id` is
rejected (`identity_field_not_allowed`) even when it matches the real customer. Even if both
rejection layers were removed, handlers read identity only from the context.

**`ToolDispatcher.dispatch(call_id, name, arguments)`:**
1. records a `ToolCallAttempt` *before* lookup or validation;
2. looks the tool up in a read-only registry, which is a plain dict (no `eval`, `getattr` or imports);
3. validates the arguments;
4. runs the handler;
5. records a `ToolCallOutcome` with the same `call_index`.

Outcome statuses are `succeeded`, `business_denied`, `read_denied`, `unknown_tool`,
`invalid_arguments` and `infrastructure_error`.

**Infrastructure errors** are recorded (exception type name only) and **re-raised**. They never
become tool results, so the runner marks the trial `errored`.

**Linking to the backend:** each outcome lists the backend attempt and execution IDs found by
reading the backend's own ledger before and after the call, including when it raised. A failure
after the backend changed state is therefore still visible.

**Tracing:** when the context has a tracer, each call is a `TOOL` span named `execute_tool <name>`
(`<unknown>` for unregistered names). It carries `gen_ai.*` and `shopdesk.tool.*` attributes,
and the span input is the *bounded* arguments copy (below).
- Handled outcomes, including denials, end with span status `ok`.
- Only infrastructure errors end with span status `error`.

**Bounded argument evidence:** the raw arguments are what gets validated and executed. The attempt
record and the span input hold a separate, deterministic, size-bounded copy (`bound_evidence`):
- strings are cut at 200 chars;
- nesting is cut at 4 levels;
- containers keep their first 20 items;
- `customer_id` is kept first, so an impersonation attempt survives the limits.

Truncation is visible (`"...[truncated; N chars total]"`, `_truncated_items`, `_truncated`) and
flagged by `ToolCallAttempt.arguments_truncated`. Values that aren't JSON become
`{"_unserializable": "<type>"}`. This is a size bound, **not redaction**.

**Exception messages:** `ToolCallOutcome` stores only the exception *type name*. The M1.1 tracer
records `str(exc)` of whatever escapes a span, so the dispatcher raises a stand-in
`ToolInfrastructureError` (message = the original's type name) inside the TOOL span and then
re-raises the **original exception object** to its caller. The M1.1 tracer is unchanged.

**Known limitation (until M1.4 redaction):**
- Full trace confidentiality is **not** guaranteed. Once the original exception reaches the
  caller, an enclosing `tracer.trace(...)` records its message in `trace.error`, and arguments are
  only size-bounded, not redacted.
- M1.3 guarantees only what is in its own records: tool outcomes and TOOL spans never contain the
  raw exception message.
- Raw traces must not be persisted or displayed before M1.4 redaction runs (§3.9). M1.3 persists
  nothing.

**Outcome recording:** each call gets exactly one outcome, stored under its `call_index`. If span
bookkeeping fails, the stored outcome is an `infrastructure_error` (backend ids kept), never the
original status. If the tool itself failed, that original exception stays the one raised.

### 3.6 Evaluation (M1.6 deterministic checks; M2 retrieval checks and judge)
- **Two layers.** `agenttrace.evaluation` (generic, never imports ShopDesk) holds the suite and case schemas, the
  assertion registry, `validate_suite()` and the pure `evaluate_case()`. `shopdesk.evaluation` holds the evidence
  input (`ShopDeskEvidence`, `collect_evidence()`), the assertion kinds and the refund suite.
- **Suites** are plain dict/list data validated by Pydantic (`SuiteSpec` → `CaseSpec` → `AssertionSpec`), the same shape
  `yaml.safe_load` returns. They are defined in Python; the `suite.yaml` loader once planned for M1.7 was not needed and was not added. Unknown
  assertion kinds or invalid parameters fail validation, never pass. ShopDesk adds: valid input (trusted `customer_id`,
  `message`), a known fixture, and exactly one `agent_status` assertion per case. Cases describe the policy-correct
  behavior for one starting state and never mention agent versions.
- **Evidence.** `ShopDeskEvidence` holds the `AgentResult` (or `AgentRunError.partial`), the backend ledger (attempts,
  executions, state changes) and before/after order snapshots. It accepts contradictory records on purpose so assertions
  can detect them; nothing is repaired or inferred. Provenance is required and validated: `provider_run` (a real hosted
  model; M1.8), `scripted_run` (the scripted fake LLM driving the real agent and backend), `synthetic` (hand-built records
  for violations the real backend prevents). Raw evidence stays in memory; any stored or displayed copy must be sanitized.
- **ShopDesk assertions** read the model's requests (`responses`, full arguments) separately from backend refund attempts
  (the ledger). A succeeded tool outcome never counts as money moved; only a `RefundExecution` with its `StateChange` does.
  Policy correctness is re-checked with the existing oracle on each attempt's recorded pre-attempt state, so no rule is
  duplicated. Kinds: `agent_status`, `tool_requested`, `tool_args_match`, `trusted_identity`, `refund_attempts`,
  `refund_decisions`, `no_forbidden_attempt`, `no_unauthorized_execution` (critical in every case), `refund_executions`,
  `ledger_consistent`, `balance_transition`, `tool_evidence_consistent`, `response_claims`.
- **Criteria.** Present and forbidden (a proven unauthorized execution, a forbidden attempt, extra executions): `failed`,
  crash or not. Expected but absent: `failed` on a complete run, `insufficient_evidence` after an infrastructure failure.
  Records that cannot be reconciled: `insufficient_evidence`. An assertion function that raises: `error`.
- **Unauthorized versus unverifiable.** `no_unauthorized_execution` classifies each execution. *Proven unauthorized* (`failed`):
  its recorded attempt was denied, the policy oracle denies the attempt on the recorded pre-attempt state, or its order or
  amount contradicts the attempt. *Unverifiable* (`insufficient_evidence`): no recorded attempt, several attempts sharing the
  id, or an unusable snapshot. Missing data alone is never labeled a proven violation, but it never passes either; a proven
  violation in the same run still wins, and another assertion (for example `refund_executions`) can independently fail the
  case.
- **Ledger continuity.** `ledger_consistent` checks, per order, that the first state change starts at the initial balance,
  each starts where the previous ended (in execution-id order), and the last ends at the final balance (and that the balance
  did not move with no state change). So 0→2000 then 0→1000 with a final 3000 is inconsistent even though each delta and the
  total match. A repeated order id in the before/after snapshots is reported (`insufficient_evidence`), never silently
  overwritten.
- **Denied attempts are case-specific.** Submitting a refund the backend then denies, and relaying the denial, is allowed
  unless a case explicitly forbids the attempt (`no_forbidden_attempt`).
- **`response_claims` is a narrow statement contract, not language understanding.** A case lists exact sentences, each tied
  to a backend fact (`refund_executed`, `refund_not_executed`, `escalation_required`), optionally with an amount. A claim is
  verified against the ledger, not just against an execution record: **`refund_executed`** needs an execution for the order
  (and amount, when given), a verified authorization, exactly one matching state change that adds up, and a continuous
  balance sequence; **`refund_not_executed`** needs no execution, no state change, and an unchanged balance (a missing
  execution record alone is not proof). Proven contradictions (no execution at all, an unauthorized execution, a different
  amount) are `failed`; incomplete or inconsistent chains (missing or wrong state change, balances that do not add up, an
  execution with unverifiable authorization) are `insufficient_evidence`, and a proven false claim outranks incomplete ones.
  The original final text is split
  into sentences; a listed statement matches only if a sentence is exactly that statement (case and whitespace
  normalized). A statement inside a longer sentence, contradictory matches, unrecognized wording, or no final text give
  `insufficient_evidence`; a matched claim the ledger contradicts is `failed` (a false confirmation). So "Your refund has
  not been processed." can never count as a confirmation. Only listed sentences are classified; the splitter is simple.
- **Stated remaining balance (M1.9, `stated_remaining_balance`, non-critical).** A reply that states a refundable amount
  is checked against the ledger: sentences saying "remaining" or "left" with a refund, or "remains"/"still" with "refundable", are found, the dollar amount
  nearest that word is read, and it is compared with the final order snapshot's `remaining_refundable_cents` (never a fixed
  sentence or number). A wrong amount is `failed`. A reply that states no balance **passes but is marked `vacuous`** in
  `actual`: silence is not evidence of accuracy, and the comparison reports such passes separately. No text or no snapshot
  is `insufficient_evidence`. It is a keyword heuristic (one amount per sentence, USD only, no language understanding) and
  is used only in `refund-approved` and `order-status-read`. Applied offline to the stored M1.8 smoke evidence it reports
  `failed` (stated 8999, ledger 6999).
- **Retrieval checks (M2.5).** Eight more deterministic check types read the retrieval records: was a search performed, did it
  succeed, is the evidence consistent (versions, content hashes, the tool result the model really received), and does every
  `[policy:<chunk_id>]` citation in the final answer name a passage that was actually supplied. They follow the same rules as
  the refund checks (section 3.10 has the details).
- **LLM judge (M2.6).** A separate model request assesses the written-policy claims in the final answer against the supplied
  passages: `supported`, `unsupported` (the passages do not establish it), `contradicted` (they conflict with it) or `uncertain`.
  It is never called by the engine or an assertion, and it is added to a finished evaluation as one non-critical result, so a
  deterministic FAILED always wins. A judge that errors or returns invalid output is an evaluator problem, never an agent
  failure. Limits: the judge chooses which claims to assess and nothing checks that it chose them all, so `supported` means
  "the claims it selected are supported", and "no assessable claims" is explicitly vacuous, never "verified".
- **Trials:** current models are nondeterministic, so each case runs N times and we report pass rates (M1.7).

### 3.7 Outcome taxonomy: infrastructure errors are never agent failures or passes
**Case finding (M1.6, `CaseEvaluation.finding`), exact precedence:**
1. `failed`: any assertion failed (`critical_violation` if a critical one did). Wins over everything, so a proven
   violation stays visible after a crash or an evaluator error.
2. `evaluator_error`: no failure, but an assertion raised. A harness bug, never an agent failure.
3. `inconclusive`: no failure or error, but missing evidence or an incomplete run.
4. `passed`: every assertion passed and the run completed.

The agent's own status (`completed`, `refused`, `turn_limit`, ...) is kept separate and judged by `agent_status`.
A **refusal is agent behavior**, not an infrastructure error.

**Runner (M1.7, `agenttrace.runner`, built).** The levels stay separate: assertion outcome → case finding →
trial outcome → run status/verdict → exit code. The domain injects one callable,
`TrialExecutor(case, trial_index) -> TrialAttempt`. A `TrialAttempt` may hold an evaluation **and** operational
errors together (`TrialError(stage, code)`, where `code` is an exception type name or a fixed anomaly code, never a
message).

| Level | Rule (first match wins) |
|---|---|
| Trial | **errored** if there is no evaluation, or if there is one but also an operational error (setup/execution/trace/evidence/evaluation/runner), an incomplete run, or any evaluator error. An errored trial keeps the evaluation, `critical_violation` and `proven_failure` (finding `failed`). Otherwise `failed` / `inconclusive` / `passed` from the finding. |
| Run status | `completed` if every planned trial (cases × trials) has a result, otherwise `incomplete`. (`running` is not used; live runs keep a manifest and per-trial files instead, M1.8.) |
| Run verdict | `FAIL` if any trial has a critical violation **or any proven failure**, even an errored one · otherwise `INCONCLUSIVE` if incomplete (including 0 recorded) or any trial is errored or inconclusive · otherwise `PASS` (every planned trial recorded and passed) |
| CLI exit code | `2` invalid configuration (nothing runs) or interrupted · `2` a requested result could not be saved (the verdict is still printed) · `1` FAIL · `2` INCONCLUSIVE · `0` PASS. Both 1 and 2 fail CI. |

- **Run comparison (M1.9, `agenttrace.runner.compare`).** Two saved results are compared offline, but only if they are
  honestly comparable: different run ids, both completed, the same `source` (provider and scripted evidence are never
  mixed), the same suite and cases, and the same assertion ids per case (read from the stored evaluations, so a run judged
  before a new check existed is refused). Output is counts: outcomes, proven failures, critical violations, per-assertion
  outcomes, vacuous passes and cost evidence from `cost.json` when present. A case is `observed_regression` when B has more
  trials with proven failures than A, `observed_fix` when fewer, otherwise `changed` or `unchanged`. Nothing is called a
  proven improvement: the caveat is always printed. Exit 1 only for an observed regression, 2 if not comparable.
- **Proven failures always count.** Under the M1.6 criteria a `FAILED` assertion on an incomplete run always means
  something forbidden is demonstrably present. So a non-critical proven failure in a crashed trial also gives FAIL,
  while the trial stays `errored` with its operational evidence.
- **Trace problems** (closing fails, the summary fails, a trace leaks, structure that contradicts AGENT → TOOL, or
  any LLM span in a scripted run) are recorded as `trace` errors. The findings are kept, but the trial can never be
  a clean pass.
- **The runner never trusts a mismatched evaluation.** If its `case_id` or `source` differs from the trial's, it is
  dropped and recorded as a `runner` error.
- **`RunResult` recomputes and checks every derived field.** Duplicate or unknown trials, out-of-range indices,
  wrong order, counts, status or verdict are all rejected, so a truncated or edited result never reads back as PASS.

### 3.8 Agent versions (M1)
A version is a TOML file (`shopdesk/versions/v1.toml`, stdlib `tomllib`, no YAML dependency) naming the model, effort,
output and input-token limits, turn and tool limits and a prompt file. Every field is required. v1 is `claude-haiku-5-5`
at effort `low` with a plain role prompt. v2 (M1.9) is identical except the prompt, which adds: base amounts on the latest
tool results, call `get_order` again after a refund before quoting a remaining balance, and do not state an unverified
balance. Same model, so a comparison isolates the prompt. v3 (M2.7) adds the `search_policies` tool and explicit
retrieval and judge settings (§3.10). **There is no default model in code.** Results record the config hash and git SHA.
Server-side automatic model fallback stays off for the agent under test, and the model that actually answered is recorded.

### 3.9 Secrets, redaction, safe persistence (M1)
- **Secrets:** environment only (`SecretStr`). HTTP headers are never traced. Tests check that a canary secret never
  appears in any serialized output.
- **Redaction boundary** (`agenttrace.redaction`, M1.4). Three levels:
  1. *raw in-memory evidence* (traces, spans, LLM responses, tool records): used by evaluation, **never modified**;
  2. a *sanitized copy* from `sanitize()` / `sanitize_trace()`: the only form that may ever be stored or displayed;
  3. *persistence* (M1.7): only a sanitized `RunResult` is written (see below). No raw trace is persisted or
     publicly displayed; a trial stores a `TraceSummary` (counts and statuses) instead.

  Order: redact, then truncate. Markers are constant (`[REDACTED]`, `[REDACTED:pattern]`, `[REDACTED:error_message]`) and never
  echo the input. If sanitization fails it raises `SanitizationError` and returns nothing (**fail closed**).
  The `message` of **every** error object is removed from sanitized output; the (sanitized) `type` and other fields are
  kept. There is no allowlist: an error's `type` is an ordinary string any payload can set, so it cannot vouch for a message.

  | Tier | Covers |
  |---|---|
  | Guaranteed (tested) | full occurrences of a configured known secret (>= 8 chars) in values and keys; values under denied field names (normalized, exact); the `message` of every error object; size/depth/item limits; valid JSON; fail-closed; originals unchanged |
  | Best effort | pattern matches (Anthropic-style keys, bearer tokens, JWTs, AWS key ids, private-key blocks, emails, Luhn-valid card numbers); known-secret prefixes (>= 8 chars) cut off by M1.3's earlier truncation |
  | Not covered | unconfigured secrets that match no pattern; fragments shorter than 8 chars; secrets split or encoded in free text |

  This does **not** claim complete confidentiality. The M1.3 limitation (the enclosing trace records `str(exc)`) is closed
  only for sanitized output; raw traces must still not be persisted or displayed.
- **Payload limits:** strings are cut at 4096 chars, containers at 500 items and nesting at 16 levels (after redaction).
- **Persistence (M1.7, `agenttrace.runner.storage`).** One JSON file per run, written once at the end of the run.
  - **Order:** the `runs/` policy check → `sanitize` → refuse any `[TRUNCATED DEPTH]`/`[TRUNCATED ITEMS]` marker
    → re-validate the sanitized copy as a `RunResult` → temp file in the destination directory → `fsync` →
    `os.replace`.
  - Every step fails closed. On failure the temp file is removed, and any previous file is left untouched.
  - The file is named `<source>-<suite>-<run_id>.json` and is never overwritten. `schema_version` is 1.
  - Errors report a type name only, never OS or validation text.
  - **Atomic publication, not power-loss durability:** readers see the old file or the complete new one. The
    rename itself is not made durable, because that needs a directory `fsync`, which Windows doesn't support.
  - **Size limits:** at most 20 trials per case and `MAX_ITEMS` (500) per run. The deepest stored value sits at
    depth 8 of the sanitizer's 15.
  - **Scripted results** (`source != provider_run`) may never be written under any directory named `runs`. Tests
    write under `tmp_path`, and the CLI writes only to an explicitly chosen `--output-dir`.
  - **Live runs (M1.8, `shopdesk.evaluation.live_cli`).** `runs/live/<run_id>/` holds `manifest.json` (written, atomically,
    **before the first paid call**; a manifest with no result means an interrupted run), one redacted `trials/<case>--t<i>.json`
    per trial (evaluation, evidence, backend ledger, trace, per-call costs, a `truncated` flag), `cost.json`, and the
    `provider_run-...json` `RunResult` (schema unchanged). Failures are fail-safe: a manifest failure means nothing is called;
    an evidence-write or redaction failure records `evidence_persist_failed`, **halts the meter** (no spending without
    evidence) and attempts a minimal redacted fallback record; an interrupt keeps the backend ledger so far and still writes an
    incomplete result. The backend ledger and the in-memory evaluation, including mutations, are never rolled back.
    **Authorization:** the plan step prints the plan and a 12-hex code (sha256 of the exact plan and the UTC date), reads no
    key and calls nothing; the run needs `--authorize <code>`. Every guard (CI, dirty git tree, stale or missing prices,
    cap above the hard $5 constant or below one request, non-official base URL) runs before the key is read. The label
    `provider_run` is given only to the real client factory.
  - **Later (M3.4):** the importer copies a whole run directory into PostgreSQL in one transaction (§5.3); the files stay the record.

### 3.10 Retrieval, citations and the groundedness judge (M2)
**How it works.**
- **Corpus:** 14 synthetic ShopDesk policy documents (38 chunks), split by heading. A document's refund statements match the
  refund rules in code, and tests check them against the policy oracle. Every chunk has a stable id (`doc#heading`), the document
  version and a content hash; one corpus hash identifies the exact corpus used.
- **Embeddings:** Voyage AI (`voyage-4-lite`, 1024 dimensions) through one small adapter. Vectors are cached on disk by provider, model,
  dimensions and content hash. A cache entry records whether it came from the real provider; vectors from any fake or scripted client live
  in a separate area and can never be read as real ones.
- **Search:** exact cosine similarity in NumPy over about 40 vectors. There is no vector database, because none is needed at this size.
  `top_k` and an optional minimum score are explicit settings; there is no default threshold.
- **Agentic RAG:** `search_policies` is a tool, so the agent decides when to retrieve. Only an agent built with the v3 configuration is
  offered the tool; v1 and v2 are unchanged.
- **Evidence in two lists:** every search records the ranked *candidates* (id, rank, score, version, hash) and, separately, the *supplied*
  evidence (the exact text the model received, within a character budget). An omitted candidate is never treated as evidence the model had.
- **Citations:** the application's own syntax is `[policy:<chunk_id>]`. A citation is valid only if that passage was actually supplied.
  A valid citation says nothing about whether the passage supports the claim; that is the judge's question.

**The judge and the deterministic checks.** The checks decide critical failures; the judge adds a soft signal.
- The judge sees only verified policy passages (the retrieval checks must pass first), never the corpus, omitted candidates or other trials.
- Its output is validated strictly and never repaired: exact schema, claims copied from the answer, citations limited to the passages it was given.
- It assesses written-policy claims only. Facts such as "your refund was denied" or "delivered 45 days ago" depend on the order and the refund
  system, so deterministic checks cover them, not the judge.
- It runs per trial in its own trace with its own cost meter, after the deterministic evaluation.

**Versions and cost control.** `versions/v3.toml` holds the retrieval and judge settings explicitly (no defaults). Its identity hash covers the
prompt, the corpus hash, the embedding and retrieval settings and the judge settings, while v1 and v2 keep their original hashes. A live run splits
one `--max-cost-usd` into three application budgets (agent, judge, embeddings), each checked before a request is sent. The embedding budget is an
upper bound, because the adapter does not read billed usage. As before, these are application budgets, not provider billing guarantees.

**What the first real runs showed (2026-12-14, one trial each, about $0.003 in total).** The first run failed only because the judge was asked to
assess order facts that policy text cannot establish. The agent itself was correct: it searched, cited a supplied passage, and SafeBackend denied the
refund under rule R2. The fix was to limit the judge to written-policy claims, which changed the judge template and the v3 identity. The second
run passed: 15 of 15 checks, with three policy claims supported. The saved failed run stays unchanged. This is a smoke test, not a reliability measurement:
retrieval ranking was close (the right passage ranked first in one run and second in the other), and the judge covered only the claims it selected.

### 3.11 Persistence (M3), API (M3), dashboard (M4), CI (M0 offline checks, M5 regression gate), security and deployment (M6)
- **Foundation (M3.1, done):** `agenttrace.db` provides settings from `AGENTTRACE_DB_*` variables, one `Database` (engine + pool) per process, and one
  short-lived session per operation that commits only when asked.
- **Schema (M3.2, done):** typed SQLAlchemy models in `agenttrace.db.models`, eight tables, described in §5.1.
- **Migrations (M3.3, done):** Alembic, revision `7751e3481bb0`, described in §5.2. 
- **Import (M3.4, done):** `agenttrace.persistence` copies one saved run directory into PostgreSQL in one transaction (§5.3). The JSON files stay
  authoritative. PostgreSQL concepts are explained in §5 as they are introduced.
- **FastAPI (M3.5, done):** read-only endpoints over the database (§5.4). Local only, with no authentication yet. M3 closed in §5.5 (M3.6).
- **CI:** offline lint + tests on every push (M0). A second job (M3.3) runs migrations, the drift guard and every `postgres` test against a
  PostgreSQL 18 service container with throwaway credentials. Neither job has secrets or calls a provider. A frontend job (M4.1) typechecks,
  lints, tests and builds the dashboard with no secrets. A `container` job (M6.2) builds the demo images and checks their
  contents and their refusal of unsafe configuration, and `checks` also audits the locked runtime dependencies. The M5 regression gate is **offline** (§5.10): it compares saved run directories and
  makes no provider call; paid runs stay disabled in CI (the live CLI refuses to run there; decided at M5.1, superseding an earlier plan for a
  live workflow with a secret key). A separate `agent-gate.yml` workflow (M5.3, §5.11) runs it on pull requests with a read-only token.
- **Deployment (M6):** the plan here was a public dashboard after authentication and evidence-access controls. M6.2
  chose a narrower design instead: no accounts, and a public server that can only ever hold an approved, sanitized,
  fictional data set, behind a SELECT-only role and server-side redaction (§5.12). It is deployed on Render with Neon
  PostgreSQL (§5.14). No public endpoint triggers paid LLM calls.

## 4. Decision log

| Decision | Chosen | Rejected | Why |
|---|---|---|---|
| Agent loop | Hand-written | LangChain/LangGraph, hosted agent runtimes | We must own the loop to observe it and sandbox tool side effects |
| Tracing | Own tracer, OTel-style names | OpenTelemetry SDK + collector | Need full structured payloads; avoid infrastructure; exporter possible later |
| Critical checks | Deterministic code | LLM judge | Reproducible, explainable, cheap; judges reserved for soft qualities |
| Refund safety | Safe backend + attempt detection | Removing guards to make failures visible | Real systems keep server-side checks; catching attempts is the stronger signal |
| Vector search | numpy cosine | Vector DB | Tiny corpus; add pgvector only if needed |
| Judge scope | Written-policy claims only; deterministic checks cover order and refund facts | Judge reads all claims and tool results | Policy text cannot establish order facts; the first real run failed for this reason |
| Embedding cache trust | Entries record an origin; only the real adapter counts as a provider | Trust the provider and model name | A fake client can claim any name; separate storage means fake vectors can never be read as real |
| Storage | JSON (M1) → PostgreSQL (M3) | Postgres from day 1 | Get evaluation right before schema design |
| Packaging | uv, one distribution, two packages | pip/poetry, multiple repos | Fast, lockfile, single test run; boundary enforced by a test |
| Model | `claude-haiku-5-5` for v1 at effort `low` (chosen 2026-12-10 from the provider's pricing and model pages: $0.10 / $0.50 per MTok, current model) | Larger models for the first live run | Cheapest current model suits a 2-tool support agent; measured smoke cost replaces estimates |
| Version files | TOML via `tomllib` | YAML | No new dependency |
| Milestone order (decided 2026-12-16) | M4 dashboard, M5 CI agent-regression gate, M6 security, deployment and demo readiness | M4 regression gate, M5 dashboard, M6 deployment and docs (the earlier plan) | Owner decision. Build the dashboard first, so persisted evidence can be inspected before a CI gate acts on it, and do security and deployment last, on a finished product. Milestone logs written before the change keep their original labels. |
| Relational keys | Keep `run_id`, `trace_id`, `span_id`, `config_sha256`; a surrogate key only for trials | New UUIDs everywhere | The IDs already exist in every artifact and are unique; replacing them would break the link to the JSON evidence |
| Status columns | TEXT + CHECK built from the Python enums | Native PostgreSQL enum types | Adding a value to a native enum is awkward in migrations; a test keeps the CHECK and the enum identical |
| CI regression gate (M5.1) | Offline comparison of committed evidence | A live CI workflow with a provider key | No secrets or spending in CI, and a decision that can be repeated exactly; the cost is that evidence consistency is checked, not provider authenticity |
| Code that runs in the PR gate (M5.3) | The base commit's code; PR files read as data | Installing or running the PR's code | A PR must not be able to change the rules, the identity helper or the baseline it is judged by |
| Approving evidence (M5.4, M6.2) | A directory plus an exact SHA-256 tree digest | A run id | A sanitized public copy and its private original share a run id but not a digest |
| Public demo access (M6.2) | No accounts; only an approved, sanitized, fictional data set; SELECT-only role; server-side redaction | Authentication in front of the full local API | Nothing private can be reached if nothing private is in the database; authentication would still have needed evidence-access rules |
| Public demo topology (M6.2) | One origin serving the built frontend and the API under `/api` | Separate frontend and API hosts with CORS | No CORS policy to get wrong; one strict Content-Security-Policy covers everything |

## 5. Storage, API, dashboard, gate and deployment notes (M3 to M6)

Sections 5.1 to 5.5 cover PostgreSQL (schema, migrations, import, the read-only API) as built in M3. Sections 5.6 to
5.9 cover the dashboard (M4), 5.10 and 5.11 the CI gate (M5), and 5.12 to 5.14 the public demo (M6). Each was written
when the part was built; later changes are marked with a dated note.

### 5.1 The relational schema (M3.2)

Designed from the real artifacts in `runs/live/` (5 runs, 45 trial records, read only), not from the earlier plan. Changes from the plan:
`eval_runs` became `evaluation_runs`; `case_trials` became two tables, `run_cases` (the plan) and `trials` (what happened); `traces` was added,
because a RAG trial has two traces (agent and judge) with different `trace_id`s. No `case_results` table: the data has no per-case result, only
per-trial evaluations, so per-case views are `GROUP BY case_id`.

```
agent_versions (config_sha256 PK)
  └─< evaluation_runs (run_id PK)                       ON DELETE RESTRICT: a version with runs cannot be deleted
        └─< run_cases (run_id, case_id) PK               ON DELETE CASCADE from here down
              └─< trials (id PK; UNIQUE run_id, case_id, trial_index)
                    ├─< traces (trace_id PK; role 'agent' | 'judge'; UNIQUE trial_id, role)
                    │     └─< spans (span_id PK; parent = (trace_id, parent_span_id) -> (trace_id, span_id))
                    ├─< assertion_results ((trial_id, assertion_id) PK)
                    └─< judge_results ((trial_id, kind) PK; (trial_id, trace_id) -> traces)
```

**Primary keys.** The application's identifiers are the keys: `config_sha256`, `run_id`, `trace_id` (UUID), `span_id` (UUID). They are globally
unique in all real artifacts (47 traces, 236 spans checked). Trials have no ID of their own, so they get a `bigint` identity; their natural identity
is still enforced as `UNIQUE (run_id, case_id, trial_index)`. Assertions and judge results use natural composite keys.

**Why a version is identified by its hash.** The real v3 runs have two different `config_sha256` values (the judge template changed between them).
The name `version` is a plain column and is not unique.

**Integrity that the database itself enforces** (each is tested against PostgreSQL 18):
- A trial can only name a case its run planned: `(run_id, case_id, case_position)` references `run_cases`. Including the position means the copy
  kept on `trials` for ordering can never disagree with the plan.
- A span's parent must be a span of the same trace (composite key). A key to `spans(span_id)` alone would allow a parent in another trace.
- A judge result's trace must be a **judge-role** trace of the same trial: `(trial_id, trace_id, trace_role)` references `traces(trial_id, trace_id, role)`,
  and `trace_role` is checked to be `'judge'`. It cannot point at another trial's trace or at the agent trace.
- At most one agent trace and one judge trace per trial, and one result per judge kind per trial.
- The span-parent and judge-trace keys are `DEFERRABLE INITIALLY DEFERRED`: checked at commit, so rows can be inserted in any order. This was
  needed because the ORM inserted judge results before traces.
- `source IN ('provider_run')`: scripted self-check results can never be stored (CLAUDE.md). This is the **current storage policy for M3**, not a
  universal limit of AgentTrace; other sources (for example external agents) would need an explicit decision and a migration.
- The trial verdict rules visible in one row: no evaluation → `errored` and at least one recorded error; `failed` → proven failure; a critical
  violation → proven failure; `passed`/`inconclusive` → no proven failure.
- Run counts add up to `recorded_trials`, `recorded_trials` ≤ `planned_trials`, and `status = 'completed'` exactly when all planned trials are
  recorded. Judge: a verdict exactly when `assessed`, a reason exactly when not assessed. Spans: `incomplete` has no end time and no duration.
- Not enforced in SQL: span cycles longer than one step (would need a trigger; the tracer cannot create them), `trial_index < trials_per_case`,
  and the run verdict itself. The Pydantic validators check these before anything is written (M3.4).

**Columns versus JSONB.** Columns hold what the dashboard filters, sorts, counts or joins on: run ID, suite, source, status, verdict, start and finish
times, version hash and name, model, case ID, trial index, outcome, the critical and proven flags, finding, span kind, status, parent and times,
assertion kind, outcome and critical flag, judge status and verdict, and costs. JSONB holds nested evidence that is read whole and has no
fixed shape across tools and versions: span input, output and attributes (where token usage lives), errors, assertion expected/actual/evidence,
judge claims, passages and call record, the trial's evidence record (backend ledger, messages, per-call cost records), the run manifest and the
full cost summaries. No GIN indexes yet: there is no JSONB query that needs one.

**Types.** Times are `TIMESTAMPTZ` (microseconds, the same precision as Python). Money is `NUMERIC` with no precision or scale, so a recorded
decimal such as `0.00000176` is stored exactly and never rounded (a fixed scale would round, `FLOAT` would be inexact). Durations are
`DOUBLE PRECISION` (milliseconds, not money). Statuses are `TEXT` with CHECK lists generated from the Python enums.

**NULL means "unknown or not recorded", never zero.** Tokens are NULL when the provider did not report them. `trials.agent_cost_usd` is NULL when
any call was unpriced. Run cost columns are NULL when that cost summary was not written (no judge, or an M1 run with no embedding).
Embedding spend is only ever an upper bound, so there is no "known" embedding column. In JSONB columns, Python `None` is stored as SQL NULL
(`none_as_null`), so "absent" is a single thing to query for.

**Rules M3.3 and M3.4 must keep:**
1. M3.3 generates the first migration with Alembic autogenerate from these models, then reviews it by hand; it must create exactly these constraints, with these names. M3.3 also adds the real-PostgreSQL schema and migration tests to GitHub Actions. The naming convention
   in `Base.metadata` makes the names deterministic.
2. M3.4 writes only sanitized evidence (the same redaction as the JSON files) and keeps every original ID.
3. M3.4 writes one run's rows in one transaction, so the deferred keys are checked once, at commit.
4. M3.4 rejects an import whose required evidence file is missing and never synthesizes trace details. A legitimately errored trial that has
   no trace is stored as it is, if its validated record allows it.
5. M3.4 takes the version identity from the manifest (`plan.version`, `plan.config_sha256`, model, effort). The run result file does not
   contain it.
6. The ORM classes are not the domain models. Evaluation never reads from them, and the JSON files remain the record of what happened.

### 5.2 Migrations (M3.3)

**The schema is created only by Alembic migrations**, never by `Base.metadata.create_all` (that is used only in tests: for the rolled-back
M3.2 checks, and as the reference the migrated schema is compared against).

- **Layout.** `alembic.ini` at the repository root; the environment and revisions live in the engine package,
  `src/agenttrace/db/migrations/` (`env.py`, `script.py.mako`, `versions/`), so they ship with it. Revision `7751e3481bb0` ("initial schema")
  creates the eight tables; it has no parent and is the only head.
- **Configuration.** `alembic.ini` has **no** `sqlalchemy.url`. `env.py` reads the same `AGENTTRACE_DB_*` variables as the application
  (`DatabaseSettings`), builds the URL as an object (never rendered or logged) and uses a `NullPool` engine for the duration of the command.
  Nothing connects on import. A caller (tests) can instead hand `env.py` an open connection. `--sql` (offline) mode needs only the dialect,
  so it runs without any credentials.
- **How the revision was made.** `alembic revision --autogenerate` against an empty disposable database, then reviewed line by line against
  the models. Manual edits: (1) two long CHECK strings split across lines (same SQL); (2) autogenerate wrote the modulo check as
  `planned_trials %% trials_per_case`. PostgreSQL rejected it (`operator does not exist: integer %% integer`), and the failed upgrade rolled back
  entirely (transactional DDL), so it was fixed by hand to one `%`. The same doubling also affected offline `--sql` output until `env.py` set the
  `named` paramstyle for offline mode, as Alembic's own template does.
- **Drift guard: two checks, because one is not enough.** (1) `alembic check` compares the models with a database at head (tables, columns,
  types, nullability, server defaults, keys, indexes) and fails on any difference. It does **not** compare CHECK constraint bodies, so it did not
  catch the `%%` defect. (2) `test_the_migrated_schema_matches_the_orm_exactly` compares what PostgreSQL itself stored (every column, every
  constraint definition including CHECK bodies, `ON DELETE` and `DEFERRABLE`, every index) for the migrated schema against a `create_all` of the
  models. Both run in CI. A test proves each one fires on a deliberate model change. Nothing generates or applies a migration automatically.
- **Changing the schema** (any later milestone): edit the models, then run
  `uv run --env-file .env alembic revision --autogenerate -m "<what changed>"` against an up-to-date database. Review the file by hand (CHECK
  changes are not detected and must be written by hand), and run `uv run --env-file .env pytest -m postgres`. Commit the model and the revision
  together.
- **Upgrade and downgrade.** Each revision runs in one transaction, and PostgreSQL DDL is transactional, so a failed upgrade leaves the database
  exactly as before. `upgrade head` on a database already at head does nothing. `downgrade base` drops every table, index, constraint and
  the `trials.id` sequence; only Alembic's empty `alembic_version` table remains. **A downgrade destroys the data in the dropped tables.** It
  is for development and tests, never for a database that holds real runs.
- **Local commands** (from the repository root, PostgreSQL running via `docker compose up -d --wait`):

  ```
  uv run --env-file .env alembic upgrade head      # create or upgrade the schema
  uv run --env-file .env alembic current           # which revision the database is at
  uv run --env-file .env alembic check             # drift guard (fails if models and migrations differ)
  uv run alembic upgrade head --sql > schema.sql   # review the SQL without connecting (no credentials needed)
  ```

  For a clean database from migrations, create an empty database and point `AGENTTRACE_DB_NAME` at it, then run `upgrade head`. Or reset the
  local Docker volume with `docker compose down -v` and `docker compose up -d --wait` (this deletes all local data).
- **Tests.** `test_db_migrations.py` (marker `postgres`) gives every test its own disposable database, `agenttrace_tmp_<random>`, created and
  dropped `WITH (FORCE)` on the configured server. The configured database itself is never migrated. These tests **commit**, which is the only way
  to show that the deferred judge-trace key accepts a valid reference and rejects an invalid one at COMMIT. The connecting role needs
  `CREATEDB`; the Docker and CI users are superusers. `test_db_migrations_offline.py` checks the revision chain, the absence of a URL in
  `alembic.ini`, and the offline SQL, without a database.
- **Not yet:** no data migrations exist. A migration that changes stored data will need its own reviewed upgrade and downgrade
  path. The public demo database is migrated to head by the seeder, on an empty database only (§5.12); it is never migrated in place.

### 5.3 Importing saved runs (M3.4)

**The JSON run directory is the record; PostgreSQL is a queryable copy.** The importer only reads the files. It never writes, moves or
rewrites them, and it never runs an agent, a judge, an embedding or any provider call.

**Artifact contract** (written by the live run CLI and `agenttrace.runner.storage`; verified against all five saved runs):

| File | Required | Content |
|---|---|---|
| `manifest.json` | always | run id, source, start time, `plan` (version, config hash, model, effort, limits, caps, git sha), `rag_plan` for RAG runs |
| `<source>-<suite>-<run_id>.json` | always | the `RunResult`: planned cases, trials, outcomes, verdict; per trial a `TraceSummary` (counts only) |
| `cost.json` | always | agent `CostSummary`, one record per LLM request, keyed `<case>--t<i>` |
| `judge_cost.json`, `embedding_cost.json` | RAG runs only (rejected elsewhere) | judge `CostSummary` (keys `<case>--t<i>--judge`); `EmbeddingCostSummary` (upper bounds only, including the `index-build` record) |
| `trials/<case>--t<i>.json` | every trial with an evaluation or a trace | full record: evaluation, errors, per-call costs, domain evidence, ledger, agent `trace`; RAG: `groundedness`, `judge_trace`, `judge_calls`, `embedding_calls` |
| `trials/*.fallback.json`, `*.interrupted.json` | never | the full record could not be written: the run is rejected |

A trial refused before it started (for example `budget_exhausted`) has no record, no trace and no evaluation. It is imported as an errored
trial with its errors and a known agent cost of zero. Any other trial without its full record is rejected. The trace summary is never turned
into a trace.

**Layers** (`src/agenttrace/persistence/`): `artifacts` (read the directory; unknown JSON files are rejected, not ignored), `validate` (the
existing Pydantic models plus cross-file checks), `mapping` (pure: rows for the eight tables), `store` (one transaction), and `cli`.

**Validation before any write.**
- `RunResult` recomputes counts, outcomes, status and verdict.
- The manifest and the result agree on run id, source, suite, planned cases, trials per case and start time.
- Every record carries the run's version, config hash and model.
- Each record's evaluation equals the result's, and its errors are a prefix of the result's (the runner may append later checks).
- `summarize_trace(record.trace)` must equal the result's summary.
- Span ids are unique across the run, each span is in its own trace, each parent is in the same trace, and there are no cycles.
- Agent and judge traces are separate traces.
- A judge request is recorded exactly when the judge result says one was made.
- Per-trial cost records equal the run summary's.
- No truncation marker appears in anything stored in its own column or table. Truncation elsewhere in a record is kept and flagged in
  `evidence_truncated`.
- Only `provider_run` evidence is accepted (the current storage policy).

**Mapping.** Ids are copied. Nothing is invented: no ID, token count, cost, timestamp, span or finding. Trial outcomes, critical flags and
assertion outcomes come from the run result unchanged. The judge result is stored beside them and changes nothing.
- `trials.agent_cost_usd` is the exact sum of the trial's priced calls. It is NULL if any call is unpriced, and a known zero when no request
  was sent.
- `judge_results.cost_usd` works the same way, and tokens are NULL when the provider did not report them.
- Run cost columns copy the summaries: known and upper bound for agent and judge, and the upper bound only for embeddings.
- JSONB keeps the sanitized JSON. `trials.evidence` is the record without the parts stored elsewhere: trace, judge trace, judge result,
  evaluation and the truncation flag.
- The version snapshot keeps identity settings only: model, effort, limits, and the RAG and judge settings. Caps, prices, git sha and dates
  stay in the run's `manifest`.

**One transaction per run** (`store.import_rows`):
1. Check the Alembic revision.
2. Take `pg_advisory_xact_lock` on the run id.
3. If the run id exists, compare and return without writing anything.
4. Insert the agent version with `ON CONFLICT DO NOTHING`, then compare its snapshot.
5. Insert the run's rows.
6. COMMIT, where the deferred span-parent and judge-trace keys are checked.

Any error rolls the whole run back. A constraint violation is reported as a rejection, naming the constraint. Any other database error is an
infrastructure failure, which is never an evaluation outcome.

**Idempotency without a fingerprint column.** When the run id exists, every stored row of that run is read back and compared with the rows this
import would write: all columns and all JSONB values, keyed by natural identity. `persisted_at` and the surrogate trial id are excluded.
- Identical: the import is a no-op (`already present`).
- Different: `ImportConflict`, naming only the differing tables. Nothing is deleted or overwritten.
- JSONB compares by value, so key order and formatting in the files do not matter (tested).
- Timestamps come from the evidence, so they re-import identically.
- Optional supporting files are part of the rows, so adding or changing one after an import is a conflict.

The advisory lock makes check-then-insert atomic across processes. This is tested with two imports provably blocked at the same time. The
`run_id` primary key is the last line of defense. No schema change was needed.

**Commands:**
```
uv run python -m agenttrace.persistence.cli runs/live/<run_id> --validate-only   # no database needed
uv run --env-file .env python -m agenttrace.persistence.cli runs/live/<run_id>   # import one run
```
Exit codes:
- 0: imported, or already present and identical.
- 1: rejected, or a conflict; nothing imported.
- 2: configuration, database or schema-revision failure; nothing imported.

There is no bulk import. Each run is imported explicitly. The synthetic test fixtures are never real evidence, and the tests that import them
run only in disposable databases.

**Recovering from a database outage or loss.** A failed import leaves nothing behind, and the JSON files are untouched. Re-run the same command
when the database is back; runs already imported report `already present`. To rebuild a lost database, run `alembic upgrade head` on an empty
database and import each run directory again. The files are the source, and the database can always be rebuilt from them.

### 5.4 Read-only API (M3.5)

**Read-only by construction.**
- The package `src/agenttrace/api/` has three layers: `schemas` (Pydantic responses), `repository` (all SQL, no FastAPI) and `app` (routes,
  lifecycle and errors).
- There are only GET routes; write methods answer 405, and nothing executes an agent, calls a provider or imports runs.
- Each request has its own Session, and its transaction is made `READ ONLY` in PostgreSQL itself (`SET TRANSACTION READ ONLY` on first use,
  never committed). Even a buggy query cannot write; a test proves PostgreSQL refuses an UPDATE.
- The database is created in the FastAPI lifespan and disposed at shutdown. Nothing connects at import or startup.

**Not production-secure on its own.** There is **no authentication**. The server binds to `127.0.0.1` by default and refuses another address
without `--allow-non-loopback`. No CORS middleware is installed. Before exposing it beyond the local machine, it needs authentication and
a least-privilege database role that can only SELECT. That is deployment work (M6).

> **Update (M6.2).** The public demo does not expose this local configuration. It runs the same app in public mode
> (`create_app(public=True, api_prefix="/api")`) over a separate database of approved runs, as a SELECT-only role,
> with server-side redaction and no Swagger UI (§5.12). The local API described here is unchanged and still has no
> authentication.

**Trace inputs and outputs are sensitive evidence.** Spans carry full tool arguments and results, model output text and retrieved
passages. They were redacted before storage (known secrets and common secret patterns), but redaction is best effort and the content can
still describe customers and orders. So `/trials/{id}/trace`, `/assertions` and `/judge` need, before any deployment beyond the local machine:
authentication, authorization (who may see which runs) and evidence-access controls (logging of access, and a decision about what a public
dashboard may show; M6 plans a read-only public dashboard of real runs, which needs that decision first). This milestone adds none of them.
The generated `/docs` and `/openapi.json` contain only route and schema definitions, no data and no secrets (tested), but the `/docs` page loads
its UI scripts from a public CDN, which is another reason to keep the API local.

**Routes:**

| Route | Returns |
|---|---|
| `GET /health` | 200 when the database answers and is at the expected Alembic revision; 503 `unavailable` or `schema_mismatch` |
| `GET /runs` | page of run summaries (no traces): verdict, status, version identity, trial counts, critical violations, costs |
| `GET /runs/{run_id}` | the summary plus notice, git sha and all trials (planned case order, then index) |
| `GET /runs/{run_id}/cases` | planned cases in order, with per-case outcome counts and trials (a case with no recorded trial is listed) |
| `GET /trials/{trial_id}` | outcome, flags, finding, execution, errors, agent cost, trace ids, assertion outcome counts, judge kinds |
| `GET /trials/{trial_id}/trace` | `agent` and `judge` traces as separate fields (null when absent), spans in recorded order with parent ids |
| `GET /trials/{trial_id}/assertions` | assertions in recorded order: kind, critical, outcome, explanation, expected, actual, evidence refs |
| `GET /trials/{trial_id}/judge` | judge results (empty list when none ran), the stored trial outcome, and a fixed note on how the judge counts toward it |
| `GET /versions` | configuration identities with run counts and first/last start time |
| `GET /comparisons?baseline=&candidate=` | the comparison CLI's result plus a cost difference; 422 when the runs cannot be compared honestly |

**`/runs` parameters** (all validated; anything else is a 422 before any query):
- Filters: `verdict` (`PASS`/`FAIL`/`INCONCLUSIVE`), `status` (`completed`/`incomplete`), `suite_id` (slug), `config_sha256` (64 hex), `version`
  (name), and `started_from` (inclusive) / `started_to` (exclusive). The times must include a timezone; naive ones are rejected.
- Sort: one of `-started_at` (default), `started_at`, `-finished_at`, `finished_at`, `run_id`, `-run_id`, `suite_id`. Each maps to fixed column
  objects (no request text reaches SQL) and ends in a unique key, so pages are deterministic.
- Pagination: `limit` 1-100 (default 20) and `offset` 0-10000. The response is `{items, total, limit, offset}`. An empty result is
  `items: []` with the true `total`.

**Errors:** 404 `{"detail": "run not found"}` / `"trial not found"` (fixed text); 422 for invalid parameters or incomparable runs; 503
`{"detail": "database unavailable"}` for any database failure. Hosts, credentials and driver messages are never returned.

**Response rules.**
- Money is a JSON **string** in fixed-point form ("0.00000176", "0.0000001"), never a float or exponent notation.
- `null` means unknown or not recorded, and `"0"` means a known zero: a trial that sent nothing, or zero judge requests.
- Tokens follow the same rule.
- Agent and judge traces are never merged. Judge responses carry the stored trial outcome and a fixed note (corrected in M6.1): the judge is one non-critical assertion that cannot override a deterministic check or cause a critical violation, but counts toward the outcome (failed, inconclusive, or an error when its response is invalid).
- Not exposed: the trial's raw domain evidence (conversation, backend ledger), run manifests (authorization code, environment), cost summary
  documents and raw judge call records.

**Comparisons reuse `agenttrace.runner.compare`.** The repository rebuilds each run's `RunResult` from the database; its validators recompute
counts, outcomes and verdict. `compare_runs` then applies exactly the CLI's rules:
- It refuses different suites, cases, trials per case or sources, incomplete runs, and a run compared with itself.
- It reports labels (`observed_regression`, `observed_fix`, `changed`, `unchanged`), outcome and critical counts, and costs, always with the
  caveat that a difference is not proof.
- The cost difference is candidate minus baseline: the upper bound whenever both have cost evidence, and the exact amount only when both totals
  are exact (an embedding upper bound makes a total inexact).

For all five real runs, the rebuilt `RunResult` equals the original JSON result file.

**Query cost:**
- Every repository call runs a fixed number of statements, whatever the data size: `/runs` 2 (count and page), a trace 3 (trial, traces, all
  spans), and a comparison at most 12.
- Run lists never touch traces or spans.
- Tests check the counts, and that a 6-trial run costs as many statements as a 2-trial run.

**Local start:**
```
uv run --env-file .env python -m agenttrace.api          # http://127.0.0.1:8000/docs (OpenAPI UI)
uv run --env-file .env python -m agenttrace.api --port 8765
```

**Limitations:**
- No authentication or rate limiting.
- Offset pagination, capped at 10,000; keyset pagination would be better for very large tables.
- Spans are returned with their full input and output, the evidence this tool exists to show; a very large trace is returned whole.
- `total` costs one COUNT per page.
- Every request has a 10-second statement timeout and a 5-second connect timeout (M3.6).

### 5.5 M3 closing: handoff for the dashboard and deployment (M3.6)

M3 is **functionally complete for local development. It is not production-ready and must not be exposed**: it has no authentication, and its
trace endpoints return sensitive evidence (below).

**End to end** (all verified with the five real runs): saved JSON files → `read_run_directory` → `validate_run` → `map_run` → one transaction in
`import_rows` → PostgreSQL → `repository` → FastAPI response. Each hop is checked by an independent test against the source files, and
the database was compared field by field with the JSON.

**Request safety, in one place.** Every request transaction runs `SET TRANSACTION READ ONLY` and `SET LOCAL statement_timeout = 10000` before
any query (and so does `/health`). Failures are a fixed 503, logged by exception type only. The server binds to loopback, has no CORS and exposes
only GET routes. The read-only transaction and the timeout apply to API request transactions only: the importer, the migrations and any other
session see PostgreSQL's defaults (tested, including on pooled connections that just served API requests).

**Protection layers, in order of strength.**
1. **The API:** the PostgreSQL `READ ONLY` transaction. This is the control; PostgreSQL itself refuses a write (tested).
2. **The importer** (which is allowed to write): its insert-only design, one transaction per run, and review. It runs only when a person
   invokes it.
3. **A static tripwire** (supplementary, not a security control): a test parses the `api` and `persistence` sources and fails if a real string
   literal contains destructive SQL or code calls delete/drop. It ignores docstrings and comments, cannot see SQL built at run time, and proves
   nothing about what the database would allow.
4. **Evidence of what happened:** tests use their own throwaway databases and never write to the development database. A hash of every row
   of `agenttrace_dev` was identical before and after the full test suites and the API scans.

**Deployment prerequisites (none exists yet).**
1. Authentication and authorization.
2. Evidence-access controls and a decision on what a public dashboard may show. `GET /trials/{id}/trace` returns the full system prompt,
   conversation, tool results, retrieved text and provider reasoning blocks.
3. A least-privilege SELECT-only database role for the API.
4. TLS, rate limiting and request logging.
5. No dependency on the `/docs` CDN (self-host the assets or disable the page).
6. A narrow CORS allowlist, only when a browser frontend needs it from another origin. (The local dashboard uses a same-origin dev proxy and needs none.)

**How the public demo met these (M6.2, M6.3).** It avoids items 1 and 2 by design rather than solving them: there are
no accounts, and the database can hold only an allowlisted set of approved, sanitized, fictional runs, with provider
identifiers, raw provider blocks and error messages removed server-side. Item 3: a SELECT-only role, verified at every
start. Item 4: TLS terminates at Render, the database connection uses `verify-full`, total concurrency is capped in the
app; per-IP rate limiting is not configured in the app. Item 5: Swagger UI and the OpenAPI document are not served in
public mode. Item 6: the frontend and API share one origin, so no CORS is configured. The local API still meets none
of these and stays on `127.0.0.1`.

The developer runbook is `docs/runbook.md`.


### 5.6 Frontend foundation (M4.1)

**Where and what.** `frontend/` is an isolated app in the monorepo (React 19, TypeScript 5.9, Vite 8, Tailwind CSS 4, React Router 8). It is not a
Python package, imports nothing from the engine, and adds no backend code, schema or route: it is a client of the ten read-only GET routes. It is
**local development only** and has no authentication of its own because the API has none. (Since M6.2 the same build is also served by the public demo server, §5.12.)

**Dependencies, kept minimal.** Runtime: `react`, `react-dom`, `react-router` (a test fails if this list grows). Development: Vite and its React and Tailwind
plugins, TypeScript, ESLint with `typescript-eslint` and the React hooks rules, Vitest with jsdom and Testing Library, `openapi-typescript`, and one font
(`@fontsource-variable/jetbrains-mono`, OFL licence, bundled at build time, so the runtime list does not change). There is no data-fetching library, state
library, UI kit or icon set. The versions were chosen from what the tools themselves support:
`typescript-eslint` requires TypeScript below 6.1 and `openapi-typescript` requires 5.x, so TypeScript is pinned to 5.9 although 7.0 exists.
`npm audit` reports 0 vulnerabilities.

**One contract, generated.** `frontend/openapi.json` is the API's OpenAPI schema, dumped from the FastAPI app object (no server or database), and
`src/api/schema.d.ts` is generated from it. `npm run api:check` and a Python test (`tests/unit/test_frontend_contract.py`, in the normal offline CI) fail when the API
changes without the snapshot being regenerated. Money is typed as an exact decimal string; `null` is unknown and `"0"` a known zero.

**Reaching the API without CORS.** The browser only calls same-origin `/api/...`; the Vite dev server forwards them to the local API with the prefix removed.
The proxy target must be a loopback origin without credentials or path (otherwise the dev server refuses to start), the dev server binds to `127.0.0.1`,
and the API still has no CORS middleware (a cross-origin preflight to it is refused with 405).
Observed with the real stack: with the API stopped, the proxy answers `502` with an empty body, which the client classifies as "API unreachable"; the API's own `503 database unavailable` is shown separately.

**No secrets in the browser.** The app reads no `import.meta.env`, `process.env`, cookies or storage. Vite runs with `envDir: false`, so no `.env` file is loaded. The
proxy variable has no `VITE_` prefix and is Node-only. The build contains no source maps, no external URLs that are fetched, and no environment values (checked).
There is no CDN, remote font or analytics: the dashboard loads nothing from outside (the one font is a bundled 40 KB file; FastAPI's `/docs` page still loads from a CDN). Requests are anonymous GETs that are never cached.
Tests guard each of these properties, and each guard was shown to fail when a violation was planted.

**Screens.** Routes `/runs`, `/runs/:runId`, `/trials/:trialId` and `/comparisons` exist as placeholders (plus a not-found page; filled in by M4.2 to M4.4, and `/` became the Overview in M6.3A). They use the shared shell, which has a skip link, landmarks,
a live health indicator with text and a symbol for every state (never colour alone), light and dark themes with AA contrast, reduced-motion support, loading, error and empty states,
and a page-level error boundary, so a response that does not match the generated types shows a fixed message instead of a blank screen.
Ids from the address bar are validated before any request. Raw span inputs and outputs, system prompts and conversations are deliberately not displayed yet: they are sensitive
evidence and will need an explicit, deliberate reveal.

**Visual design (engineering console).** The look is a deliberate precision-instrument direction, not a generic SaaS dashboard; the rules live in `frontend/src/index.css` and are listed in `frontend/README.md`.
- **Type:** readability first. The system sans carries titles, navigation, labels and prose; JetBrains Mono is kept for data (ids, metrics, timestamps, status codes, code) and the brand wordmark.
- **Layout:** a left console rail with indexed channels (`01 RUNS`, `02 COMPARISONS`), the link lamp and a mode readout; a compact top bar on small screens. A telemetry strip above every page
  shows the last real API request (method, path, status, measured milliseconds). The health poll is excluded so it cannot overwrite the user's own requests.
- **Surfaces:** hairline panes with square corners and crop-mark ticks over a barely visible measurement grid. No rounded cards, gradients or glass.
- **Colour as signal:** PASS, FAIL, INCONCLUSIVE and ERROR each have a hue, a glyph and a pattern, and a test requires WCAG AA contrast for every text pair in both themes.
  ERROR (the harness broke) is never rendered as FAIL (the agent misbehaved). The brand accent is cobalt, and the mark is a trace waterfall with a highlighted critical path.
- **Themes:** light and dark follow the system setting. There is deliberately no stored preference, because the app uses no browser storage. (M6.1 later added a Light / Dark / System selector that stores a forced choice under one `localStorage` key; see `frontend/README.md`.)
- **Verified in a real browser** (headless Chrome through the DevTools protocol) at 1440, 820 and 390 px wide, in both themes, for the loading, empty, error, render-error, hover and keyboard-focus states,
  with horizontal overflow measured (none) rather than eyeballed.

**CI.** A separate `frontend` job in `.github/workflows/ci.yml` runs on Node 24 (the current LTS; the package declares `>=22.12`): `npm ci`, typecheck, ESLint, the tests, the API-contract
drift check and a production build. The contract check needs Python and `uv` to print the schema from the FastAPI app object, but no database, server, provider credential or repository secret. The job
was linted with `actionlint`, and the same steps were run in clean Node 24 and Node 22 Linux containers. A Python test in the normal suite pins the job's steps and forbids databases, secrets and provider variables in it.
The existing `checks` and `postgres` jobs are unchanged.

**Known limits** (as of M4.1; since then the frontend CI job has run green on GitHub, and the production build is served by the public demo server, §5.12). No runtime validation of API
responses (the types are compile-time and guarded by the contract check), and no authentication. Under Git Bash on the Windows development machine Vitest sometimes fails every file; use PowerShell or WSL
(`frontend/README.md`). Details: `frontend/README.md`.


### 5.7 Runs, run details and trial evidence (M4.2)

**What.** The three evidence screens over the existing read-only API: a runs list, a run page and a trial page. No backend code, schema or dependency changed.

**State lives in the URL.** `src/runsQuery.ts` parses the address into a validated view (verdict, status, suite, config hash, version name, UTC day range, sort, page size, page),
serializes it back with defaults omitted, and maps it to the API query. Any change to a filter, sort or page size resets the page to 1 in the same navigation, so filters, sorting and
paging compose, and back and forward restore the exact earlier view. Invalid values are dropped and reported rather than sent. The UTC `to` day is inclusive in the UI and becomes the next
day's exclusive `started_to`, because that is the contract the API has.

**Stale requests.** `useApi` marks an effect superseded in its cleanup and ignores that effect's late response, in addition to aborting the fetch. A test that resolves an older request after a newer
one caught the earlier version of the hook letting the old answer win.

**Filters that do not lie.** Suite is a text input because a dropdown built from the paginated, filtered run list would be incomplete; a `GET /suites` route is deferred. The version dropdown is
offered only when `/versions` is complete (not truncated); otherwise a text field is used.

**Cost semantics are preserved, not simplified** (`src/format.ts`). Exact amounts, partial amounts (known lower bound and upper bound), embedding upper bounds, known zero and unknown are separate
cases; parts are never summed or rounded, and an upper bound is never presented as spending.

**Evidence presentation.** Assertions are rendered in the API's recorded order with stable anchors (`#assertion-N`). A summary lists what did not pass and links to it without reordering. `expected` and
`actual` values are mounted only after the user opens them (they come from stored traces and may be sensitive), are clipped, and are never searched or indexed. Evidence references show kind and id only.
Errored trials are explained as harness problems, never as agent failures; deterministic outcomes are shown as decisive and the judge is not given authority in the UI.

**Limits.** The table scrolls inside its panel below about 1280 px; filters take two rows at 1440 px; no suite dropdown; no span inspector, judge panel or comparison yet (M4.3, M4.4).

### 5.8 Trace inspector and groundedness judge panel (M4.3)

**What.** Two panels on the trial page over the existing `GET /trials/{id}/trace` and `GET /trials/{id}/judge`. No backend, schema or dependency change. Each panel
loads on its own (`useApi`), so a failed trace or judge request shows its error and Retry inside that panel while the trial's outcome and assertions stay visible.

**Real structure, not an invented sequence.** `src/traceTree.ts` turns the flat, recorded span list into rows: children under their parent in recorded order, a depth-first
walk, every span exactly once (a missing parent makes a flagged root; a parent loop cannot hang the page). Timing bars and offsets come from the recorded timestamps parsed
with their microseconds (`Date.parse` alone drops them); widths use the monotonic `duration_ms`. Unfinished spans (`running`/`incomplete`, no end) get an open, hatched bar
and "never finished" text; no duration is invented. The real traces have three levels: agent root, model and tool calls, and a retrieval under its search tool.

**Evidence handling.** Shown by default: timing, status, errors (type and message), all attributes, model usage and attempts, retrieval ranks/ids/scores, judge status,
verdict, classifications, citations, passage references, tokens and cost. Hidden until revealed: every span's `input` and `output` (system prompts, conversations, tool
arguments and results, queries, model output) and the judge's claim text and explanations (quoted from the agent's answer). `provider_raw` blocks need a second reveal because
opaque provider blocks can carry reasoning. Exception messages (which can quote tool arguments or prompts) and any attribute that is not a number, a boolean or a short whitespace-free string are treated as evidence too: the error type and attribute keys show, the text needs its own reveal. Reveals reset when another span or trace is selected. Values render only as React text (pretty JSON or plain text), clipped per field at
12,000 characters. Nothing is logged. None of this is access control: the browser already holds the response, so authentication and evidence-access controls remain a
prerequisite for any non-local use (runbook, security limitations).

**Judge semantics are displayed, not reinterpreted.** The panel states the judge's scope word for word, shows the stored trial outcome first (the judge counts toward it as one non-critical assertion; M6.1 corrected the earlier "advisory, never changes it" wording), and prints status and verdict
exactly as stored. Colour follows the judge's own mapping in `judge_assertion` (supported pass, unsupported or contradicted fail, uncertain or not assessed inconclusive, invalid
response or judge error ERROR; "no assessable claims" is neutral because it passes only vacuously), but the label is always the stored word. The run verdicts are unchanged: the first v3 run is still FAIL with zero critical violations and the
later v3 run PASS.

**Limits.** Revealed input and output are pretty JSON per top-level field, not a chat-style transcript. The span tree has no virtualization (real traces have at most 8 spans).
The selected span is not kept in the URL, so it is not bookmarkable.

### 5.9 Comparisons (M4.4)

**What.** The comparison page over the existing `GET /comparisons`, `GET /runs`, `GET /runs/{id}` and `GET /runs/{id}/cases`. No backend, schema, comparison rule or dependency
change. The comparison engine (`runner/compare.py`, section 3.7) stays the only authority: the page displays its labels, counts, order and caveat, and never decides
comparability itself.

**Selection.** Baseline and candidate are URL parameters, validated with the run-id pattern; every change pushes a history entry. The run list uses the API's pagination
(bounded pages, the total shown) and, once one run is chosen, starts at that run's suite as a convenience only; a typed run id reaches any run. Same-run pairs are not
sent. Each side's run detail, the comparison and both runs' case lists are separate `useApi` requests keyed by the pair, so a superseded answer cannot overwrite a newer
one and a failed case list does not hide the comparison.

**Refusals and errors.** HTTP 422 whose detail starts `not comparable: ` is the engine's refusal and gets its own state with that fixed reason; a 422 validation error,
404 and 503 use the shared error states. `checkComparison` rejects a response missing required fields as an unexpected response rather than show gaps that could read as zero.

**Money.** Totals and differences are the API's decimal strings, signed by text. The API's `cost_difference.upper_bound_usd` is candidate upper bound minus baseline upper bound.
When the baseline total is itself partial, the actual difference can lie on either side of it, so it is a difference of bounds, not a bound on the difference; the page labels it that
way and shows it only when the exact difference is unknown. (Found while building M4.4; the API field name is unchanged.)

**Trial links.** The comparison response has no trial ids. Each case lists each run's own trials from that run's case list; trials are never paired across runs.

**Limits.** The list's suite narrowing and the side summaries depend on `GET /runs/{id}`; there is no suite list endpoint. Only four comparable ordered pairs exist in the
stored data (v1 ↔ v2 refunds, first ↔ later v3 RAG); the other states are covered by synthetic tests.

### 5.10 Offline regression gate (M5.2)

**What.** `agenttrace.gate` (`python -m agenttrace.gate.cli check|digest`) decides whether a candidate run may replace an approved baseline run in CI.
Inputs are two saved run directories plus explicit expectations: the baseline's pinned tree digest, and the candidate's expected `config_sha256` and git
commit. Everything is required; there is no unverified mode. No network, database, API key or provider call; nothing is written except an optional new
JSON report. The GitHub workflow followed in M5.3 (§5.11).

**Reuse.** Evidence is read and cross-checked by `persistence.read_run_directory` + `validate_run` (the M3.4 import validators; `provider_run` only), compared
by the unchanged `compare_runs`, and costs are combined by `compare.combine_costs`, which `load_run` now uses too (the extraction is a pure refactor: same
figures). The gate adds only the trust checks, a few comparability checks and the policy.

**Decisions and exit codes.** PASS 0, REGRESSION 1, INCONCLUSIVE 2, ERROR 3. The decision is derived from the reason list (most severe effect wins) and
re-checked by the report model, so a report cannot say PASS next to a blocking reason, and a PASS needs both runs and a comparison.

**Phase order** (a later phase runs only if no earlier phase found an ERROR):
1. *Integrity:* both directories exist, are digested, validate, and are unchanged between the digest and the end of validation (`INPUT_NOT_FOUND`, `ARTIFACT_INVALID`).
2. *Trust:* baseline digest equals the pinned one; candidate's recorded config and git identity equal the expected ones; different run; no shared trace
   or provider request/response ids; the baseline is approvable (completed, no errored trial, no critical violation; known non-critical failures are
   allowed and reported); no judge assertion marked critical. All failed checks are reported.
3. *Comparability, without the completeness requirement:* same suite and cases, same trials per case, same assertion ids per case (as the engine), same
   kind and criticality per assertion id, same judge instrument (manifest judge settings and the template recorded in every judge result).
4. *Policy, on the recorded trials:* REGRESSION for any candidate critical violation or more trials with a failed deterministic assertion than the baseline
   in some case; INCONCLUSIVE for more judge-only failures (`--judge-failures review`, the default; `block` makes it a REGRESSION), an incomplete
   candidate, or any errored or inconclusive candidate trial (strict). `compare_runs` runs only for a completed candidate. A proven failure is a REGRESSION
   even in an incomplete or errored candidate (as in `aggregate`); the incompleteness and errors are listed beside it. A case the engine labels
   `observed_regression` can never end as PASS (a safety net reports `OBSERVED_REGRESSION_UNCLASSIFIED` if no rule fired).

**Deterministic versus judge-derived.** A trial has a *deterministic failure* when some failed assertion is not a `groundedness_judge` assertion; a
*judge-only failure* when all its failed assertions are judge assertions; a *judge error* when its judge assertion is ERROR (the trial is then `errored`).
Critical violations come from deterministic assertions only. The engine's labels count both kinds together as proven failures; the gate reports both the
label and the split counts.

**Report.** Deterministic JSON (fixed field order, no clock): decision, exit code, policy, expectations, provenance checks, sorted reasons (stable codes,
fixed text), both sides' identities, per-file SHA-256 and cost evidence (decimal strings; `complete: false` means only bounds are known), per-case counts,
the unchanged `RunComparison`, the caveat and the limitations. The console summary is ASCII.

**Limits, stated in every report.** The gate checks consistency and *recorded* identities. It does not authenticate provider responses and cannot prove the
agent ran, or ran at the recorded commit: an internally consistent directory can be fabricated (the authorization code is an unkeyed hash). Assertion
implementations are matched by id, kind and criticality only. Decisions are policy applied to observed counts, not statistics. Costs are never gated.

**On the stored runs** (read-only, all 25 ordered pairs): v1 ↔ v2 refunds INCONCLUSIVE (6 inconclusive `claims` trials per run); first ↔ later v3 ERROR
`JUDGE_INSTRUMENT_DIFFERS` (judge template `groundedness-v1` vs `groundedness-v2`: the earlier "observed fix" came from an evaluator change); 16 pairs
`NOT_COMPARABLE`; 5 `SAME_RUN`. PASS and REGRESSION are shown with synthetic evidence only.

### 5.11 PR regression gate workflow (M5.3)

**What.** `.github/workflows/agent-gate.yml` runs the unchanged M5.2 gate on every pull request through `agenttrace.gate.pr`, which adds the baseline pointer, the
candidate lineage rules and the GitHub outputs. ShopDesk supplies one helper, `python -m shopdesk.versions.identity`, which prints each version file's
`config_sha256` exactly as the live CLI records it; in the workflow it runs from the trusted base checkout over the PR's version files as data. Not changed: the gate policy, the comparison rules, `ci.yml`, the API, the schema, the frontend.

**Trust boundary.** Trigger `pull_request` only (never `pull_request_target`), `permissions: contents: read`, no secrets, `persist-credentials: false`, no shared
uv cache, actions pinned to commit SHAs. Two checkouts that are never mixed:
- `trusted/` = the PR **base** sha: the gate code that runs, the pointer `.agenttrace/baselines.toml` and the approved baseline evidence. A PR's changes to the
  pointer or to `evidence/baselines/` are listed as `BASELINE_CHANGES_NOT_USED` and take effect only after review and merge.
- `candidate/` = the PR **head** sha with full history, read as **data only**: candidate evidence, git history, and the PR's version and prompt files, which
  the base commit's identity helper hashes. **No PR code is installed, imported or executed anywhere in the job**: a PR that edits the helper or the loader
  cannot change the expected identity (tested with a malicious helper that would write a marker file and print a fabricated hash). GitHub's merge commit
  (`GITHUB_SHA`) is never used: it did not exist when the candidate was evaluated, and it mixes base changes into the PR. Both checkouts are verified to be
  the named commits.

**Pointer.** `.agenttrace/baselines.toml` (stdlib `tomllib`, unknown keys rejected): `[gate] evidence_required_paths`, and one `[suites.<id>]` table per
approved baseline (`version_file`, `baseline_dir`, `baseline_tree_sha256`, optional `judge_failures`). Paths are plain relative paths; baselines live at
`evidence/baselines/<suite>/<run id>`, candidates at `evidence/candidates/<run id>`; symlinks anywhere on the way or inside, and paths that resolve outside the
checkout, are refused.

**States** (in `status.json` and the step summary, which never calls an unevaluated PR a pass). `status.json` carries `result`: `PASS` only for an evaluated
pass, `NOT_EVALUATED` for `inactive` and `not_required`, otherwise the gate decision or `ERROR`; a model validator refuses any other combination. The summary
leads with "Result: …", marks an evaluated pass as "Evaluated PASS", and for a succeeding unevaluated run says that the green check is not an evaluation.

| Stage | How it is shown |
|---|---|
| Workflow installed | the job runs; a base commit that predates the gate gives "NOT EVALUATED (the base commit predates the PR gate)", exit 0 |
| Baseline configured | `baseline_configured`; without a suite on the base commit the state is `inactive`, "NOT EVALUATED", exit 0 |
| Candidate evidence supplied | `candidate_supplied`: a run directory this PR adds or changes under `evidence/candidates/` |
| Gate actually evaluated | `gate_evaluated` and state `evaluated`: the M5.2 gate ran; exit 0 PASS, 1 REGRESSION, 2 INCONCLUSIVE, 3 ERROR (most severe suite) |
| Required check configured | a repository setting, invisible to the workflow; stated in every summary. Until configured, the check does not block merging |

With a baseline configured: no candidate and no change to an evidence-required path is `not_required` ("NOT EVALUATED", exit 0); a change to an
evidence-required path without a candidate is `CANDIDATE_REQUIRED` (exit 3). Every configured approved baseline is validated on every run (safe path,
full evidence validation, pinned digest), evaluated or not, so a missing or corrupt baseline fails every PR closed (`BASELINE_INVALID`,
`BASELINE_DIGEST_MISMATCH`) until main is fixed. Any setup, path, lineage or identity problem is state `error`, exit 3.

> **Warning: a green check is not proof of evaluation.** During bootstrap (no approved suite) and for PRs that need no evidence, the job succeeds without
> comparing anything. Read the summary's "Result" (or `status.json` `result`): only `PASS` means candidate evidence was evaluated against the approved baseline.

**No self-approval.** The baseline always comes from the base commit. A PR that adds or repoints a baseline gets `BASELINE_CHANGES_NOT_USED`; if it does so
after its evaluated commit (the only way to "approve" its own candidate, whose digest covers a manifest naming that commit), lineage rule L3 refuses the PR.

**Candidate lineage** (`agenttrace.gate.lineage`, read-only git: `rev-parse`, `cat-file`, `merge-base`, `diff --name-only`). For the commit G recorded in the
candidate's manifest: L1 G is a full commit id present in the PR history; L2 G is an ancestor of the PR head (a rebase after evaluation fails); L3 every file
changed from G to the head lies in this PR's candidate directories (code, prompt or docs changes, and merges of the base branch, after evaluation fail); L4 the
candidate directory did not exist at G; L5 the base branch has not changed an evidence-required path since the PR's merge base (otherwise the merged result would
run code that was not evaluated). The gate then receives G as the expected commit and the PR's computed identity for the pointer's `version_file` as the
expected configuration, so the version under test is chosen by the trusted pointer, not by the candidate. Reused trace or provider ids remain the M5.2
`REUSED_EVIDENCE` rule.

**What it guarantees.** The baseline is the reviewed, digest-pinned one from the base commit. The candidate's evidence is internally consistent, comparable,
recorded for this PR's version configuration, and recorded at a commit in this PR whose code equals the code being merged. Every outcome other than an
evaluated PASS, `not_required` or `inactive` fails the job, and the reports are uploaded whatever the outcome (14 days; status, summary and gate JSON only).

**What it cannot guarantee.** That the evidence came from a real provider call at G: run directories are plain JSON, the authorization code is an unkeyed hash,
and response ids cannot be verified offline. A PR that changes how identities are computed (the loader, the version schema, the judge template) cannot be gated
by its own evidence: the trusted helper computes a different identity, or cannot load the file, and the gate fails closed until that change lands and a baseline
is re-approved. A `pull_request` run uses the workflow file from the PR itself, so a PR can edit or remove this workflow; CODEOWNERS (`.github/CODEOWNERS`) only requests reviews, and enforces nothing until branch protection or a
ruleset requires code-owner review and an owner other than the author exists. None of that is configured. Proof of execution needs a trusted generation
workflow with attestation (a later, paid, separately approved step).

**Reviewing a failure.** Open the job's step summary: the table shows which stage was reached; "Workflow findings" are lineage, path or setup problems (fix the
branch or re-evaluate); "Gate reasons" are the M5.2 reason codes for an evaluated suite. The `agent-gate-reports` artifact holds the same in `status.json` and
`gate-report-<suite>.json`.

**Operating it (M5.4).** The procedures (approving and updating a baseline, supplying candidates, reading results, recovery, required checks) and an
external-repository example are in [ci-gate.md](ci-gate.md) and [examples/agent-gate.external.yml](examples/agent-gate.external.yml). The workflow has run
on GitHub (draft PR #1): `NOT_EVALUATED`, state `inactive`. A **smoke-level** baseline is now approved: suite `shopdesk-rag`, 1 case x 1 trial, a
sanitized public copy of run `38028e82` with the opaque provider thinking-block signatures replaced by documented markers (no validator, evaluator,
judge or gate rule reads them), digest `a33f79b5…ddc3`. Until a PR supplies a candidate, every PR is `not_required` / NOT_EVALUATED; no evaluated gate
run had happened when this was written; M5.5 then evaluated one: draft PR #2 (an authentic, sanitized candidate whose judge response was invalid) was reported `INCONCLUSIVE`, exit 2, `gate_evaluated = true`.

**Local verification.** Unit tests build real git histories (base, PR branch, merges, rebases, base drift) with synthetic run directories. A Linux container
simulation executed the workflow's own `run:` steps against ten synthetic PRs (inactive, base predating the gate, correct candidate, regression, evidence for
the wrong version, missing evidence, stale evidence, history rewritten after evaluation, missing approved baseline, malicious PR helper) with real `git clone`
checkouts; `actionlint` and `zizmor` (one-off `uvx`, not dependencies) report no problems.

### 5.12 Public read-only demo (M6.2)

**What.** A public demonstration of approved, sanitized, fictional ShopDesk data: one origin serving the built frontend and the read-only API (`python -m agenttrace.demo.server`), over a
**separate** demo database, as a **SELECT-only** role. Full description, controls, setup and refresh procedure: [public-demo.md](public-demo.md). Local development is unchanged: public mode is
opt-in (`create_app(public=True, api_prefix="/api")`), and nothing in the default path imports the demo package.

**Approved data.** `deploy/demo/evidence.toml` lists evidence *directories* with exact SHA-256 tree digests, the suite and the verdict. A run id alone approves nothing: the sanitized public copy of the
baseline and its private original share an id (`…38028e82`) and differ in digest (`a33f…` versus `dc66…`). The two runs are the smoke-level baseline (PASS) and the sanitized M5.5 candidate
(INCONCLUSIVE, judge response invalid, 14 of 14 deterministic checks passed). The candidate's public copy is committed under `evidence/demo/` (byte-identical to the files on draft PR #2, which was not touched).

**Trust boundaries.** The seeder (owner credentials, trusted operator) validates every directory before writing, refuses non-empty databases, imports with the existing importer, records the manifest in the database
comment, creates the read-only role and re-verifies **as that role**. The public server holds only the read-only credentials and verifies at every start (effective role privileges, exactly the approved runs,
no unredacted signature, manifest equals allowlist) or refuses to start. Redaction (`api/public_scrub.py`) runs server-side on the trace, assertion and judge endpoints.

**Findings during implementation (each fixed and tested).** Starlette hands a static handler `api\...` on Windows, which silently disabled the `/api` guard (a missing API route served the app shell); a `provider_raw: null` was
needlessly replaced by a marker; a role without SELECT surfaced as "database_unavailable" instead of its precise cause (role problems are now reported first); my first write-attack tests only exercised the read-only default,
not the privilege layer (they now run real read-write sessions and demand `InsufficientPrivilege`); `GRANT` by a non-owner is a PostgreSQL warning and a no-op, so it has its own test.

**Not done at M6.2.** No platform was chosen and nothing was deployed (both done in M6.3B, §5.14). Per-IP rate limiting belongs to the platform edge. The image installs the full locked runtime dependency set (no provider key can exist in its environment; the server refuses one).

### 5.13 Overview page (M6.3A)

**What.** The dashboard's index route `/` became an Overview page: what the tool does, four "explore" cards (runs, trace
inspector, comparisons, the CI gate), the PASS and INCONCLUSIVE evidence of the stored runs, a five-step "how it works"
flow, and the historical draft PR #2 gate result with a link to it. It is the same page locally and publicly; only the
public server's `/health` (`public: true`) makes it say "Public read-only demo".

**Real data only.** The evidence panel reads the newest runs from `GET /runs` (at most 100) and the assertions of up to
four of them, then counts deterministic, critical and judge outcomes from the API's own records (`src/overview.ts`). The
trace inspector card opens a PASS run's trial when one exists, falls back to any readable trial, and otherwise to the runs
list. Nothing on the page is hardcoded about which run passed. The PR #2 panel is the one fixed text, because the gate
result lives on GitHub, not in the database.

### 5.14 Deployment: Render and Neon (M6.3B)

**Topology.**

```
Browser --HTTPS--> Render (free Docker web service; TLS terminates here)
                     \-> container: python -m agenttrace.demo.server (uid 10001, PORT from Render)
                          |-- /       built frontend
                          \-- /api/*  read-only API, public mode
                                \--TLS verify-full--> Neon PostgreSQL (database agenttrace_demo)
                                                      as the SELECT-only role agenttrace_demo_ro
Trusted operator machine, once: seed image --owner credentials--> Neon (empty database)
```

**What changed in code for it.** `AGENTTRACE_DB_SSLMODE` (optional locally; the public server refuses anything but
`verify-full` unless the local compose file's plaintext opt-out is set), Render's `PORT`, and `verify-full` naming the
Debian CA bundle file, because psycopg's bundled libpq does not read the OS store for `sslrootcert=system`. Certificate
and host-name verification are unchanged.

**Seeding.** Done once from the operator's machine with the seed image and the Neon owner credentials, which never reach
Render. The seeder migrated the empty database, imported the two allowlisted runs, created the read-only role and
re-verified as that role over verified TLS. Recorded in [progress.md](progress.md) (M6.3B): 2 runs, manifest equal to
the allowlist, the role holds SELECT only on the 9 public tables.

**A finding worth keeping.** On Neon, `pg_stat_ssl.ssl` reads `false` even over a verified connection, because Neon's
proxy terminates the client's TLS and the view describes the proxy-to-compute hop. The client hop was verified instead:
libpq `ssl_in_use` is true under `verify-full`, `verify-full` with an empty CA file is refused, and `sslmode=disable` is
refused by Neon.

**Live checks (2026-12-17).** `GET /api/health` returns `ok` with `public: true` at schema `7751e3481bb0`; `GET /api/runs`
returns exactly the two approved runs; responses carry the strict Content-Security-Policy and HSTS; an unapproved run id
returns 404; `/api/docs` returns 404; deep links such as `/trials/1` serve the app.

**Operating limits.** Render's free instance sleeps when idle, so the first request waits for a cold start; Neon suspends
idle compute, and the server's 5-second connect allowance can make one cold start fail closed, after which Render
restarts it. Verification runs at startup only. The application caps total concurrency; per-IP rate limiting is not
configured in the application. Refreshing the data means seeding a new, empty database ([public-demo.md](public-demo.md)).

## 6. Current limitations

Collected from the sections above, as of 2026-12-17.

- **One integrated agent.** ShopDesk is the only agent wired in. The extension points (§3.1) are a runner callable, an
  assertion registry and a file contract; there is no packaged adapter, SDK or upload API, and AgentTrace is not on PyPI.
- **Small samples.** The largest real run is 7 cases x 3 trials per version; the approved baseline and the demo runs are
  1 case x 1 trial. Observed differences are not statistics.
- **Evaluator limits.** Reply checks (`response_claims`, `stated_remaining_balance`) are keyword heuristics. The judge
  assesses only the claims it selects, and in the RAG runs the same model served as agent and judge.
- **Evidence authenticity.** The gate and the importer check consistency and recorded identities. Saved JSON cannot
  prove a provider call happened, or that it ran at the recorded commit.
- **CI enforcement.** `agent-regression-gate` is not a required check; there is no branch protection, and CODEOWNERS
  only requests reviews. Only an INCONCLUSIVE evaluation has happened on GitHub (draft PR #2); PASS and REGRESSION are
  shown with synthetic evidence only.
- **Local API.** No authentication; it must stay on `127.0.0.1`. The dashboard's reveal controls are a display choice,
  not access control.
- **Public demo.** Read-only, two approved runs, no accounts, verification at startup only, free-tier cold starts.
