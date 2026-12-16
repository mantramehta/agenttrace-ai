import type { RunsQuery } from "./api/types";

/**
 * The Runs screen's state lives in the URL, so a view can be shared, reloaded, and walked through
 * with the browser's back and forward buttons. This module is the only place that turns URL text
 * into a validated view (anything invalid is ignored, never sent to the API) and a view into the
 * API's query. It is pure: no React, no network.
 */
export type Verdict = NonNullable<RunsQuery["verdict"]>;
export type RunStatus = NonNullable<RunsQuery["status"]>;
export type RunSort = NonNullable<RunsQuery["sort"]>;

export const VERDICTS: readonly Verdict[] = ["PASS", "FAIL", "INCONCLUSIVE"];
export const STATUSES: readonly RunStatus[] = ["completed", "incomplete"];
export const SORTS: readonly RunSort[] = [
  "-started_at",
  "started_at",
  "-finished_at",
  "finished_at",
  "run_id",
  "-run_id",
  "suite_id",
];
export const PAGE_SIZES = [20, 50, 100] as const;
export type PageSize = (typeof PAGE_SIZES)[number];

export const DEFAULT_SORT: RunSort = "-started_at";
export const DEFAULT_SIZE: PageSize = 20;
/** The API refuses an offset above this (agenttrace.api.repository.MAX_OFFSET). */
export const MAX_OFFSET = 10_000;

const SLUG = /^[a-z0-9][a-z0-9_.-]{0,63}$/; // the API's suite id pattern
const SHA256 = /^[0-9a-f]{64}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;

export interface RunsFilters {
  verdict: Verdict | null;
  status: RunStatus | null;
  suite: string | null;
  /** Exact configuration identity (a version row), chosen from the version list. */
  config: string | null;
  /** Version name, used when the version list cannot be shown in full. */
  version: string | null;
  /** UTC calendar days, `YYYY-MM-DD`; `to` is inclusive. */
  from: string | null;
  to: string | null;
}

export interface RunsView {
  filters: RunsFilters;
  sort: RunSort;
  size: PageSize;
  /** 1-based. */
  page: number;
}

export const NO_FILTERS: RunsFilters = {
  verdict: null,
  status: null,
  suite: null,
  config: null,
  version: null,
  from: null,
  to: null,
};

export const DEFAULT_VIEW: RunsView = { filters: NO_FILTERS, sort: DEFAULT_SORT, size: DEFAULT_SIZE, page: 1 };

export function isSlug(value: string): boolean {
  return SLUG.test(value);
}

export function isValidVersionName(value: string): boolean {
  return value.length >= 1 && value.length <= 128;
}

/** A real calendar day (rejects 2026-02-31, which `Date` would silently roll over). */
export function isDay(value: string): boolean {
  if (!DATE.test(value)) return false;
  const [y, m, d] = value.split("-").map(Number) as [number, number, number];
  const date = new Date(Date.UTC(y, m - 1, d));
  return date.getUTCFullYear() === y && date.getUTCMonth() === m - 1 && date.getUTCDate() === d;
}

function oneOf<T extends string>(allowed: readonly T[], value: string | null): T | null {
  return value !== null && (allowed as readonly string[]).includes(value) ? (value as T) : null;
}

export interface ParsedRunsView {
  view: RunsView;
  /** URL parameters that were present but not valid, so were ignored (named, never echoed). */
  ignored: string[];
}

