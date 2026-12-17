import { Link, Outlet, useLocation } from "react-router";
import { useHealth } from "../api/health";
import { type RequestRecord, useLastRequest } from "../api/telemetry";
import { routes } from "../routes";
import { HealthIndicator } from "./HealthIndicator";
import { LogoMark, Wordmark } from "./Logo";
import { RouteErrorBoundary } from "./RouteErrorBoundary";
import { ThemeSelector } from "./ThemeSelector";

// `also`: other URL prefixes that belong to the same section (a trial is part of Runs).
const NAV = [
  { to: routes.overview(), also: [], index: "00", label: "Overview", hint: "Start here" },
  { to: routes.runs(), also: ["/trials"], index: "01", label: "Runs", hint: "Evaluations" },
  { to: routes.comparisons(), also: [], index: "02", label: "Comparisons", hint: "A against B" },
];

function inSection(pathname: string, prefixes: string[]): boolean {
  return prefixes.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`));
}

function statusTone(record: RequestRecord): string {
  if (record.status === null || record.status >= 500) return "text-fail";
  if (record.status >= 400) return "text-inconclusive";
  return "text-pass";
}

/** Execution metadata: the last request the app made, as measured. Nothing here is decoration. */
function TelemetryStrip() {
  const last = useLastRequest();
  return (
    <div
      aria-label="Last API request"
      className="label flex flex-wrap items-center gap-x-5 gap-y-1 border-b border-line bg-surface px-4 py-2 sm:px-6"
    >
      <span>Last request</span>
      {last ? (
        <>
          <span className="mono break-all normal-case tracking-normal text-ink">
            {last.method} {last.path}
          </span>
          <span className={`mono tracking-normal ${statusTone(last)}`}>{last.status ?? "no response"}</span>
          <span className="mono normal-case tracking-normal">{last.ms} ms</span>
        </>
      ) : (
        <span className="mono normal-case tracking-normal">none yet</span>
      )}
    </div>
  );
}

function ConnectionBanner() {
  const { state } = useHealth();
  if (state.kind !== "unreachable") return null;
  return (
    <div role="alert" className="alert mx-4 mt-4 sm:mx-6">
      <p className="label alert-code mb-1">ERR_UNREACHABLE</p>
      <p>
        <strong>Cannot reach the AgentTrace API.</strong> Start PostgreSQL and the API, then use Retry:{" "}
        <code className="mono border border-line bg-surface px-1.5 py-0.5 text-xs">docker compose up -d --wait</code>{" "}
        and{" "}
        <code className="mono border border-line bg-surface px-1.5 py-0.5 text-xs">
          uv run --env-file .env python -m agenttrace.api
        </code>
      </p>
    </div>
  );
}

/** The footer: a different, accurate statement for the public demo than for the local developer app. */
function Disclaimer() {
  const { state } = useHealth();
  const health = state.kind === "connected" || state.kind === "schema_mismatch" ? state.health : null;
  return (
    <p className="label px-4 py-3 normal-case tracking-normal sm:px-6 lg:px-10">
      {health?.public ? (
        <>
          <strong className="mr-2 text-ink">Public read-only demo of fictional ShopDesk data.</strong>
          Two smoke-level runs (one case, one trial each): they show how the platform works, not that an agent is reliable. Provider
          identifiers and opaque provider payloads are removed on the server.
        </>
      ) : (
        <>
          <strong className="mr-2 text-ink">Local development only.</strong>
          The API has no authentication, and trace evidence is sensitive: do not expose or share this app or the API.
        </>
      )}
    </p>
  );
}

export function Layout() {
  const { pathname } = useLocation();
  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[17.5rem_minmax(0,1fr)]">
      <a
        href="#main"
        className="label sr-only focus:not-sr-only focus:absolute focus:left-3 focus:top-3 focus:z-50 focus:bg-accent focus:px-3 focus:py-2 focus:!text-accent-ink"
      >
        Skip to content
      </a>

      {/* One landmark, two shapes: a top bar on small screens, the console rail from lg up. */}
      <header className="flex flex-wrap items-center gap-x-4 gap-y-3 border-b border-line bg-surface px-4 py-3 lg:sticky lg:top-0 lg:h-screen lg:overflow-y-auto lg:flex-col lg:items-stretch lg:gap-0 lg:border-b-0 lg:border-r lg:px-5 lg:py-6">
        <Link to={routes.overview()} className="order-1 flex items-center gap-3 lg:mb-8">
          <LogoMark />
          <Wordmark />
        </Link>

        <div className="order-2 ml-auto flex flex-wrap items-end gap-x-6 gap-y-3 lg:order-3 lg:ml-0 lg:mt-auto lg:flex-col lg:items-stretch lg:gap-y-5">
          <ThemeSelector />
          <HealthIndicator rail />
        </div>

        <nav aria-label="Main" className="order-3 w-full lg:order-2 lg:w-auto">
          <ul className="flex gap-1 overflow-x-auto lg:flex-col lg:gap-0 lg:overflow-visible">
            {NAV.map((item) => {
              const active = inSection(pathname, [item.to, ...item.also]);
              return (
                <li key={item.to}>
                  <Link
                    to={item.to}
                    aria-current={active ? "page" : undefined}
                    className={`group relative flex items-center gap-3 border-l-2 px-3 py-2.5 transition-colors lg:py-3 ${
                      active
                        ? "border-accent bg-accent-soft text-ink"
                        : "border-transparent text-muted hover:border-accent hover:bg-sunken hover:text-ink"
                    }`}
                  >
                    <span aria-hidden="true" className="mono self-start pt-0.5 text-xs text-accent">
                      {item.index}
                    </span>
                    <span className="flex flex-col">
                      <span className="text-sm font-semibold">{item.label}</span>
                      <span aria-hidden="true" className="label hidden normal-case tracking-normal lg:block">
                        {item.hint}
                      </span>
                    </span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </nav>
      </header>

      <div className="flex min-w-0 flex-col">
        <TelemetryStrip />
        <ConnectionBanner />
        <main id="main" className="w-full max-w-[1680px] flex-1 px-4 py-8 sm:px-6 lg:px-8 lg:py-10">
          {/* keyed by path: moving to another page gives a crashed page a fresh start */}
          <RouteErrorBoundary key={pathname}>
            <Outlet />
          </RouteErrorBoundary>
        </main>
        <footer className="border-t border-line bg-surface">
          <div className="caution" aria-hidden="true" />
          <Disclaimer />
        </footer>
      </div>
    </div>
  );
}
