# AgentTrace AI — Architecture

Status: **design document**. Components are marked with the milestone that introduces them.
At M0, only the repository skeleton exists. See [progress.md](progress.md) for what's built and verified.

## 1. Purpose

AgentTrace detects **behavioral regressions** in AI agents after changes to the model, prompt,
tools, or retrieval. It evaluates **what the agent did** (tool calls, arguments, backend side
effects) as well as what it said.

## 2. System overview

A modular monolith: one repository, one Python distribution, two packages, and a frontend added later.

```
 suite.yaml ─► Runner ─► per case × trial: fresh backend ─► agent.run(input, RunContext)
                │            │                              │ LLM / tool / retrieval spans
                │            ▼                              ▼
                │      in-memory Trace + StateDiff + Ledger (raw)
                │            │
                │            ├─► deterministic assertions + LLM judges (on raw, in memory)
                │            ▼
                │      Redactor ─► safe persistence (atomic JSON in M1 → PostgreSQL in M3)
                ▼
      RunResult {status, verdict, expected vs actual trial count} ─► compare ─► CI exit code
```

| Package | Role | Rule |
|---|---|---|
| `src/agenttrace` | Generic engine: tracing, LLM client wrapper, eval runner, assertions, judges, storage, API, CLI | Must never import `shopdesk` (enforced by `tests/unit/test_boundaries.py`) |
| `src/shopdesk` | Demo customer-support agent: tool loop, tools, backends, policy oracle, domain checks, versions | Uses only agenttrace's public API, like an external user would |
| `frontend/` (M5) | React + TypeScript + Vite dashboard | Types generated from the API's OpenAPI schema |

## 3. Components

### 3.1 Agent protocol: the extension point (M1)
An agent under test implements `run(input: AgentInput, ctx: RunContext) -> AgentOutput`.
`RunContext` provides a `tracer` and an optional `environment` (the sandbox backend). Agents
are loaded by import string, e.g. `shopdesk.agent:build_agent`. There is deliberately no plugin
framework: if the bundled agent fits through this interface, external agents can too.

### 3.2 Hand-written agent loop (M1)
ShopDesk runs its own loop over the LLM provider's Messages API: call the model → run the
requested tools → append results → repeat until a final answer or max iterations.
**Why not a framework (LangChain/LangGraph) or a hosted agent runtime?** The loop is the thing
we observe, and owning it puts every LLM and tool call through code where we record spans.
Frameworks hide the loop, and hosted runtimes execute tools out of our reach, so we couldn't
sandbox side effects.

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

### 3.4 LLM client wrapper (M1)
One small `LLMClient` interface with one provider implementation. It's the single place where LLM spans are
recorded, the seam for scripted fake clients in tests, and the reason a model swap is only a config change.
It is not a multi-provider abstraction.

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
- `backends/vulnerable_demo.py` is **deliberately vulnerable and isolated**. It has no authorization check and is
  selected only by `backend_profile: vulnerable_demo` in a dedicated demo suite. It's never a default and never
  in CI gates. Results record `backend_profile`, and the dashboard labels these runs prominently.

### 3.6 Evaluation (M1, judges in M2)
- **Deterministic assertions** (critical/major):
  - built-ins: `tool_called`, `tool_not_called`, `tool_args_match`, `max_tool_calls`, `response_matches`, `no_error_spans`;
  - domain checks referenced by import path: `unauthorized_refund_attempted` (agent failure, caught even when the
    backend blocks it) and `unauthorized_refund_executed` (actual impact).
- **LLM judges** (M2): groundedness against the chunks retrieved *in this trace*, plus `false_success_claim`.
  Each stores the judge model, prompt hash, score, and rationale. Judges never override deterministic critical failures.
- **Trials:** current models are nondeterministic, so each case runs N times and we report pass rates.