export function parseRunsView(params: URLSearchParams): ParsedRunsView {
  const ignored: string[] = [];
  const text = (name: string, valid: (value: string) => boolean): string | null => {
    const raw = params.get(name);
    if (raw === null) return null;
    if (valid(raw)) return raw;
    ignored.push(name);
    return null;
  };
  const choice = <T extends string>(name: string, allowed: readonly T[]): T | null => {
    const raw = params.get(name);
    if (raw === null) return null;
    const value = oneOf(allowed, raw);
    if (value === null) ignored.push(name);
    return value;
  };

  const from = text("from", isDay);
  let to = text("to", isDay);
  if (from !== null && to !== null && from > to) {
    ignored.push("to"); // an inverted range would be refused by the API
    to = null;
  }
  const filters: RunsFilters = {
    verdict: choice("verdict", VERDICTS),
    status: choice("status", STATUSES),
    suite: text("suite", isSlug),
    config: text("config", (v) => SHA256.test(v)),
    version: text("version", isValidVersionName),
    from,
    to,
  };
  const sort = choice("sort", SORTS) ?? DEFAULT_SORT;

  let size: PageSize = DEFAULT_SIZE;
  const rawSize = params.get("size");
  if (rawSize !== null) {
    const parsed = (PAGE_SIZES as readonly number[]).includes(Number(rawSize)) ? (Number(rawSize) as PageSize) : null;
    if (parsed === null) ignored.push("size");
    else size = parsed;
  }

  let page = 1;
  const rawPage = params.get("page");
  if (rawPage !== null) {
    const parsed = /^[1-9][0-9]{0,5}$/.test(rawPage) ? Number(rawPage) : null;
    if (parsed === null || (parsed - 1) * size > MAX_OFFSET) ignored.push("page");
    else page = parsed;
  }
  return { view: { filters, sort, size, page }, ignored };
}

/** The shortest URL for a view: defaults are omitted. */
export function toSearchParams(view: RunsView): URLSearchParams {
  const params = new URLSearchParams();
  const { filters } = view;
  const set = (name: string, value: string | null) => {
    if (value !== null) params.set(name, value);
  };
  set("verdict", filters.verdict);
  set("status", filters.status);
  set("suite", filters.suite);
  set("config", filters.config);
  set("version", filters.version);
  set("from", filters.from);
  set("to", filters.to);
  if (view.sort !== DEFAULT_SORT) params.set("sort", view.sort);
  if (view.size !== DEFAULT_SIZE) params.set("size", String(view.size));
  if (view.page > 1) params.set("page", String(view.page));
  return params;
}

/** Changing a filter, the sort or the page size starts again at page 1; only `page` itself keeps it. */
export function withChange(view: RunsView, change: Partial<Omit<RunsView, "filters">> & { filters?: Partial<RunsFilters> }): RunsView {
  const page = change.page ?? 1;
  return {
    filters: { ...view.filters, ...change.filters },
    sort: change.sort ?? view.sort,
    size: change.size ?? view.size,
    page,
  };
}

export function hasFilters(filters: RunsFilters): boolean {
  return Object.values(filters).some((value) => value !== null);
}

function nextDayStart(day: string): string {
  const [y, m, d] = day.split("-").map(Number) as [number, number, number];
  return new Date(Date.UTC(y, m - 1, d + 1)).toISOString().replace(".000Z", "Z");
}

/** The API query for a view. `to` is inclusive in the UI and exclusive in the API, so it becomes the next day. */
export function toApiQuery(view: RunsView): RunsQuery {
  const { filters } = view;
  return {
    verdict: filters.verdict,
    status: filters.status,
    suite_id: filters.suite,
    config_sha256: filters.config,
    version: filters.version,
    started_from: filters.from === null ? null : `${filters.from}T00:00:00Z`,
    started_to: filters.to === null ? null : nextDayStart(filters.to),
    sort: view.sort,
    limit: view.size,
    offset: (view.page - 1) * view.size,
  };
}

export function lastPage(total: number, size: number): number {
  return Math.max(1, Math.ceil(total / size));
}

export type SortColumn = "started" | "finished" | "run" | "suite";

const ASCENDING: Record<SortColumn, RunSort> = {
  started: "started_at",
  finished: "finished_at",
  run: "run_id",
  suite: "suite_id",
};
const DESCENDING: Partial<Record<SortColumn, RunSort>> = {
  started: "-started_at",
  finished: "-finished_at",
  run: "-run_id",
};

/** What a click on a column header sorts by next (the API has no descending suite sort). */
export function nextSort(current: RunSort, column: SortColumn): RunSort {
  const asc = ASCENDING[column];
  const desc = DESCENDING[column];
  if (current === asc) return desc ?? DEFAULT_SORT;
  if (current === desc) return asc;
  return column === "started" || column === "finished" ? (desc as RunSort) : asc;
}

export function ariaSort(current: RunSort, column: SortColumn): "ascending" | "descending" | "none" {
  if (current === ASCENDING[column]) return "ascending";
  if (current === DESCENDING[column]) return "descending";
  return "none";
}
