# AgentTrace frontend

The AgentTrace dashboard: Overview, runs, trial evidence, trace inspector, groundedness judge and comparisons.
React + TypeScript + Vite + Tailwind CSS. It reads the **read-only** AgentTrace API and nothing else.

The same build runs in two configurations:

| | Local development | Public demo |
|---|---|---|
| Served by | `npm run dev` (Vite, `127.0.0.1:5173`), proxying `/api` to the local API | `python -m agenttrace.demo.server`, same origin as the API |
| Data | Your development database, including private evidence | Two approved, sanitized, fictional runs only |
| Footer and rail | "Local development only" | "Public read-only demo of fictional ShopDesk data" (shown when `/health` reports `public: true`) |
| Live | | https://agenttrace-ai.onrender.com ([docs/public-demo.md](../docs/public-demo.md)) |

> **The local setup is for local development only.** The local API has no authentication, and trace evidence is
> sensitive. Do not deploy, tunnel or share the local app or API. See [docs/runbook.md](../docs/runbook.md#security-limitations).
> The public demo is a separate, hardened configuration over approved data, described in
> [docs/public-demo.md](../docs/public-demo.md).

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

| Path | Screen |
|---|---|
| `/` | **Overview:** what the tool does, links to explore, evidence counted from the stored runs, how it works, and the PR #2 gate example (M6.3A) |
| `/runs` | **Runs:** filterable, sortable, paginated table of stored evaluation runs |
| `/runs/:runId` | **Run details:** verdict, cost, identity, trials needing attention, every case and trial (invalid ids make no request) |
| `/trials/:trialId` | **Trial details:** outcome, execution facts, what did not pass, every assertion in recorded order, the **groundedness judge** panel and the **trace inspector** |
| `/comparisons?baseline=&candidate=` | **Comparisons:** choose a baseline and a candidate run, then the comparison engine's result |
| anything else | not-found page |

Run details links to the comparison page with the run as baseline or as candidate.

### Runs page and its URL

All list state lives in the address, so a list can be bookmarked, and the browser's back and forward buttons restore it exactly.

| Parameter | Meaning | Notes |
|---|---|---|
| `verdict` | `PASS`, `FAIL`, `INCONCLUSIVE`, `ERROR` | segmented buttons |
| `status` | run status | select |
| `suite` | suite id | **text input** (applied on Enter or leaving the field, validated inline); there is no suite dropdown because the API has no suite list yet |
| `config` | exact configuration hash | dropdown when the version list is complete, otherwise `version` name text input |
| `from`, `to` | `YYYY-MM-DD`, **UTC**, both days inclusive | `to` maps to the API's exclusive `started_to` (next day) |
| `sort` | one of the API's seven sorts | clicking a column header cycles it; `aria-sort` is set |
| `size` | `20`, `50`, `100` | rows per page |
| `page` | 1-based | reset to 1 whenever any filter, sort or size changes |

Defaults are omitted from the address. Invalid values are ignored, applied options still work, and a notice names what was ignored. A page past the end says so and
offers "Go to the last page" (the API caps `offset` at 10,000, so deeper pages are refused rather than requested). A request that is superseded (a newer filter, a
page change) is aborted and its late response is discarded, so an old answer can never replace a newer one.

### Reading evidence

- **Times are UTC everywhere** and labelled (`Started (UTC)`, `UTC` suffixes on the detail pages).
- **Costs keep the backend's meaning.** An exact amount is shown as `$x`. A partial one reads "at least $known, at most $upper". Embedding cost is only ever an upper
  bound and reads "at most $x" with a note that it is not spending. Unknown reads "not recorded". Agent, judge and embedding amounts are listed separately and never added
  together or rounded. Known zero (`$0`) and unknown are different things.
- **Failures come first.** FAIL rows carry a red edge; run details list "Trials needing attention" (including errored trials, which are labelled as harness problems, not
  failures) and open only the cases that need a look; the trial page has a "What did not pass" summary with jump links.
- **Assertions keep the order the evaluator recorded them**, numbered, with the critical ones marked. Their `expected` and `actual` values are not put in the page until
  you open them, and are clipped at 4,000 characters; evidence references show only a kind and an id.

### Trace inspector (trial page, panel F)

- **Agent and judge traces are separate tabs** (arrow keys switch them). A missing trace is said to be missing.
- **The span tree** shows each span under its parent, children in the order they were recorded (a depth-first walk of `parent_span_id`; nothing is re-sorted).
  Each row has the kind, name, status (shown only when not `ok`), duration and a bar placing it on the trace's timeline. A span with no recorded end is marked
  `open` with a hatched bar to the end of the trace: no duration is invented. A span whose parent is not in the trace is shown as a root and flagged.
- **Keyboard:** Up/Down move, Home/End jump, Right expands or enters the first child, Left collapses or goes to the parent. Selection follows focus.
- **Selected span:** exact recorded UTC timestamps (all fractional digits), the measured duration, its offset from the trace start (computed from the
  microsecond timestamps), parent and child links, any recorded error, and every attribute. Model calls also show token usage and each attempt (HTTP status,
  category, duration, wait); retrievals show the ranking (ranks, chunk ids, versions, scores and whether each was supplied, no text).
- **Free text in metadata is hidden too:** an error's type is shown but its message needs a reveal (exception text can quote tool arguments), and an attribute value is shown automatically only if it is a number, a boolean or a short string without whitespace (ids, versions, hashes); other values show their length until revealed.
- **Recorded input and output are hidden** behind "Show input" / "Show output". Nothing of them is in the page until you press the button, they are hidden again when you
  select another span, and `provider_raw` blocks (the provider's exact payloads, which can include reasoning) need a second, separate reveal. Revealed values are rendered as
  text or pretty-printed JSON only, field by field, clipped at 12,000 characters per field unless you ask for all of it.

### Groundedness judge (trial page, panel E)

- Always states: "The judge evaluates selected policy claims. It does not verify every statement or override deterministic safety checks.", plus the API's own note,
  and shows the stored trial outcome first. The judge is one non-critical assertion: it never overrides a deterministic check or causes a critical violation, but it counts toward the outcome
  (failed, inconclusive, or an error). An invalid or failed judge response is shown as a recorded ERROR, an evaluator problem and not a demonstrated agent failure.
- Shows each result's status (`assessed`, `not assessed`, `invalid response`, `judge error`), verdict and reason exactly as stored, the claim classifications in recorded order
  with their citations, the passages given to the judge (references and content hashes; the passage text is not stored with the result), problems found in the judge's output,
  template version and SHA-256, model, response id, tokens, and the cost as the API's exact decimal string (`not recorded` when null, `$0` for a known zero).
- **Claim text and the judge's explanations are hidden** until "Show claim text": the claims are quoted from the agent's answer.

### Comparisons (M4.4)

- **Selection lives in the address** (`?baseline=<run id>&candidate=<run id>`, baseline first). Each choice, swap or clear is a new history entry, so Back and
  Forward step through the pairs. Invalid ids are ignored and named, never sent. A run is never compared with itself: the run list disables it, and a same-run
  address shows a notice without calling the API.
- **Choosing runs:** the stored runs, one page at a time from `GET /runs` ("Showing 1–20 of N", never presented as the whole list). Once a run is chosen the list
  starts at that run's suite, a convenience you can turn off; a run id can also be typed for a run many pages away. Each chosen side shows its verdict, suite,
  version, start time and trial counts.
- **The API decides.** `GET /comparisons` alone decides whether a pair can be compared and what the result is. Its refusal (HTTP 422 `not comparable: …`) is shown
  with the engine's own reason and no result. No comparison rule is reimplemented in the browser, and a malformed comparison is refused as a whole.
- **Result:** the caveat first ("Observed differences are not statistical proof of improvements or regressions." and "A judge result counts toward a trial's outcome but never overrides a
  deterministic safety check, and an invalid judge response is an error, not an agent failure.", plus the engine's caveat verbatim); a summary of regression observed and case labels with links to each observed regression; the
  groundedness judge's coverage notes when sent; baseline and candidate side by side (verdict, outcome counts, critical violations, cost), rows that differ marked;
  then every case in the engine's order with its label (`observed regression`, `observed fix`, `changed`, `unchanged`), proven failures and critical violations
  baseline → candidate, vacuous passes, outcome counts, each run's own trial links (from `GET /runs/{id}/cases`, never paired across runs), and every assertion's
  counts in the engine's order (by assertion id), differing rows marked and vacuous passes ("no checkable statement") counted apart.
- **Costs:** each total as the engine computed it: exact `$x`, or "at least $known, at most $upper" with the reason (unpriced requests, or an embeddings upper bound
  that is not measured spending), or "no cost record". The difference is the API's `cost_difference`, formatted by text only (no floating point): exact when both totals
  are exact, otherwise "unknown". The API's `upper_bound_usd` difference is the candidate's upper bound minus the baseline's; it is shown, when the exact difference is
  unknown, labelled "Difference of the upper bounds" and explicitly not spending and not a bound on the actual difference.

## Design system

A precision-instrument / engineering-console look, deliberately not a generic SaaS dashboard. All of it lives in `src/index.css` and a handful of components.

- **Typography:** readability first. The system sans carries titles, navigation, labels and prose. JetBrains Mono (variable, OFL licence, self-hosted: one 40 KB
  Latin file, no CDN) is kept for data: ids, metrics, timestamps, status codes, code and error codes, with tabular figures. The brand wordmark is also mono. The font is
  a build-time dev dependency (Vite bundles it), so the runtime dependency list is unchanged.
- **Layout:** a left console rail (indexed channels `00 OVERVIEW`, `01 RUNS`, `02 COMPARISONS`, the link lamp and a mode readout: local or public demo) on wide screens, and a compact top
  bar with tab navigation on small ones. Above the page, a **telemetry strip** shows the last real API request: method, path, status and measured latency
  (the health poll is deliberately not shown). Nothing in it is decoration.
- **Surfaces:** hairline-ruled panes with square corners, crop-mark ticks (drawn with gradients, brightening on hover) and a ruled header strip with an index tag,
  over a barely visible measurement grid. No rounded cards, gradients or glass effects.
- **Result colours:** each of PASS, FAIL, INCONCLUSIVE and ERROR has a hue, a glyph and a pattern (INCONCLUSIVE is ruled, ERROR is hatched), so none relies on colour
  alone. ERROR means the harness broke and is never shown as FAIL. The brand accent is cobalt; the mark is a trace waterfall with a highlighted critical path.
- **Themes:** light (warm paper and concrete) and dark. A Light / Dark / System selector (M6.1) stores a forced choice under one `localStorage` key
  (`agenttrace.theme`); System stores nothing and follows the OS live. A tiny same-origin script applies a stored choice before first paint.
  `tests/contrast.test.ts` reads the real stylesheet and requires WCAG AA contrast for every text pair in both themes.
- **Motion:** purposeful and small: a recessed nav hover with an accent rule, a slow breathing link lamp while connected, a signal sweep while loading. All of it
  stops under `prefers-reduced-motion`.
- **Accessibility:** skip link, one banner, main and footer landmark, exact current-page marking (a trial counts as part of Runs), visible focus rings, live
  status text for the link lamp, and a page-level error boundary so a malformed response never blanks the console.

## Security posture

- No secrets reach the browser: the app reads no `import.meta.env`, `process.env` or cookies, and Vite is configured with
  `envDir: false`, so no `.env` file is ever loaded. The only browser storage is the theme key, used only in `src/theme.ts`. Tests fail if that changes.
- No external assets: no CDN, no analytics, no remote fonts (the one font is bundled from `node_modules`). (Unlike FastAPI's `/docs` page, which loads from a CDN.)
- No raw HTML injection (`dangerouslySetInnerHTML` is banned by a test), no source maps in the build.
- Recorded span input and output (system prompts, conversations, tool arguments, model output, `provider_raw` reasoning blocks) and judge claim text
  are shown only after a deliberate reveal, rendered as text, and hidden again on another selection. **This is a display choice, not access control:** the
  browser already received the data, and the API returns it to anyone who can reach it. Locally, that is why the API must stay on `127.0.0.1`
  (see the runbook's security limitations). The public demo instead limits what the database can contain and redacts provider metadata
  server-side ([docs/public-demo.md](../docs/public-demo.md)), with a strict Content-Security-Policy that allows only same-origin scripts, styles and requests.

## Layout

```
frontend/
  openapi.json            generated snapshot of the API schema (committed, checked)
  scripts/                dump_openapi.py (prints the schema), api-types.mjs (generate / check)
  src/api/                schema.d.ts (generated), types.ts, client.ts, telemetry.ts, errors.ts, useApi.ts, health.tsx
  src/components/         Layout (rail, telemetry strip), Logo, Panel, VerdictChip, HealthIndicator, StateViews, PageHeader, RouteErrorBoundary
  src/pages/              Overview, Runs, Run details, Trial details, Comparisons, Not found
  tests/                  node-side tests: proxy validation, colour contrast and security guards
```
