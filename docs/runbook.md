# Developer runbook (local PostgreSQL, import and read-only API)

How to run the M3 backend on your own machine. Every command below was run on Windows 11 (PowerShell and Git Bash) from the repository
root. Nothing here calls a model provider or spends money.

> **Local development only, not production-ready.** The API has **no authentication**, and its trace endpoints return sensitive evidence.
> See [Security limitations](#security-limitations) before doing anything else with it.

## 1. Prerequisites

- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 and the dependencies).
- Docker Desktop (Engine and Compose) for the local PostgreSQL 18.
- Node 22.12 or newer with npm, only for the optional dashboard (section 7).
- Git.

```
uv sync
```

## 2. Configure the environment (without exposing a password)

```
cp .env.example .env                  # PowerShell: Copy-Item .env.example .env
```

Open `.env` and set `AGENTTRACE_DB_PASSWORD` to a password you choose (letters and digits are simplest: Docker Compose treats `$` in `.env`
specially). Leave the other `AGENTTRACE_DB_*` values as they are. `.env` is gitignored: never commit it, paste it or print it.

Every command below that needs the database is run as `uv run --env-file .env ...`, so the values reach the program without being typed
into a command line. The host is `127.0.0.1` (not `localhost`: on Windows `localhost` tries IPv6 first and each connection then waits about
2 seconds).

## 3. Start PostgreSQL

```
docker compose up -d --wait           # starts postgres:18 and waits until it is healthy
docker compose ps                     # STATUS should say (healthy)
uv run --env-file .env python -m agenttrace.db.check     # OK: PostgreSQL 18.x reachable at 127.0.0.1:5432/<name>
```

The database is bound to `127.0.0.1` only, and its data lives in the Docker volume `agenttrace-ai_agenttrace_pgdata`.

## 4. Create or upgrade the schema

```
uv run --env-file .env alembic upgrade head      # creates the eight tables (a no-op when already at head)
uv run --env-file .env alembic current           # 7751e3481bb0 (head)
uv run --env-file .env alembic check             # "No new upgrade operations detected." = models and migrations agree
```

Never run `alembic downgrade` on a database you want to keep: a downgrade drops the tables and their data.
`uv run alembic upgrade head --sql` prints the SQL without connecting.

## 5. Import a saved run

Saved real runs live under `runs/live/<run_id>/` (gitignored). Import one run per command; there is no bulk import.

```
uv run python -m agenttrace.persistence.cli runs/live/<run_id> --validate-only    # no database needed
uv run --env-file .env python -m agenttrace.persistence.cli runs/live/<run_id>    # import
```

| Output | Exit | Meaning |
|---|---|---|
| `imported: ...` | 0 | the whole run was stored in one transaction |
| `already present: ... (identical content)` | 0 | nothing was written |
| `rejected: ...` | 1 | missing, malformed or contradictory evidence, or a different run already stored under this run id |
| `failed: ...` | 2 | configuration, database or schema-revision problem; nothing was stored |

The JSON files are only read, never changed. To list the directories: `ls runs/live` (PowerShell: `Get-ChildItem runs/live`).

## 6. Start the read-only API

```
uv run --env-file .env python -m agenttrace.api                  # http://127.0.0.1:8000
uv run --env-file .env python -m agenttrace.api --port 8765      # another port
```

It binds to `127.0.0.1`. Another address is refused unless you pass `--allow-non-loopback`, which you should not do (no authentication).
Stop it with Ctrl+C. Try it:

```
curl http://127.0.0.1:8000/health
curl "http://127.0.0.1:8000/runs?verdict=FAIL&limit=5"
curl "http://127.0.0.1:8000/comparisons?baseline=<run_id>&candidate=<run_id>"
```

Browse and try every endpoint at **http://127.0.0.1:8000/docs** (interactive) or read the schema at `/openapi.json`. Note that the `/docs`
page loads its JavaScript and CSS from a public CDN (jsdelivr), so opening it makes your browser contact that CDN, and it does not work
offline.

## 7. Start the dashboard (frontend, optional)

The React dashboard lives in `frontend/` (M4.1 is only the foundation: routing, a typed API client and placeholder screens). It needs
Node 22.12 or newer and, like the API, is **local only**.

