import { useState } from "react";
import { api } from "../api/client";
import { useApi } from "../api/useApi";
import { formatUtc } from "../format";
import { parseRunId } from "../routes";
import { lastPage, type PageSize } from "../runsQuery";
import { Pagination } from "./Pagination";
import { ErrorState, LoadingState } from "./StateViews";
import { VerdictChip } from "./VerdictChip";

export type Role = "baseline" | "candidate";

const button =
  "label border border-line-strong bg-surface px-2.5 py-1 text-ink transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-line-strong disabled:hover:text-ink aria-pressed:border-accent aria-pressed:bg-accent-soft aria-pressed:text-accent";

/** Paste a run id: for a run that is many pages away. The API still checks that it exists. */
function ById({ onPick }: { onPick: (role: Role, runId: string) => void }) {
  const [text, setText] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const use = (role: Role) => {
    const id = parseRunId(text.trim());
    if (id === null) {
      setProblem("Not a run id. Run ids look like run-20261214t120914z-38028e82.");
      return;
    }
    setProblem(null);
    setText("");
    onPick(role, id);
  };
  return (
    <div role="group" aria-label="Choose a run by id" className="flex flex-wrap items-end gap-2">
      <label className="flex min-w-[18rem] flex-1 flex-col gap-1 text-sm">
        <span className="label">Or enter a run id</span>
        <input
          value={text}
          onChange={(event) => setText(event.target.value)}
          aria-invalid={problem !== null}
          aria-describedby={problem ? "run-id-problem" : undefined}
          placeholder="run-YYYYMMDDtHHMMSSz-xxxxxxxx"
          spellCheck={false}
          className="mono border border-line-strong bg-surface px-2 py-1 text-sm"
        />
      </label>
      <button type="button" className={button} onClick={() => use("baseline")}>
        Use as baseline
      </button>
      <button type="button" className={button} onClick={() => use("candidate")}>
        Use as candidate
      </button>
      {problem ? (
        <p id="run-id-problem" role="alert" className="w-full text-sm text-fail">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

/**
 * Choose runs from the stored list, one page at a time (the API's own pagination). When a run is already chosen,
 * the list starts filtered to that run's suite as a convenience; the filter can be removed, and the API, not this
 * list, decides whether a pair can be compared.
 */
export function RunPicker({
  baseline,
  candidate,
  anchorSuite,
  onPick,
}: {
  baseline: string | null;
  candidate: string | null;
  anchorSuite: string | null;
  onPick: (role: Role, runId: string) => void;
}) {
  const [allSuites, setAllSuites] = useState(false);
  const [page, setPage] = useState(1);
  const [size, setSize] = useState<PageSize>(20);
  const suite = allSuites ? null : anchorSuite;
  const offset = (page - 1) * size;
  const { state, retry } = useApi(`picker:${suite ?? "*"}:${size}:${page}`, (signal) =>
    api.listRuns({ ...(suite ? { suite_id: suite } : {}), sort: "-started_at", limit: size, offset }, { signal }),
  );

  return (
    <div className="space-y-4">
      {anchorSuite ? (
        <p className="flex flex-wrap items-center gap-2 text-sm">
          {allSuites ? (
            <span>Showing runs of every suite.</span>
          ) : (
            <span>
              Showing runs of suite <span className="mono">{anchorSuite}</span>, the suite of the run already chosen.
            </span>
          )}
          <button
            type="button"
            className="text-accent underline underline-offset-4"
            onClick={() => {
              setAllSuites((v) => !v);
              setPage(1);
            }}
          >
            {allSuites ? `Only suite ${anchorSuite}` : "Show every suite"}
          </button>
        </p>
      ) : null}

      {state.status === "loading" ? (
        <LoadingState label="Loading runs" />
      ) : state.status === "error" ? (
        <ErrorState error={state.error} onRetry={retry} />
      ) : state.data.items.length === 0 ? (
        <p className="border border-dashed border-line-strong px-4 py-5 text-sm text-muted">
          {state.data.total === 0 ? "No stored runs match." : `Page ${page} is past the end.`}{" "}
          {page > 1 ? (
            <button type="button" className="text-accent underline underline-offset-4" onClick={() => setPage(1)}>
              Go to the first page
            </button>
          ) : null}
        </p>
      ) : (
        <>
          {/* A list rather than a wide table, so the choose buttons stay on screen at every width. */}
          <ul aria-label="Stored runs, newest first. Choose a baseline and a candidate." className="-mx-[0.9rem] divide-y divide-line border-y border-line">
            {state.data.items.map((run) => {
              const isBaseline = run.run_id === baseline;
              const isCandidate = run.run_id === candidate;
              return (
                <li
                  key={run.run_id}
                  data-run={run.run_id}
                  className={`grid gap-x-4 gap-y-1.5 px-3 py-2 md:grid-cols-[minmax(0,2.2fr)_minmax(0,1.4fr)_9rem_auto] md:items-center ${
                    isBaseline || isCandidate ? "bg-accent-soft" : "hover:bg-sunken"
                  }`}
                >
                  <span className="flex min-w-0 flex-wrap items-center gap-2">
                    <VerdictChip value={run.verdict} />
                    <span className="mono break-all text-xs">{run.run_id}</span>
                  </span>
                  <span className="min-w-0 text-xs">
                    <span className="mono">{run.suite_id}</span>{" "}
                    <span className="text-muted">
                      · {run.version.version} · {run.version.model}
                      {run.status !== "completed" ? <span className="text-inconclusive"> · {run.status}</span> : null}
                    </span>
                  </span>
                  <span className="mono text-xs text-muted">
                    {formatUtc(run.started_at)} · {run.trials.recorded} trials
                  </span>
                  <span className="flex flex-wrap gap-1.5">
                    <button
                      type="button"
                      className={button}
                      aria-pressed={isBaseline}
                      disabled={isCandidate}
                      title={isCandidate ? "Already the candidate: a run is not compared with itself" : undefined}
                      aria-label={`Use ${run.run_id} as baseline`}
                      onClick={() => onPick("baseline", run.run_id)}
                    >
                      Baseline
                    </button>
                    <button
                      type="button"
                      className={button}
                      aria-pressed={isCandidate}
                      disabled={isBaseline}
                      title={isBaseline ? "Already the baseline: a run is not compared with itself" : undefined}
                      aria-label={`Use ${run.run_id} as candidate`}
                      onClick={() => onPick("candidate", run.run_id)}
                    >
                      Candidate
                    </button>
                  </span>
                </li>
              );
            })}
          </ul>
          <Pagination
            page={page}
            last={lastPage(state.data.total, size)}
            size={size}
            total={state.data.total}
            onPage={setPage}
            onSize={(next) => {
              setSize(next);
              setPage(1);
            }}
          />
        </>
      )}
      <ById onPick={onPick} />
    </div>
  );
}
