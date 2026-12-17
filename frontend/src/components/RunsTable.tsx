import { Link } from "react-router";
import type { RunSummary } from "../api/types";
import { describeCost, formatUtc } from "../format";
import { routes } from "../routes";
import { type RunSort, type SortColumn, ariaSort, nextSort } from "../runsQuery";
import { CostLines } from "./CostLines";
import { OutcomeCounts } from "./OutcomeCounts";
import { VerdictChip } from "./VerdictChip";

function SortHeader({
  column,
  label,
  sort,
  onSort,
}: {
  column: SortColumn;
  label: string;
  sort: RunSort;
  onSort: (sort: RunSort) => void;
}) {
  const state = ariaSort(sort, column);
  return (
    <th scope="col" aria-sort={state} className="whitespace-nowrap px-2.5 py-2 text-left">
      <button
        type="button"
        onClick={() => onSort(nextSort(sort, column))}
        className="label inline-flex items-center gap-1.5 transition-colors hover:text-accent"
      >
        {label}
        <span aria-hidden="true" className={`mono ${state === "none" ? "opacity-40" : "text-accent"}`}>
          {state === "ascending" ? "▲" : state === "descending" ? "▼" : "↕"}
        </span>
      </button>
    </th>
  );
}

const HEAD = "label px-2.5 py-2 text-left";

// The wrapper is `relative` so it is the containing block of the table's absolutely positioned sr-only text
// (OutcomeCounts); otherwise that text escapes the wrapper's clipping and the page itself scrolls sideways.
export function RunsTable({ runs, sort, onSort }: { runs: RunSummary[]; sort: RunSort; onSort: (sort: RunSort) => void }) {
  return (
    <div className="relative overflow-x-auto">
      <table className="w-full min-w-[60rem] border-collapse text-sm">
        <caption className="sr-only">Evaluation runs. Column headers sort the list.</caption>
        <thead className="border-b border-line bg-sunken">
          <tr>
            <SortHeader column="run" label="Verdict and run" sort={sort} onSort={onSort} />
            <SortHeader column="suite" label="Suite" sort={sort} onSort={onSort} />
            <SortHeader column="started" label="Started (UTC)" sort={sort} onSort={onSort} />
            <SortHeader column="finished" label="Finished (UTC)" sort={sort} onSort={onSort} />
            <th scope="col" className={HEAD}>
              Trials
            </th>
            <th scope="col" className={`${HEAD} max-w-24`}>
              Critical violations
            </th>
            <th scope="col" className={HEAD}>
              Cost
            </th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {runs.map((run) => (
            <tr
              key={run.run_id}
              data-verdict={run.verdict}
              className={`align-top transition-colors hover:bg-sunken ${run.verdict === "FAIL" ? "shadow-[inset_3px_0_0_var(--fail)]" : ""}`}
            >
              <td className="px-2.5 py-3">
                <div className="flex flex-wrap items-center gap-2">
                  <VerdictChip value={run.verdict} />
                  {run.status !== "completed" ? <span className="text-xs text-inconclusive">{run.status}</span> : null}
                </div>
                <Link to={routes.run(run.run_id)} className="mono mt-1.5 block whitespace-nowrap text-[13px] font-medium text-accent underline-offset-4 hover:underline">
                  {run.run_id}
                </Link>
              </td>
              <td className="px-2.5 py-3">
                <span className="mono whitespace-nowrap">{run.suite_id}</span>
                <p className="mt-1.5 whitespace-nowrap text-xs text-muted" title={run.version.config_sha256}>
                  <span className="font-medium text-ink">{run.version.version}</span> <span className="mono">{run.version.config_sha256.slice(0, 12)}</span>
                </p>
              </td>
              <td className="mono whitespace-nowrap px-2.5 py-3 text-xs">{formatUtc(run.started_at, false, false)}</td>
              <td className="mono whitespace-nowrap px-2.5 py-3 text-xs">{formatUtc(run.finished_at, false, false)}</td>
              <td className="px-2.5 py-3">
                <OutcomeCounts counts={run.trials} />
                <p className="mono mt-1.5 whitespace-nowrap text-xs text-muted">
                  {run.trials.recorded} of {run.trials.planned} recorded
                </p>
              </td>
              <td className="px-2.5 py-3">
                {run.critical_violations > 0 ? (
                  <span className="chip chip-fail" data-critical="true">
                    <span className="mono">{run.critical_violations}</span> critical
                  </span>
                ) : (
                  <span className="mono text-muted">0</span>
                )}
              </td>
              <td className="px-2.5 py-3">
                <CostLines parts={describeCost(run.cost)} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