```
docker compose up -d --wait                                  # terminal 1: PostgreSQL (section 3)
uv run --env-file .env python -m agenttrace.api              # terminal 2: API on http://127.0.0.1:8000
cd frontend && npm install && npm run dev                    # terminal 3: dashboard on http://127.0.0.1:5173
```

Open **http://127.0.0.1:5173**. The browser only calls same-origin `/api/...`, and the Vite dev server forwards it to the API, so no
CORS is needed or enabled. If the API runs on another port: `AGENTTRACE_API_URL=http://127.0.0.1:8765 npm run dev` (loopback only; any other
address makes the dev server refuse to start). The header shows whether the API and database are reachable; if not, it names the command to run.

Frontend checks: `cd frontend && npm run check` (typecheck, lint, tests and the API-contract check; run them from PowerShell or WSL, because Vitest can fail under Git Bash on Windows, see `frontend/README.md`). CI runs the same checks plus a production build in its own `frontend` job. After any change to the API's
routes or response models, run `npm run api:generate` and commit `frontend/openapi.json` and `frontend/src/api/schema.d.ts`: a Python test in
the normal suite fails until you do. Details: [frontend/README.md](../frontend/README.md).

## 8. Run the tests

```
uv run pytest                                          # offline suite: no database, no network, no key
uv run --env-file .env pytest -m postgres              # PostgreSQL suite (needs section 3 done)
uv run ruff check . ; uv run ruff format --check . ; uv lock --check
```

The PostgreSQL tests create and drop their own throwaway databases named `agenttrace_tmp_<12 hex>`. A guard refuses any other name, so
they cannot touch `agenttrace_dev`. One test (`test_every_saved_live_run_imports_faithfully_and_idempotently`) is skipped where `runs/` is
absent, as in CI.

## 9. Stop Docker without deleting data

```
docker compose stop                   # stops the container; the data volume is kept
docker compose start                  # starts it again with the same data
docker compose down                   # removes the container and network; the volume is KEPT
```

Do **not** use `docker compose down -v`: `-v` deletes the data volume and everything imported. If you do, see the next section.

## 10. Recover from a failed or lost import

- **An import fails (database down, wrong revision, crash).** The transaction rolls back, so nothing partial is stored, and the JSON files
  are untouched. Fix the cause (`docker compose up -d --wait`, `alembic upgrade head`) and run the same import command again. It is safe to
  repeat: a run that already exists with identical content reports `already present`.
- **`rejected: ... different content`.** A run with that run id is already stored with other data. Nothing was changed. The JSON files are
  the record: decide which copy is right before doing anything else; there is deliberately no overwrite command.
- **The database is lost or was reset.** `docker compose up -d --wait`, `alembic upgrade head`, then import each run directory again with the
  commands in section 5. The database can always be rebuilt from the JSON files.
- **Is it consistent?** `curl http://127.0.0.1:8000/health` reports the database and the schema revision. `GET /runs` lists what is stored.

## Security limitations

The API is a **local development tool**. Before it is reachable by anyone else, all of the following are required, and none exists yet for this
local API. (A **separate, public read-only demo of approved fictional data** has its own server, database role and controls: see
[public-demo.md](public-demo.md). It never uses this API as it runs here.)

1. **Authentication** (who is calling) and **authorization** (who may see which runs).
2. **Evidence-access controls.** `GET /trials/{id}/trace` returns, in full, the agent's system prompt, the whole conversation, tool
   arguments and results, retrieved policy text, the model's output and the provider's opaque reasoning blocks. These were redacted before
   storage, but redaction is best effort (see `agenttrace.redaction`), and this is the most sensitive data the tool holds. Decide what may be
   shown, to whom, and log access.
3. **A least-privilege, read-only database role.** The API already forces every request transaction to `READ ONLY` with a 10-second statement
   timeout, but it connects with the same role as the importer. Create a role with SELECT only and give the API that role.
4. **TLS, rate limiting and request logging** in front of it, and no `/docs` CDN dependency (or serve those assets yourself). The dashboard
   itself loads nothing from a CDN.
5. No CORS is configured on purpose. Add a narrow allowlist only when a browser frontend needs it.

The dashboard adds no protection of its own: it is a client of this unauthenticated API. Its trace inspector (M4.3) keeps span input and output
and judge claim text hidden until the user reveals them, but that is a display choice: the browser has already received the data, so it is not an
access control. Until the items above exist, keep both on
`127.0.0.1`, and do not tunnel, forward, share a screen of trace evidence, or deploy either.
