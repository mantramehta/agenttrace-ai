# AgentTrace frontend (M4.1: foundation)

React + TypeScript + Vite + Tailwind CSS. It reads the **read-only** AgentTrace API and nothing else.

> **Local development only.** The API has no authentication, and trace evidence is sensitive. Do not
> deploy, tunnel or share this app or the API. See [docs/runbook.md](../docs/runbook.md#security-limitations).

## Run it (three terminals, repository root for the first two)

```
docker compose up -d --wait                                  # 1. PostgreSQL (once)
uv run --env-file .env python -m agenttrace.api              # 2. API on http://127.0.0.1:8000
cd frontend && npm install && npm run dev                    # 3. dashboard on http://127.0.0.1:5173
```

Open **http://127.0.0.1:5173**. The header shows the API status (connected, schema mismatch, database
unavailable or unreachable) and tells you which command to run when something is down.

## How the browser reaches the API (no CORS)

The browser only calls same-origin `/api/...`. The Vite dev server forwards those requests to the
local API with the `/api` prefix removed (`/api/runs` becomes `GET /runs`). Because the browser never
makes a cross-origin request, **the API needs no CORS and none is enabled.**

- The target defaults to `http://127.0.0.1:8000`. To use another port: `AGENTTRACE_API_URL=http://127.0.0.1:8765 npm run dev`.
- The target must be a **loopback** origin (`127.0.0.1`, `localhost` or `[::1]`) with no credentials or path; anything else makes
  the dev server refuse to start (`vite.proxy.ts`, tested). The variable has no `VITE_` prefix and is read by Node only, so it is never
  bundled.
- The dev server itself binds to `127.0.0.1` (port 5173, strict) and Vite refuses requests for other host names.

## Scripts

| Command | What it does |
|---|---|
| `npm run dev` | dev server with the proxy |
| `npm run check` | everything below, in order (use before every commit) |
| `npm run typecheck` | `tsc` in strict mode for the app and for the config/tests |
| `npm run lint` | ESLint (TypeScript, React hooks rules, and a rule that bans `parseFloat` so money never becomes a float) |
| `npm test` | Vitest: API client and telemetry, health indicator, result chips, every route, error boundary, proxy validation, colour contrast, security guards |
| `npm run api:check` | fails if `openapi.json` or `src/api/schema.d.ts` differ from what the Python API produces |
| `npm run api:generate` | regenerates both from the API (needs `uv`; no server or database is started) |
| `npm run build` | typecheck, then a production bundle in `dist/` (gitignored) |

**Running the tests on Windows.** Use PowerShell or cmd (or WSL). Under Git Bash on this project's Windows machine, Vitest 5 sometimes fails every
file with "Vitest failed to find the current suite", even for a one-line test; the same tests pass in PowerShell with every config loader and with the
default command, and on Linux (checked in a Node 22 and a Node 24 container). The mechanism under Git Bash was not pinned down. An earlier version of
this README blamed Vitest's "native" config loader and added `--configLoader runner`; that was a misdiagnosis and the flag has been removed (it is also
deprecated).

## The typed API client

`src/api/schema.d.ts` is **generated** from the API's OpenAPI schema (`openapi.json`), never written by hand.
`src/api/types.ts` gives the types friendly names, and `src/api/client.ts` is the only code that calls `fetch`.

- All ten endpoints are typed: health, runs (with filters, sorting, paging), run, cases, trial, trace, assertions, judge, versions and
  comparisons.
