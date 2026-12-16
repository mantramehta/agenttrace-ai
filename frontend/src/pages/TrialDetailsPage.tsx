import { useParams } from "react-router";
import { api } from "../api/client";
import { ApiError } from "../api/errors";
import { useApi } from "../api/useApi";
import { PageHeader, Planned } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { ErrorState, LoadingState } from "../components/StateViews";
import { VerdictChip } from "../components/VerdictChip";
import { parseTrialId, routes } from "../routes";

export function TrialDetailsPage() {
  const trialId = parseTrialId(useParams().trialId);
  return (
    <>
      <PageHeader
        eyebrow="Trial"
        title="Trial details"
        crumbs={[{ label: "Runs", to: routes.runs() }]}
        description={trialId ? <span className="mono text-sm">{`Trial #${trialId}`}</span> : undefined}
      />
      <div className="space-y-6">
        {trialId === null ? (
          <ErrorState error={new ApiError("http", "This is not a valid trial id.", 404, "invalid trial id")} />
        ) : (
          <TrialHead trialId={trialId} />
        )}
        <Planned
          items={[
            "Trial outcome, finding, errors and cost.",
            "Assertions with their evidence references, in recorded order.",
            "The agent trace and, separately, the judge trace, with the span tree.",
            "Judge result, labeled advisory: it never changes the deterministic outcome.",
            "Detailed span inputs and outputs are sensitive evidence and will need an explicit, deliberate reveal.",
          ]}
        />
      </div>
    </>
  );
}

function TrialHead({ trialId }: { trialId: number }) {
  const { state, retry } = useApi(`trial:${trialId}`, (signal) => api.getTrial(trialId, { signal }));
  if (state.status === "loading") return <LoadingState label="Loading trial" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={retry} />;
  const trial = state.data;
  return (
    <Panel index="A" title="Outcome" meta={`GET /trials/${trialId}`}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <VerdictChip value={trial.outcome} />
        <span>
          Case <strong className="mono">{trial.case_id}</strong>
        </span>
        <span className="mono text-sm">attempt {trial.trial_index}</span>
      </div>
    </Panel>
  );
}
