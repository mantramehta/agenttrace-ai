# Public read-only demo

A safe, read-only, explorable demonstration of AgentTrace on **approved, sanitized, fictional** ShopDesk data. It is a portfolio demo, not a product: there are no accounts, no uploads, no evaluation and no provider calls.

> **Status (M6.2):** built and verified locally in containers. **Not deployed.** No hosting platform has been chosen and no resource has been created. See [Deployment requirements](#deployment-requirements).

## What a visitor sees

Two **smoke-level** runs of the ShopDesk RAG suite (one case, **one trial** each), both fictional data, both sanitized public copies:

| Run | Result | What it shows |
|---|---|---|
| `run-20261214t120914z-38028e82` | **PASS** | The approved baseline: the agent answered correctly and the groundedness judge found its claims supported. |
| `run-20261217t025934z-a510c6f8` | **INCONCLUSIVE** | A later candidate: the agent behaved correctly (14 of 14 deterministic checks passed, including 3 critical), but the judge's response was invalid (a quoted claim was not in the answer), so the trial is **ERRORED** and the run INCONCLUSIVE. The gate refusing to approve this is the point. |

**What this does not show.** One trial cannot establish reliability: LLM output varies, and these runs demonstrate how the platform works, not that an agent is safe. Saved JSON does not authenticate that a provider call happened. The footer of the public app says so.

## Architecture

```
Browser ──HTTPS──▶ platform edge (TLS; optional per-IP rate limit)
                     └▶ one container: python -m agenttrace.demo.server
                          ├── /       the built frontend (index.html for client-side routes)
                          └── /api/*  the existing read-only API, in public mode
                                 └──▶ demo PostgreSQL: private network, NO public port,
                                      its own database, SELECT-only role
One-off, trusted operator:  approved evidence dirs ──▶ python -m agenttrace.demo.seed ──▶ demo database
                            (owner credentials; never in the public server's environment)
```

The frontend and the API share **one origin**, so no CORS is configured or needed. The database is separate from the development database, which holds private evidence (including unsanitized originals).

## Controls

| Risk | Control | Where it is enforced and tested |
|---|---|---|
| Private data reaching the demo | An explicit **directory + SHA-256 tree digest** allowlist (`deploy/demo/evidence.toml`). A run id alone approves nothing, because a private original and its sanitized copy share an id. | `demo/allowlist.py`, `demo/seed.py`; `test_demo_allowlist.py` |
| Modified, missing, unsafe or unsanitized evidence | The seeder validates **every** directory (safe path under `evidence/`, exact digest, full persistence validation, allowlisted suite and verdict, no unredacted provider signature) before writing anything. `runs/` is never read. | `test_demo_allowlist.py`, `test_demo_postgres.py` |
| Seeding over existing data | The target must be empty (or migrated with no runs). Anything else is refused. | `test_demo_postgres.py` |
| Writes through the public API | **SELECT-only database role**, plus read-only transactions as the role's default, a role-level statement timeout (10 s) and a connection limit (10). Only GET routes exist. | `demo/roles.py`; attacked with real read-write sessions in `test_demo_postgres.py` |
| Wrong or over-privileged credentials | **Startup verification** reads the role's *effective* privileges from PostgreSQL (superuser, createdb/role, membership in other roles, database/schema/table/sequence privileges, read-only default, timeout, connection limit) and refuses to start. The owner role is refused. | `demo/verify.py` |
| A database that is not the approved set | Startup also verifies: schema at the Alembic head; **exactly** the allowlisted runs with their suite, verdict and source; no unredacted signature in any span or trial record; the seed manifest recorded in the database equals the current allowlist. | `demo/verify.py` |
| Sensitive provider metadata in responses | **Server-side redaction** (below), not UI hiding. | `api/public_scrub.py`; every endpoint swept in `test_demo_postgres.py` |
| Provider execution | No route can run an agent or call a provider; the demo package imports no provider client or network library; the server **refuses to start** if any `ANTHROPIC_*`, `VOYAGE_*` or `AGENTTRACE_LLM_*` variable is present. | `test_demo_server.py` |
| Scripts, framing, third parties | `Content-Security-Policy` (`default-src 'none'`, scripts, styles, fonts, images and connections from `'self'` only, `frame-ancestors 'none'`), HSTS, `nosniff`, `X-Frame-Options`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, cross-origin isolation headers on **every** response, errors included. No inline-style exception was needed. | `demo/server.py`; headers tested; no CSP violation in a real browser |
| Swagger UI and the OpenAPI document | Not served in public mode (Swagger UI loads third-party assets). | `test_demo_server.py` |
| Resource exhaustion | At most **N concurrent requests** (default 8, at most the database pool size of 10); the rest get an immediate 503 with `Retry-After`. URLs over 2 KiB are refused (414). Pagination is bounded by the API (`limit` at most 100, `offset` at most 10,000); a 10 s statement timeout; uvicorn header limits and a 5 s keep-alive. | `test_demo_server.py`, `test_demo_postgres.py` |
| Unsafe configuration | The server **fails closed** (exit 2, fixed reasons, no secret values): public flag missing, provider setting present, allowlist or frontend missing, source maps shipped, concurrency out of range, database unverifiable. | `test_demo_server.py` |
| Leaking build context | Deny-by-default `.dockerignore` (no `.env`, `runs/`, `.git`, tests, docs, databases); the runtime image holds **no evidence files**; both images run as uid 10001; no credential is baked in. Checked in tests and in the built image. | `test_demo_container.py` |
| Vulnerable dependencies | `pip-audit` of the locked runtime dependencies runs in CI; the frontend has no known vulnerabilities (`npm audit`). | `.github/workflows/ci.yml` |

## Server-side redaction

Applied by the API in public mode to the trace, assertion and judge endpoints, before serialization. **Response shapes are unchanged** (the published schema, plus one additive field, `public`, on `/health`).

| Removed or replaced | Why |
|---|---|
| Provider request and response ids (`request_id`, `response_id`, `gen_ai.response.id`, `agenttrace.llm.request_id`, any `msg_…` / `req_…` string) and `server.address` | Account-linked identifiers of no use to a visitor |
| Every `provider_raw` block and thinking-block `signature` (replaced by a marker) | The provider's exact opaque payloads |
| The `message` of a span or trace `error` (the type stays) | Exception text can quote prompts or arguments |

**Kept** because they are the demo: the fictional conversation, system prompt (already public in the repository), tool arguments and results, retrieval queries and passages, citations, assertion findings, judge claims and explanations, token counts, costs and timings. Tool-call ids (`toolu_…`) stay: they pair a call with its result and carry no account information.

## Setup

### Environment

| Variable | Used by | Meaning |
|---|---|---|
| `AGENTTRACE_DB_HOST`, `_PORT`, `_NAME`, `_USER`, `_PASSWORD` | both | **Seeder:** the owner role of the demo database. **Public server:** the SELECT-only role. Never the same credentials. |
| `AGENTTRACE_DEMO_RO_USER`, `AGENTTRACE_DEMO_RO_PASSWORD` | seeder only | The read-only role to create (password at least 16 characters) |
| `AGENTTRACE_PUBLIC=1` | public server | Required (set by the image) |
| `AGENTTRACE_PUBLIC_ALLOWLIST`, `_STATIC_DIR` | public server | Set by the image |
| `AGENTTRACE_PUBLIC_MAX_CONCURRENCY` | public server | Default 8, at most 10 |
| `AGENTTRACE_PUBLIC_HOST`, `_PORT` | public server | Default `0.0.0.0` and `8080` (a container's address) |

The public server's environment must contain **no** owner password and **no** provider key. Set secrets only in the platform's secret settings, never in files.

### Seeding and the read-only role (one-off, trusted operator)

```bash
# Empty demo database, owner credentials in AGENTTRACE_DB_* (never the development database):
uv run python -m agenttrace.demo.seed --allowlist deploy/demo/evidence.toml --root .
# with AGENTTRACE_DEMO_RO_USER / AGENTTRACE_DEMO_RO_PASSWORD set, it also creates the SELECT-only role,
# reconnects AS that role, and runs the complete public verification (privileges and data).
```

Re-run the role provisioning after any migration that adds a table (there are no default privileges on purpose). If a seed fails after its first import, **drop the database and start over**; nothing is ever deleted by the seeder.

### Run it locally in containers (verification, not deployment)

```bash
export DEMO_OWNER_PASSWORD=...  DEMO_RO_PASSWORD=...        # throwaway local values
docker compose -f deploy/demo/docker-compose.yml up -d demo-db
docker compose -f deploy/demo/docker-compose.yml --profile seed run --rm seed
docker compose -f deploy/demo/docker-compose.yml up -d app    # http://127.0.0.1:8080
docker compose -f deploy/demo/docker-compose.yml down -v      # remove it, including the database volume
```

The database service publishes no port; the app is published on `127.0.0.1` only, runs read-only with all capabilities dropped, and holds only the read-only credentials.

## Refreshing the data safely

The dataset changes only through a **reviewed change to the allowlist**.

1. Produce or choose a run. Make the public copy by the signature-only procedure used for the approved baseline (documented in `evidence/baselines/shopdesk-rag/README.md`): replace provider thinking-block signatures with the documented marker and nothing else, never touching `runs/live`.
2. Validate the copy: `uv run python -m agenttrace.persistence.cli <dir> --validate-only`. Compute its digest: `uv run python -m agenttrace.gate.cli digest <dir>`.
3. Put the directory under `evidence/` (for example `evidence/demo/<suite>/<run id>`) and add an entry (path, digest, suite, **verdict**, label) to `deploy/demo/evidence.toml`. Review it like a baseline update: no secrets, no personal data, no local paths, fictional data only.
4. Merge, then **create a new, empty demo database**, seed it, and switch the public server to it. The seeder never merges into existing data. Do not edit the live database.
5. The server refuses to start if the database does not match the allowlist, so a mismatch fails loudly instead of serving the wrong data.

## Public demo versus local development

| | Local development | Public demo |
|---|---|---|
| Start | `python -m agenttrace.api` and `npm run dev` | `python -m agenttrace.demo.server` (one origin) |
| Database | Your development database, owner role, private evidence | Separate demo database, SELECT-only role, approved evidence only |
| API | At `/`, Swagger UI at `/docs`, raw evidence | At `/api`, no OpenAPI or Swagger, server-side redaction |
| Footer | "Local development only" | "Public read-only demo of fictional ShopDesk data" |
| Configuration | Unchanged by M6.2 | Refuses unsafe configuration |

## Deployment requirements

Not done yet; each needs a decision.

- A container host with **HTTPS** (TLS terminates at the platform; the server sends HSTS), and a **private** PostgreSQL instance with no public port, in its own database.
- A one-off seeding job run from a trusted machine with the owner credentials, against an empty database.
- The public service configured with only the read-only role and no provider keys.
- **Per-IP rate limiting at the edge** if the platform offers it. The app limits total concurrency but cannot trust client addresses behind a proxy.
- Log handling: the access log records method, path and status. Paths contain only public ids.
- A pre-launch check against the live URL: headers, an unknown or private run id returns 404, the redaction sweep, and the footer wording.

## Remaining limits

- The demo is not authenticated and not meant to be. It serves only approved, sanitized, fictional data, so a scraper obtains nothing that is not already public in this repository.
- Verification runs at **startup**. A database changed afterwards by someone with owner access is not re-checked until the next start; the read-only role cannot change it.
- Concurrency is bounded per process. A distributed flood needs the platform's edge protection.
- Saved evidence is consistent with itself and with the allowlist; it does not prove a provider call happened.

## Render (free Docker web service) + Neon (free PostgreSQL): manual setup

Prepared, not performed. The public server needs `AGENTTRACE_DB_SSLMODE=verify-full` and refuses
to start without it (only the local compose file opts out). It binds `0.0.0.0` and uses Render's
`PORT`.

1. **Neon**: create a project and a database. Copy the **direct** host (not the `-pooler` one) and
   the default owner role's credentials. Keep them out of the repository.
2. **Seed once, from your machine, in Windows PowerShell** (the owner credentials never reach
   Render). Passwords are typed or generated into this session's environment only: never in a
   command line, a file or the repository. Docker's `-e NAME` (no value) copies the variable from
   the session, so no password appears in any argument.

   ```powershell
   docker build --target seed -t agenttrace-seed .

   $env:AGENTTRACE_DB_HOST = "<neon direct host, e.g. ep-xxx.region.aws.neon.tech>"  # host only: no URL, no port
   $env:AGENTTRACE_DB_NAME = "<database name>"
   $env:AGENTTRACE_DB_USER = "<neon owner role>"
   $owner = Read-Host "Neon owner password" -AsSecureString
   $env:AGENTTRACE_DB_PASSWORD = [System.Net.NetworkCredential]::new("", $owner).Password
   $env:AGENTTRACE_DB_SSLMODE = "verify-full"
   $env:AGENTTRACE_DEMO_RO_USER = "agenttrace_demo_ro"
   # a new random read-only password (hex needs no escaping); it goes to the clipboard for Render
   $env:AGENTTRACE_DEMO_RO_PASSWORD = -join ((1..32) | ForEach-Object { "{0:x}" -f (Get-Random -Maximum 16) })
   Set-Clipboard $env:AGENTTRACE_DEMO_RO_PASSWORD

   docker run --rm -e AGENTTRACE_DB_HOST -e AGENTTRACE_DB_NAME -e AGENTTRACE_DB_USER `
     -e AGENTTRACE_DB_PASSWORD -e AGENTTRACE_DB_SSLMODE `
     -e AGENTTRACE_DEMO_RO_USER -e AGENTTRACE_DEMO_RO_PASSWORD agenttrace-seed

   # afterwards: paste the read-only password into Render, then clear the session
   Remove-Item Env:AGENTTRACE_DB_PASSWORD, Env:AGENTTRACE_DEMO_RO_PASSWORD; Set-Clipboard " "
   ```

   All seven variables are required: the first five connect as the owner, the last two name the
   SELECT-only role to create. `verify-full` checks the server certificate against the image's
   system CA store (Neon's certificates are publicly signed). (On Neon, `pg_stat_ssl.ssl` reads `false` even over a verified connection, because Neon's proxy terminates TLS; check libpq's `ssl_in_use` and that `sslmode=disable` is refused instead.) The seeder refuses a non-empty
   database, and ends by connecting as the read-only role and running the full verification. The
   seed image holds only `evidence/baselines/` and `evidence/demo/` (the two approved runs plus
   one baseline README).
3. **Render**: New > Web Service > this repository, runtime **Docker**, Dockerfile `./Dockerfile`
   (the default stage is the public server), instance type **Free**. Health check path
   `/api/health`. Environment variables (all of them; no owner password, no provider keys):

   | Variable | Value |
   |---|---|
   | `AGENTTRACE_DB_HOST` | the Neon direct host |
   | `AGENTTRACE_DB_NAME` | the database name |
   | `AGENTTRACE_DB_USER` | `agenttrace_demo_ro` |
   | `AGENTTRACE_DB_PASSWORD` | the read-only password (mark as secret) |
   | `AGENTTRACE_DB_SSLMODE` | `verify-full` |

   Do not set `PORT` (Render does) or `AGENTTRACE_PUBLIC_ALLOW_PLAINTEXT_DB`.
4. **Check the live URL** (see "Deployment requirements"): headers, an unknown run id gives 404,
   and the footer says "Public read-only demo".

Known limits of the free tiers: Render spins the service down when idle and the first request
waits for a cold start; Neon suspends idle compute, and the first connection after that can be
slow. The startup check allows 5 seconds to connect, so a very cold database can make one start
fail closed. Render then restarts the service and the next attempt normally succeeds.
