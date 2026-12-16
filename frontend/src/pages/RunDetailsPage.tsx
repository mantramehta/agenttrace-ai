import { useParams } from "react-router";
import { api } from "../api/client";
import { ApiError } from "../api/errors";
import { useApi } from "../api/useApi";
import { PageHeader, Planned } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { ErrorState, LoadingState } from "../components/StateViews";
import { VerdictChip } from "../components/VerdictChip";
import { parseRunId, routes } from "../routes";

export function RunDetailsPage() {
  const runId = parseRunId(useParams().runId);
  return (
    <>
      <PageHeader
        eyebrow="Run detail"
        title="Run details"
        crumbs={[{ label: "Runs", to: routes.runs() }]}
        description={runId ? <span className="mono break-all text-sm">{runId}</span> : undefined}
      />
      <div className="space-y-6">
        {runId === null ? (
          <ErrorState error={new ApiError("http", "This is not a valid run id.", 404, "invalid run id")} />
        ) : (
          <RunHead runId={runId} />
        )}
        <Planned
          items={[
            "Run summary: verdict, status, version identity, counts, critical violations and the cost breakdown.",
            "Planned cases with their trials, in order, linking to trial details.",
          ]}
        />
      </div>
    </>
  );
}

function RunHead({ runId }: { runId: string }) {
  const { state, retry } = useApi(`run:${runId}`, (signal) => api.getRun(runId, { signal }));
  if (state.status === "loading") return <LoadingState label="Loading run" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={retry} />;
  const run = state.data;
  return (
    <Panel index="A" title="Summary" meta={`GET /runs/${runId.slice(0, 12)}…`}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <VerdictChip value={run.verdict} />
        <span>
          Suite <strong className="mono">{run.suite_id}</strong>
        </span>
        <span className="mono text-sm">
          {run.trials.recorded} of {run.trials.planned} trials recorded
        </span>
      </div>
    </Panel>
  );
}
