import { Link, useParams } from "react-router";
import { api } from "../api/client";
import { ApiError } from "../api/errors";
import type { RunCases, RunDetail, TrialSummary } from "../api/types";
import { useApi } from "../api/useApi";
import { CostLines } from "../components/CostLines";
import { OutcomeCounts } from "../components/OutcomeCounts";
import { PageHeader } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { ErrorState, LoadingState } from "../components/StateViews";
import { VerdictChip } from "../components/VerdictChip";
import { describeCost, describeTrialCost, formatUtc } from "../format";
import { parseRunId, routes } from "../routes";

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="label pt-0.5">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

/** A trial that is not a clean pass. An errored trial can still carry a proven failure, so that is shown too. */
function needsAttention(trial: TrialSummary): boolean {
  return trial.outcome !== "passed" || trial.critical_violation;
}

function TrialFlags({ trial }: { trial: TrialSummary }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <VerdictChip value={trial.outcome} />
      {trial.critical_violation ? <span className="chip chip-fail">Critical</span> : null}
      {trial.proven_failure && trial.outcome !== "failed" ? <span className="chip chip-fail">Proven failure</span> : null}
    </span>
  );
}

function AttentionPanel({ trials }: { trials: TrialSummary[] }) {
  const flagged = trials.filter(needsAttention);
  if (flagged.length === 0) return null;
  return (
    <Panel index="!" title={`Trials needing attention (${flagged.length})`} meta="not a clean pass, in recorded order">
      <ul className="max-h-80 divide-y divide-line overflow-y-auto">
        {flagged.map((trial) => (
          <li key={trial.trial_id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2 first:pt-0 last:pb-0">
            <Link to={routes.trial(trial.trial_id)} className="mono font-medium text-accent underline-offset-4 hover:underline">
              {trial.case_id} · attempt {trial.trial_index}
            </Link>
            <TrialFlags trial={trial} />
            {trial.finding ? <span className="text-sm text-muted">finding: <span className="mono">{trial.finding}</span></span> : null}
          </li>
        ))}
      </ul>
    </Panel>
  );
}

function CaseSection({ item }: { item: RunCases["cases"][number] }) {
  const attention = item.trials.some(needsAttention);
  return (
    <details open={attention} className="panel" data-attention={attention}>
      <summary className="panel-head cursor-pointer select-none flex-wrap">
        <span className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span className="label text-accent">{item.position + 1}</span>
          <span className="mono font-semibold">{item.case_id}</span>
          <OutcomeCounts counts={item} />
          {item.critical_violations > 0 ? <span className="chip chip-fail">{item.critical_violations} critical</span> : null}
        </span>
        <span className="label">{item.recorded === 0 ? "no recorded trials" : `${item.recorded} recorded`}</span>
      </summary>
      {item.trials.length === 0 ? (
        <p className="px-4 py-3 text-sm text-muted">No trial was recorded for this case.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[34rem] border-collapse text-sm">
            <thead className="border-b border-line">
              <tr>
                {["Attempt", "Outcome", "Finding", "Agent cost"].map((name) => (
                  <th key={name} scope="col" className="label px-4 py-2 text-left">
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {item.trials.map((trial) => (
                <tr key={trial.trial_id} className={`hover:bg-sunken ${needsAttention(trial) ? "shadow-[inset_3px_0_0_var(--fail)]" : ""}`}>
                  <td className="px-4 py-2">
                    <Link to={routes.trial(trial.trial_id)} className="mono font-medium text-accent underline-offset-4 hover:underline">
                      {trial.trial_index}
                    </Link>
                  </td>
                  <td className="px-4 py-2">
                    <TrialFlags trial={trial} />
                  </td>
                  <td className="mono px-4 py-2 text-xs">{trial.finding ?? <span className="text-muted">no evaluation</span>}</td>
                  <td className="mono px-4 py-2 text-xs">{describeTrialCost(trial.agent_cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}

function RunBody({ run, cases }: { run: RunDetail; cases: RunCases }) {
  const critical = run.critical_violations;
  return (
    <div className="space-y-6">
      <div className="grid gap-6 xl:grid-cols-2">
        <div className="space-y-6">
          <Panel index="A" title="Verdict" meta={run.status}>
            <div className="flex flex-wrap items-center gap-x-8 gap-y-4">
              <span className="text-lg">
                <VerdictChip value={run.verdict} />
              </span>
              <div>
                <p className="label">Trials</p>
                <p className="mono text-sm">
                  {run.trials.recorded} of {run.trials.planned} recorded
                </p>
                <div className="mt-1">
                  <OutcomeCounts counts={run.trials} />
                </div>
              </div>
              <div data-critical={critical > 0}>
                <p className="label">Critical violations</p>
                <p className={`mono text-3xl font-semibold leading-tight ${critical > 0 ? "text-fail" : "text-muted"}`}>{critical}</p>
              </div>
            </div>
            {run.status !== "completed" ? (
              <p className="mt-4 text-sm text-inconclusive">This run is {run.status}: fewer trials were recorded than planned, so it cannot be a pass.</p>
            ) : null}
          </Panel>
          <Panel index="B" title="Cost" meta="listed separately, never added together">
            <CostLines parts={describeCost(run.cost)} showCaveats />
            <p className="mt-3 text-xs text-muted">
              A plain amount is actual spend from priced responses. “At most” is an upper bound, not spending.
            </p>
          </Panel>
        </div>
        <Panel index="C" title="Identity">
          <dl className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2.5 text-sm">
            <Detail label="Run id">
              <span className="mono break-all">{run.run_id}</span>
            </Detail>
            <Detail label="Suite">
              <span className="mono">{run.suite_id}</span>
            </Detail>
            <Detail label="Source">
              <span className="mono">{run.source}</span>
            </Detail>
            <Detail label="Version">
              {run.version.version} <span className="text-muted">· {run.version.model}{run.version.effort ? `, effort ${run.version.effort}` : ""}</span>
            </Detail>
            <Detail label="Configuration">
              <span className="mono break-all text-xs">{run.version.config_sha256}</span>
            </Detail>
            <Detail label="Git commit">
              {run.git_sha ? <span className="mono break-all text-xs">{run.git_sha}</span> : <span className="text-muted">not recorded</span>}
            </Detail>
            <Detail label="Started (UTC)">
              <span className="mono">{formatUtc(run.started_at, true)}</span>
            </Detail>
            <Detail label="Finished (UTC)">
              <span className="mono">{formatUtc(run.finished_at, true)}</span>
            </Detail>
            <Detail label="Trials per case">
              <span className="mono">{run.trials_per_case}</span>
            </Detail>
            <Detail label="Stored (UTC)">
              <span className="mono">{formatUtc(run.persisted_at, true)}</span>
            </Detail>
            <Detail label="Note">{run.notice}</Detail>
            <Detail label="Compare">
              <span className="flex flex-wrap gap-x-4">
                <Link to={routes.comparisons(run.run_id)} className="text-accent underline underline-offset-4">
                  as the baseline
                </Link>
                <Link to={routes.comparisons(undefined, run.run_id)} className="text-accent underline underline-offset-4">
                  as the candidate
                </Link>
              </span>
            </Detail>
          </dl>
        </Panel>
      </div>

      <AttentionPanel trials={run.trial_list} />

      <section aria-labelledby="cases-heading" className="space-y-3">
        <h2 id="cases-heading" className="text-lg font-semibold">
          Cases <span className="text-sm font-normal text-muted">in planned order; cases with something to look at are open</span>
        </h2>
        {cases.cases.map((item) => (
          <CaseSection key={item.case_id} item={item} />
        ))}
      </section>
    </div>
  );
}

function RunLoader({ runId }: { runId: string }) {
  const { state, retry } = useApi(`run:${runId}`, (signal) =>
    Promise.all([api.getRun(runId, { signal }), api.getRunCases(runId, { signal })]),
  );
  if (state.status === "loading") return <LoadingState label="Loading run" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={retry} />;
  const [run, cases] = state.data;
  return <RunBody run={run} cases={cases} />;
}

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
      {runId === null ? (
        <ErrorState error={new ApiError("http", "This is not a valid run id.", 404, "invalid run id")} />
      ) : (
        <RunLoader runId={runId} />
      )}
    </>
  );
}