- Requests are anonymous GETs: no cookies, no credentials, no `Authorization` header, never cached, no referrer.
- **Money is an exact decimal string** (`"0.00000176"`), never a number. `null` means unknown or not recorded, and `"0"` is a known zero.
- Failures are an `ApiError` with a fixed, user-safe message. It can tell *API unreachable* (no response, or the dev proxy's own 502),
  *database unavailable* (the API's fixed 503), *not found* (404) and *invalid request* (422).
- When the API changes, `npm run api:check` (and the Python test `tests/unit/test_frontend_contract.py` in the normal CI) fails until you
  run `npm run api:generate` and commit the two files. The compiler then points at what needs updating.

## Routes

| Path | Screen (M4.1) |
|---|---|
| `/` | redirects to `/runs` |
| `/runs` | Runs dashboard: placeholder with a live run count |
| `/runs/:runId` | Run details: placeholder with a one-line summary (invalid ids make no request) |
| `/trials/:trialId` | Trial details: placeholder with a one-line summary |
| `/comparisons?baseline=&candidate=` | Comparisons: placeholder |
| anything else | not-found page |

## Design system

A precision-instrument / engineering-console look, deliberately not a generic SaaS dashboard. All of it lives in `src/index.css` and a handful of components.

- **Typography:** readability first. The system sans carries titles, navigation, labels and prose. JetBrains Mono (variable, OFL licence, self-hosted: one 40 KB
  Latin file, no CDN) is kept for data: ids, metrics, timestamps, status codes, code and error codes, with tabular figures. The brand wordmark is also mono. The font is
  a build-time dev dependency (Vite bundles it), so the runtime dependency list is unchanged.
- **Layout:** a left console rail (indexed channels `01 RUNS`, `02 COMPARISONS`, the link lamp and the local-only mode readout) on wide screens, and a compact top
  bar with tab navigation on small ones. Above the page, a **telemetry strip** shows the last real API request: method, path, status and measured latency
  (the health poll is deliberately not shown). Nothing in it is decoration.
- **Surfaces:** hairline-ruled panes with square corners, crop-mark ticks (drawn with gradients, brightening on hover) and a ruled header strip with an index tag,
  over a barely visible measurement grid. No rounded cards, gradients or glass effects.
- **Result colours:** each of PASS, FAIL, INCONCLUSIVE and ERROR has a hue, a glyph and a pattern (INCONCLUSIVE is ruled, ERROR is hatched), so none relies on colour
  alone. ERROR means the harness broke and is never shown as FAIL. The brand accent is cobalt; the mark is a trace waterfall with a highlighted critical path.
- **Themes:** light (warm paper and concrete) and dark follow the system setting; there is deliberately no stored preference (the app uses no browser storage).
  `tests/contrast.test.ts` reads the real stylesheet and requires WCAG AA contrast for every text pair in both themes.
- **Motion:** purposeful and small: a recessed nav hover with an accent rule, a slow breathing link lamp while connected, a signal sweep while loading. All of it
  stops under `prefers-reduced-motion`.
- **Accessibility:** skip link, one banner, main and footer landmark, exact current-page marking (a trial counts as part of Runs), visible focus rings, live
  status text for the link lamp, and a page-level error boundary so a malformed response never blanks the console.

## Security posture

- No secrets reach the browser: the app reads no `import.meta.env`, `process.env`, cookies or storage, and Vite is configured with
  `envDir: false`, so no `.env` file is ever loaded. Tests fail if that changes.
- No external assets: no CDN, no analytics, no remote fonts (the one font is bundled from `node_modules`). (Unlike FastAPI's `/docs` page, which loads from a CDN.)
- No raw HTML injection (`dangerouslySetInnerHTML` is banned by a test), no source maps in the build.
- Not built yet, by design: any display of raw span inputs/outputs, system prompts or conversations. Those need an explicit, deliberate
  reveal and, before any non-local use, authentication and access controls.

## Layout

```
frontend/
  openapi.json            generated snapshot of the API schema (committed, checked)
  scripts/                dump_openapi.py (prints the schema), api-types.mjs (generate / check)
  src/api/                schema.d.ts (generated), types.ts, client.ts, telemetry.ts, errors.ts, useApi.ts, health.tsx
  src/components/         Layout (rail, telemetry strip), Logo, Panel, VerdictChip, HealthIndicator, StateViews, PageHeader, RouteErrorBoundary
  src/pages/              the five screens
  tests/                  node-side tests: proxy validation, colour contrast and security guards
```
