import type { ReactNode } from "react";
import type { ApiError } from "../api/errors";

export function LoadingState({ label = "Loading…" }: { label?: string }) {
  return (
    <div role="status" aria-live="polite" className="border border-line bg-surface p-4">
      <p className="label mb-3 text-ink">{label}</p>
      <div className="sweep" aria-hidden="true" />
    </div>
  );
}

function describe(error: ApiError): { code: string; title: string; hint: string } {
  if (error.unreachable) {
    return {
      code: "ERR_UNREACHABLE",
      title: "Cannot reach the API",
      hint: "The API is not answering. Try again in a moment. If you run AgentTrace locally, start it with `uv run --env-file .env python -m agenttrace.api`.",
    };
  }
  if (error.databaseUnavailable) {
    return {
      code: "ERR_DATABASE",
      title: "Database unavailable",
      hint: "The database is not answering. Try again in a moment. If you run AgentTrace locally, start PostgreSQL with `docker compose up -d --wait`.",
    };
  }
  if (error.notFound) return { code: "ERR_NOT_FOUND", title: "Not found", hint: error.message };
  if (error.kind === "invalid_response") {
    return {
      code: "ERR_RESPONSE",
      title: "Unexpected response",
      hint: "The API answered, but not with data this app understands.",
    };
  }
  return { code: "ERR_REQUEST", title: "Request failed", hint: error.message };
}

export function ErrorState({ error, onRetry }: { error: ApiError; onRetry?: () => void }) {
  const { code, title, hint } = describe(error);
  return (
    <div role="alert" className="alert">
      <p className="label alert-code mb-1">
        {code}
        {error.status ? ` · HTTP ${error.status}` : ""}
      </p>
      <p className="text-lg font-semibold">{title}</p>
      <p className="mt-1 text-sm">{hint}</p>
      {onRetry && !error.notFound ? (
        <button
          type="button"
          onClick={onRetry}
          className="label mt-3 border border-fail bg-surface px-3 py-1.5 text-ink transition-colors hover:bg-sunken"
        >
          Retry
        </button>
      ) : null}
    </div>
  );
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="border border-dashed border-line-strong bg-surface p-8 text-center">
      <p className="mb-2 font-semibold">{title}</p>
      {children ? <div className="text-sm text-muted">{children}</div> : null}
    </div>
  );
}
