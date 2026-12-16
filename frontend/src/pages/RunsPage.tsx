import { useMemo } from "react";
import { useSearchParams } from "react-router";
import { api } from "../api/client";
import { useApi } from "../api/useApi";
import { PageHeader } from "../components/PageHeader";
import { Pagination } from "../components/Pagination";
import { RunFilters } from "../components/RunFilters";
import { RunsTable } from "../components/RunsTable";
import { StatusKey } from "../components/StatusKey";
import { EmptyState, ErrorState, LoadingState } from "../components/StateViews";
import {
  type RunsView,
  NO_FILTERS,
  hasFilters,
  lastPage,
  parseRunsView,
  toApiQuery,
  toSearchParams,
  withChange,
} from "../runsQuery";

export function RunsPage() {
  const [params, setParams] = useSearchParams();
  const urlText = params.toString();
  const { view, ignored } = useMemo(() => parseRunsView(new URLSearchParams(urlText)), [urlText]);

  // Each change adds a history entry, so back and forward walk through the views you have been in.
  const go = (next: RunsView) => setParams(toSearchParams(next));

  // The request is keyed by the validated view: a newer view aborts the older request, and a late answer
  // for an older view is ignored (see useApi), so results can never come from a stale filter.
  const key = `runs:${toSearchParams(view).toString()}`;
  const runs = useApi(key, (signal) => api.listRuns(toApiQuery(view), { signal }));
  const versions = useApi("versions", (signal) => api.listVersions({ limit: 100 }, { signal }));

  const filtered = hasFilters(view.filters);
  const last = runs.state.status === "ready" ? lastPage(runs.state.data.total, view.size) : 1;

  return (
    <>
      <PageHeader eyebrow="01 / Runs" title="Runs" description="Every persisted evaluation run. Open one to see its trials and the evidence behind its verdict." />
      <div className="space-y-4">
        {ignored.length > 0 ? (
          <p role="status" className="border border-line-strong bg-sunken px-4 py-2 text-sm">
            Some options in the address were not valid and were ignored: <span className="mono">{ignored.join(", ")}</span>.
          </p>
        ) : null}

        <RunFilters
          filters={view.filters}
          versions={versions.state.status === "ready" ? versions.state.data : null}
          onChange={(patch) => go(withChange(view, { filters: patch }))}
        />

        {runs.state.status === "loading" ? <LoadingState label="Loading runs" /> : null}
        {runs.state.status === "error" ? <ErrorState error={runs.state.error} onRetry={runs.retry} /> : null}

        {runs.state.status === "ready" ? (
          <section aria-label="Results" className="panel">
            {runs.state.data.total === 0 ? (
              <div className="p-6">
                {filtered ? (
                  <EmptyState title="No runs match these filters">
                    <button
                      type="button"
                      onClick={() => go(withChange(view, { filters: NO_FILTERS }))}
                      className="mt-2 text-accent underline underline-offset-4"
                    >
                      Clear filters
                    </button>
                  </EmptyState>
                ) : (
                  <EmptyState title="No runs stored yet">
                    Import a saved run with <code className="mono">python -m agenttrace.persistence.cli runs/live/&lt;run_id&gt;</code>.
                  </EmptyState>
                )}
              </div>
            ) : runs.state.data.items.length === 0 ? (
              <div className="p-6">
                <EmptyState title={`Page ${view.page} is past the end`}>
                  These filters match {runs.state.data.total} {runs.state.data.total === 1 ? "run" : "runs"}.
                  <button
                    type="button"
                    onClick={() => go(withChange(view, { page: last }))}
                    className="ml-2 text-accent underline underline-offset-4"
                  >
                    Go to the last page
                  </button>
                </EmptyState>
              </div>
            ) : (
              <RunsTable runs={runs.state.data.items} sort={view.sort} onSort={(sort) => go(withChange(view, { sort }))} />
            )}
            <div className="border-t border-line px-4 pb-4">
              <Pagination
                page={view.page}
                last={last}
                size={view.size}
                total={runs.state.data.total}
                onPage={(page) => go(withChange(view, { page }))}
                onSize={(size) => go(withChange(view, { size }))}
              />
            </div>
          </section>
        ) : null}
        <StatusKey />
      </div>
    </>
  );
}