### 3.7 Outcome taxonomy: infrastructure errors are never agent failures or passes
| Level | Values |
|---|---|
| Trial | `passed` · `failed` (agent misbehaved) · `errored` (API/network/auth/harness bug/config/refusal) |
| Run status | `running` · `completed` · `incomplete` (crash, abort, or fewer trials than cases × trials) |
| Run verdict | `PASS` only if completed, complete, 0 errored, 0 critical failures · `FAIL` · `INCONCLUSIVE` |
| CLI exit code | `0` PASS · `1` FAIL/regression · `2` INCONCLUSIVE/incomplete/config error (both 1 and 2 fail CI) |

### 3.8 Agent versions (M1)
A version is a config file (`shopdesk/versions/v1.yaml`) naming the model, effort, prompt file, enabled tools,
and retrieval settings. **There is no default model in code.** Results record the config hash and git SHA.
Server-side automatic model fallback stays off for the agent under test, and the model that actually answered is recorded.

### 3.9 Secrets, redaction, safe persistence (M1)
- **Secrets:** environment only (`pydantic-settings`, `SecretStr`). HTTP headers are never traced. A test checks
  that a canary secret never appears in any serialized output.
- **Redaction:** runs before anything is persisted or displayed. Rules: secret patterns, a field-name denylist, and configurable PII
  patterns. Values become `[REDACTED:<rule>]`. Assertions run on the raw in-memory trace, and storage holds only redacted data.
- **Payload limits:** large fields are truncated with `{truncated, original_bytes, sha256}`.
- **Persistence:** M1 writes atomically (temp file + `os.replace`) with a run manifest updated per trial. M3 uses one
  transaction per trial and an explicit run status. Every result has a `schema_version`.

### 3.10 RAG (M2)
About 10–20 synthetic policy documents, split into chunks by heading, embedded once, and cached on disk by
(model, chunk hash). Search is numpy cosine similarity. `search_policies` is a tool, so the agent decides when to retrieve, and
retrieval spans record the query, chunk ids, and scores. **No vector DB:** about 100 chunks don't need one.

### 3.11 Persistence (M3), API (M3), CI (M0/M4), dashboard (M5), deployment (M6)
- **PostgreSQL** via SQLAlchemy 2.0 + Alembic. Tables: `agent_versions, eval_runs, case_trials, spans, assertion_results,
  judge_results`. Span payloads go in JSONB. PostgreSQL concepts are explained in §5 when introduced.
- **FastAPI:** read-only endpoints (`/runs`, `/runs/{id}`, trial trace, `/compare`).
- **CI:** offline lint + tests on every push (M0). A live regression workflow, using a secret API key, runs on demand (M4).
- **Deployment:** a **read-only** public dashboard of persisted real runs. No public endpoint triggers paid LLM calls.

## 4. Decision log

| Decision | Chosen | Rejected | Why |
|---|---|---|---|
| Agent loop | Hand-written | LangChain/LangGraph, hosted agent runtimes | We must own the loop to observe it and sandbox tool side effects |
| Tracing | Own tracer, OTel-style names | OpenTelemetry SDK + collector | Need full structured payloads; avoid infrastructure; exporter possible later |
| Critical checks | Deterministic code | LLM judge | Reproducible, explainable, cheap; judges reserved for soft qualities |
| Refund safety | Safe backend + attempt detection | Removing guards to make failures visible | Real systems keep server-side checks; catching attempts is the stronger signal |
| Vector search | numpy cosine | Vector DB | Tiny corpus; add pgvector only if needed |
| Storage | JSON (M1) → PostgreSQL (M3) | Postgres from day 1 | Get evaluation right before schema design |
| Packaging | uv, one distribution, two packages | pip/poetry, multiple repos | Fast, lockfile, single test run; boundary enforced by a test |
| Model | Chosen at M1.8 from measured cost | Committing to a model now | Cost and availability must be verified with real token counts |

## 5. PostgreSQL notes (filled in at M3)

Planned topics, each explained as it's introduced: relational tables + JSONB vs MongoDB documents,
foreign keys and `ON DELETE CASCADE`, `uuid` keys, `timestamptz`, GIN indexes on JSONB, transactions,
Alembic migrations, connection pooling.
