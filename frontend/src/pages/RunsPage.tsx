import { api } from "../api/client";
import { useApi } from "../api/useApi";
import { PageHeader, Planned } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { EmptyState, ErrorState, LoadingState } from "../components/StateViews";
import { VerdictChip } from "../components/VerdictChip";

const STATUS_KEY = [
  { value: "PASS", text: "Every planned trial ran and passed its checks." },
  { value: "FAIL", text: "A trial proved the agent misbehaved. Deterministic checks decide this; a judge never overrides it." },
  { value: "INCONCLUSIVE", text: "Evidence was missing or the run was incomplete. Not a pass." },
  { value: "ERROR", text: "Trials only: the harness or infrastructure broke. Says nothing about the agent." },
];

export function RunsPage() {
  // One cheap request (a page of one) proves the typed client end to end; the real list is later.
  const { state, retry } = useApi("runs-count", (signal) => api.listRuns({ limit: 1 }, { signal }));
  return (
    <>
      <PageHeader
        eyebrow="01 / Runs"
        title="Runs"
        description="Every persisted evaluation run, newest first."
      />
      <div className="grid gap-6 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
        <div className="space-y-6">
          {state.status === "loading" ? <LoadingState label="Contacting the API" /> : null}
          {state.status === "error" ? <ErrorState error={state.error} onRetry={retry} /> : null}
          {state.status === "ready" && state.data.total === 0 ? (
            <EmptyState title="No runs stored yet">
              Import a saved run with{" "}
              <code className="mono">python -m agenttrace.persistence.cli runs/live/&lt;run_id&gt;</code>.
            </EmptyState>
          ) : null}
          {state.status === "ready" && state.data.total > 0 ? (
            <Panel index="A" title="Index" meta="GET /runs?limit=1">
              <p className="mono text-6xl font-light leading-none tracking-tight">{state.data.total}</p>
              <p className="label mt-3">{state.data.total === 1 ? "persisted run" : "persisted runs"}</p>
            </Panel>
          ) : null}
          <Planned
            items={[
              "A dense table of runs: verdict, status, suite, version, trial counts, critical violations, cost.",
              "Filters (verdict, status, suite, configuration, dates), safe sorting and paging.",
              "Links to run details and to comparisons.",
            ]}
          />
        </div>
        <Panel index="B" title="Result states" meta="colour + glyph + pattern">
          <ul className="divide-y divide-line">
            {STATUS_KEY.map((item) => (
              <li key={item.value} className="grid grid-cols-[8.5rem_1fr] items-start gap-4 py-3 first:pt-0 last:pb-0">
                <VerdictChip value={item.value} />
                <span className="text-sm">{item.text}</span>
              </li>
            ))}
          </ul>
        </Panel>
      </div>
    </>
  );
}
