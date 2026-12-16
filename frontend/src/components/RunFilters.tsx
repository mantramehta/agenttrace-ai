import { type FormEvent, useState } from "react";
import type { VersionPage } from "../api/types";
import {
  NO_FILTERS,
  STATUSES,
  VERDICTS,
  type RunsFilters,
  hasFilters,
  isDay,
  isSlug,
  isValidVersionName,
} from "../runsQuery";

type Patch = Partial<RunsFilters>;

const FIELD = "border border-line-strong bg-surface px-2.5 py-1.5 text-sm text-ink";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="flex flex-col gap-1">
      <span className="label">{label}</span>
      {children}
    </label>
  );
}

/**
 * A text filter (suite id, version name). It applies on Enter or when you leave the field, and a value
 * the API would refuse is explained instead of being sent. The input is keyed by the URL's value, so it
 * follows the browser's back and forward buttons.
 */
function TextFilter({
  label,
  value,
  placeholder,
  valid,
  hint,
  onApply,
}: {
  label: string;
  value: string | null;
  placeholder: string;
  valid: (text: string) => boolean;
  hint: string;
  onApply: (value: string | null) => void;
}) {
  const [problem, setProblem] = useState(false);
  const commit = (text: string) => {
    const trimmed = text.trim();
    if (trimmed === (value ?? "")) return setProblem(false);
    if (trimmed === "") {
      setProblem(false);
      return onApply(null);
    }
    if (!valid(trimmed)) return setProblem(true);
    setProblem(false);
    onApply(trimmed);
  };
  return (
    <form
      onSubmit={(event: FormEvent<HTMLFormElement>) => {
        event.preventDefault();
        commit(String(new FormData(event.currentTarget).get("value") ?? ""));
      }}
      className="flex flex-col gap-1"
    >
      <label className="flex flex-col gap-1">
        <span className="label">{label}</span>
        <input
          key={value ?? ""}
          name="value"
          type="text"
          defaultValue={value ?? ""}
          placeholder={placeholder}
          autoComplete="off"
          spellCheck={false}
          aria-invalid={problem}
          onChange={() => setProblem(false)}
          onBlur={(event) => commit(event.target.value)}
          className={`${FIELD} mono w-44 ${problem ? "border-fail" : ""}`}
        />
      </label>
      {problem ? (
        <p role="alert" className="max-w-44 text-xs text-fail">
          {hint}
        </p>
      ) : null}
    </form>
  );
}

export function RunFilters({
  filters,
  versions,
  onChange,
}: {
  filters: RunsFilters;
  /** The version list, or null while it loads or if it failed. */
  versions: VersionPage | null;
  onChange: (patch: Patch) => void;
}) {
  // A dropdown is offered only when it lists EVERY version; otherwise the version name is typed.
  const completeList = versions !== null && versions.total <= versions.items.length ? versions.items : null;
  const showFrom = (day: string) => onChange({ from: day, to: filters.to !== null && day > filters.to ? null : filters.to });
  const showTo = (day: string) => onChange({ to: day, from: filters.from !== null && day < filters.from ? null : filters.from });

  return (
    <section aria-label="Filters" className="panel">
      <div className="flex flex-wrap items-end gap-x-6 gap-y-4 p-4">
        <fieldset className="flex flex-col gap-1">
          <legend className="label mb-1">Verdict</legend>
          <div className="inline-flex border border-line-strong" role="group" aria-label="Verdict">
            {[null, ...VERDICTS].map((verdict) => {
              const active = filters.verdict === verdict;
              return (
                <button
                  key={verdict ?? "all"}
                  type="button"
                  aria-pressed={active}
                  onClick={() => onChange({ verdict })}
                  className={`px-3 py-1.5 text-sm font-medium transition-colors ${
                    active ? "bg-accent text-accent-ink" : "bg-surface text-ink hover:bg-sunken"
                  } ${verdict !== null ? "border-l border-line-strong" : ""}`}
                >
                  {verdict ?? "All"}
                </button>
              );
            })}
          </div>
        </fieldset>

        <Field label="Status">
          <select
            value={filters.status ?? ""}
            onChange={(event) => onChange({ status: STATUSES.find((s) => s === event.target.value) ?? null })}
            className={FIELD}
          >
            <option value="">All</option>
            {STATUSES.map((status) => (
              <option key={status} value={status}>
                {status}
              </option>
            ))}
          </select>
        </Field>

        <TextFilter
          label="Suite id"
          value={filters.suite}
          placeholder="e.g. shopdesk-rag"
          valid={isSlug}
          hint="Lowercase letters, digits, dot, underscore and dash, starting with a letter or digit."
          onApply={(suite) => onChange({ suite })}
        />

        {completeList !== null ? (
          <Field label="Version">
            <select
              value={filters.config ?? ""}
              onChange={(event) => onChange({ config: event.target.value || null })}
              className={`${FIELD} max-w-60`}
            >
              <option value="">All versions</option>
              {filters.config !== null && !completeList.some((v) => v.config_sha256 === filters.config) ? (
                <option value={filters.config}>Not in the version list · {filters.config.slice(0, 12)}</option>
              ) : null}
              {completeList.map((v) => (
                <option key={v.config_sha256} value={v.config_sha256}>
                  {v.version} · {v.config_sha256.slice(0, 12)} ({v.runs} {v.runs === 1 ? "run" : "runs"})
                </option>
              ))}
            </select>
          </Field>
        ) : (
          <TextFilter
            label="Version name"
            value={filters.version}
            placeholder="e.g. v3"
            valid={isValidVersionName}
            hint="1 to 128 characters."
            onApply={(version) => onChange({ version })}
          />
        )}

        <fieldset className="flex flex-col gap-1">
          <legend className="label mb-1">Started (UTC, both days inclusive)</legend>
          <div className="flex items-center gap-2">
            <input
              type="date"
              aria-label="Started from (UTC)"
              value={filters.from ?? ""}
              max={filters.to ?? undefined}
              onChange={(event) => (event.target.value === "" ? onChange({ from: null }) : isDay(event.target.value) && showFrom(event.target.value))}
              className={`${FIELD} mono`}
            />
            <span aria-hidden="true" className="text-muted">
              to
            </span>
            <input
              type="date"
              aria-label="Started to (UTC)"
              value={filters.to ?? ""}
              min={filters.from ?? undefined}
              onChange={(event) => (event.target.value === "" ? onChange({ to: null }) : isDay(event.target.value) && showTo(event.target.value))}
              className={`${FIELD} mono`}
            />
          </div>
        </fieldset>

        {hasFilters(filters) ? (
          <button
            type="button"
            onClick={() => onChange(NO_FILTERS)}
            className="label ml-auto border border-line-strong bg-surface px-3 py-1.5 text-ink transition-colors hover:border-accent hover:text-accent"
          >
            Clear filters
          </button>
        ) : null}
      </div>
      {completeList !== null && filters.version !== null ? (
        <p className="border-t border-line px-4 py-2 text-sm">
          Version name filter: <span className="mono">{filters.version}</span>{" "}
          <button type="button" onClick={() => onChange({ version: null })} className="ml-2 text-accent underline underline-offset-4">
            remove
          </button>
        </p>
      ) : null}
    </section>
  );
}
