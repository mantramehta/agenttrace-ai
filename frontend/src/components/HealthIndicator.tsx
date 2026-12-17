import { type HealthState, useHealth } from "../api/health";

interface Presentation {
  label: string;
  detail: string;
  tone: "ok" | "warn" | "danger" | "neutral";
}

function present(state: HealthState): Presentation {
  switch (state.kind) {
    case "checking":
      return { label: "Checking API", detail: "Contacting the local API…", tone: "neutral" };
    case "connected":
      return {
        label: "API connected",
        detail: `Database reachable, schema ${state.health.schema_revision ?? "unknown"}.`,
        tone: "ok",
      };
    case "schema_mismatch":
      return {
        label: "Schema mismatch",
        detail: `Database is at ${state.health.schema_revision ?? "no revision"}, the API expects ${state.health.expected_revision}. Run the migrations.`,
        tone: "warn",
      };
    case "database_unavailable":
      return { label: "Database unavailable", detail: "The API is running but cannot reach PostgreSQL.", tone: "danger" };
    case "unreachable":
      return { label: "API unreachable", detail: "The local API is not answering.", tone: "danger" };
  }
}

// The lamp takes the colour of the matching result state; the words always say the same thing.
const LAMP = {
  ok: "text-pass",
  warn: "text-inconclusive",
  danger: "text-fail",
  neutral: "text-muted",
} as const;

/** The link status lamp. On wide screens the rail adds the schema line under it (`rail`). */
export function HealthIndicator({ rail = false }: { rail?: boolean }) {
  const { state, recheck } = useHealth();
  const { label, detail, tone } = present(state);
  const health = state.kind === "connected" || state.kind === "schema_mismatch" ? state.health : null;
  const schema = health ? (health.schema_revision ?? "none") : null;
  const mode = health?.public ? "read-only · public demo" : "read-only · local";
  return (
    <div className="flex flex-col gap-2">
      <div
        role="status"
        aria-live="polite"
        title={detail}
        className="flex items-center gap-2 border border-line bg-sunken px-2.5 py-1.5 sm:gap-2.5 sm:px-3"
      >
        <span aria-hidden="true" className={`led ${LAMP[tone]} ${tone === "ok" ? "led-live" : ""}`} />
        <span className="label whitespace-nowrap text-ink">{label}</span>
        <span className="sr-only">. {detail}</span>
      </div>
      {rail ? (
        <dl aria-hidden="true" className="label hidden grid-cols-[auto_1fr] gap-x-3 gap-y-1 lg:grid">
          <dt>Schema</dt>
          <dd className="mono truncate normal-case tracking-normal text-ink">{schema ?? "—"}</dd>
          <dt>Mode</dt>
          <dd className="mono normal-case tracking-normal text-ink">{mode}</dd>
        </dl>
      ) : null}
      {state.kind !== "connected" && state.kind !== "checking" ? (
        <button
          type="button"
          onClick={recheck}
          className="label border border-line-strong bg-surface px-3 py-1 text-ink transition-colors hover:border-accent hover:text-accent"
        >
          Retry
        </button>
      ) : null}
    </div>
  );
}
