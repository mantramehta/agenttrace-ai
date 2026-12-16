import { useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { api } from "../api/client";
import type { RunDetail } from "../api/types";
import { useApi } from "../api/useApi";
import { checkComparison, notComparableReason, parseSelection } from "../comparison";
import { ComparisonResult } from "../components/ComparisonResult";
import { PageHeader } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { type Role, RunPicker } from "../components/RunPicker";
import { ErrorState, LoadingState } from "../components/StateViews";
import { VerdictChip } from "../components/VerdictChip";
import { formatUtc } from "../format";
import { routes } from "../routes";

const button =
  "label border border-line-strong bg-surface px-3 py-1.5 text-ink transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-line-strong disabled:hover:text-ink";

/** The stored run behind one side, so the user sees what was chosen before anything is compared. */
function useRun(runId: string | null) {
  return useApi<RunDetail | null>(`run-slot:${runId ?? "-"}`, (signal) => (runId ? api.getRun(runId, { signal }) : Promise.resolve(null)));
}

function Slot({ role, runId, run, onClear }: { role: Role; runId: string | null; run: ReturnType<typeof useRun>; onClear: () => void }) {
  const title = role === "baseline" ? "Baseline" : "Candidate";
  return (
    <section aria-label={title} className="min-w-0 border border-line bg-sunken/40 p-3" data-slot={role}>
      <div className="flex items-center justify-between gap-2">
        <h3 className="label text-ink">
          {title} <span className="font-normal text-muted">{role === "baseline" ? "· the reference" : "· compared against it"}</span>
        </h3>
        {runId ? (
          <button type="button" className="text-xs text-accent underline underline-offset-4" onClick={onClear} aria-label={`Clear the ${role}`}>
            Clear
          </button>
        ) : null}
      </div>
      {runId === null ? (
        <p className="mt-2 text-sm text-muted">Not chosen yet. Choose a run from the list below.</p>
      ) : run.state.status === "loading" ? (
        <p className="mono mt-2 break-all text-sm">{runId} <span className="font-sans text-muted">· loading</span></p>
      ) : run.state.status === "error" ? (
        <div className="mt-2 space-y-1 text-sm">
          <p className="mono break-all">{runId}</p>
          <p className="text-fail">{run.state.error.notFound ? "No stored run has this id." : run.state.error.message}</p>
        </div>
      ) : run.state.data ? (
        <div className="mt-2 space-y-1.5 text-sm">
          <p className="flex flex-wrap items-center gap-2">
            <VerdictChip value={run.state.data.verdict} />
            <Link to={routes.run(runId)} className="mono break-all text-accent underline underline-offset-4">
              {runId}
            </Link>
          </p>
          <p>
            <span className="mono">{run.state.data.suite_id}</span>{" "}
            <span className="text-muted">
              · {run.state.data.version.version} · {run.state.data.version.model}
              {run.state.data.version.effort ? `, effort ${run.state.data.version.effort}` : ""}
            </span>
          </p>
          <p className="text-xs text-muted">
            <span className="mono">{formatUtc(run.state.data.started_at)}</span> · {run.state.data.trials.recorded} trials ·{" "}
            {run.state.data.trials_per_case} per case · {run.state.data.status}
          </p>
        </div>
      ) : null}
    </section>
  );
}

/** The comparison itself, plus each run's cases for trial links. The API alone decides whether the pair compares. */
function ComparisonLoader({ baseline, candidate }: { baseline: string; candidate: string }) {
  const key = `${baseline}|${candidate}`;
  const comparison = useApi(`comparison:${key}`, (signal) => api.compare(baseline, candidate, { signal }).then(checkComparison));
  const cases = useApi(`comparison-cases:${key}`, (signal) =>
    Promise.all([api.getRunCases(baseline, { signal }), api.getRunCases(candidate, { signal })]),
  );
  if (comparison.state.status === "loading") return <LoadingState label="Comparing runs" />;
  if (comparison.state.status === "error") {
    const reason = notComparableReason(comparison.state.error);
    if (reason !== null) {
      return (
        <div role="alert" data-state="not-comparable" className="border border-inconclusive border-l-4 bg-inconclusive-bg p-4">
          <p className="alert-code text-inconclusive">NOT COMPARABLE · HTTP 422</p>
          <p className="text-lg font-semibold">These runs cannot be compared</p>
          <p className="mt-1 text-sm">
            The comparison engine refused this pair: <span className="mono">{reason}</span>.
          </p>
          <p className="mt-2 text-sm text-muted">
            It compares only completed runs from the same source, suite and cases, with the same trials per case, judged by the same assertions. Nothing was
            compared, so no result is shown. Choose another pair.
          </p>
        </div>
      );
    }
    return <ErrorState error={comparison.state.error} onRetry={comparison.retry} />;
  }
  return <ComparisonResult view={comparison.state.data} cases={cases.state.status === "ready" ? cases.state.data : null} />;
}

export function ComparisonsPage() {
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const { baseline, candidate, ignored } = parseSelection(search);
  const baselineRun = useRun(baseline);
  const candidateRun = useRun(candidate);
  const [choosing, setChoosing] = useState(false);

  // Every selection change is a new history entry, so Back and Forward step through the pairs looked at.
  const go = (b: string | null, c: string | null) => navigate(routes.comparisons(b ?? undefined, c ?? undefined));
  const pick = (role: Role, runId: string) => (role === "baseline" ? go(runId, candidate) : go(baseline, runId));
  const both = baseline !== null && candidate !== null;
  const suiteOf = (r: ReturnType<typeof useRun>) => (r.state.status === "ready" ? (r.state.data?.suite_id ?? null) : null);
  const anchorSuite = suiteOf(baselineRun) ?? suiteOf(candidateRun);

  return (
    <>
      <PageHeader
        eyebrow="02 / Comparisons"
        title="Comparisons"
        description="Compare a candidate run against a baseline run of the same suite. The results are observed counts from the comparison engine, not statistics."
      />
      <div className="space-y-6">
        {ignored.length > 0 ? (
          <p role="status" className="border-l-2 border-inconclusive bg-inconclusive-bg px-3 py-2 text-sm">
            The {ignored.join(" and ")} in the address {ignored.length === 1 ? "was" : "were"} not a valid run id and {ignored.length === 1 ? "was" : "were"} ignored.
          </p>
        ) : null}

        <Panel index="A" title="Runs to compare" meta="baseline first; the API decides whether a pair can be compared">
          <div className="grid items-stretch gap-3 lg:grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)]">
            <Slot role="baseline" runId={baseline} run={baselineRun} onClear={() => go(null, candidate)} />
            <div className="flex items-center justify-center">
              <button
                type="button"
                className={button}
                disabled={baseline === null && candidate === null}
                onClick={() => go(candidate, baseline)}
                aria-label="Swap baseline and candidate"
              >
                ⇄ Swap
              </button>
            </div>
            <Slot role="candidate" runId={candidate} run={candidateRun} onClear={() => go(baseline, null)} />
          </div>
          {both ? (
            <button type="button" className="mt-3 text-sm text-accent underline underline-offset-4" aria-expanded={choosing} onClick={() => setChoosing((v) => !v)}>
              {choosing ? "Hide the run list" : "Choose different runs"}
            </button>
          ) : null}
          {!both || choosing ? (
            <div className="mt-4 border-t border-line pt-4">
              <RunPicker baseline={baseline} candidate={candidate} anchorSuite={anchorSuite} onPick={pick} />
            </div>
          ) : null}
        </Panel>

        {!both ? (
          <p className="border border-dashed border-line-strong px-4 py-6 text-center text-sm text-muted">
            Choose a baseline and a candidate to compare. Nothing is compared until both are chosen.
          </p>
        ) : baseline === candidate ? (
          <div role="alert" data-state="same-run" className="border border-inconclusive border-l-4 bg-inconclusive-bg p-4">
            <p className="text-lg font-semibold">A run cannot be compared with itself</p>
            <p className="mt-1 text-sm">The baseline and the candidate are the same run. Choose a different candidate.</p>
          </div>
        ) : (
          <ComparisonLoader key={`${baseline}|${candidate}`} baseline={baseline} candidate={candidate} />
        )}
      </div>
    </>
  );
}
