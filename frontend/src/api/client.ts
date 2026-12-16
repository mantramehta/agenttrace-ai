import { ApiError } from "./errors";
import { recordRequest } from "./telemetry";
import type {
  ComparisonView,
  Health,
  RunCases,
  RunDetail,
  RunPage,
  RunsQuery,
  TrialAssertions,
  TrialDetail,
  TrialJudge,
  TrialTraces,
  VersionPage,
  VersionsQuery,
} from "./types";

/**
 * Same-origin prefix. The Vite dev server forwards `/api/*` to the local API with the prefix
 * removed, so the browser never makes a cross-origin request and the API needs no CORS.
 */
const API_BASE = "/api";

type QueryValue = string | number | null | undefined;
type Query = Record<string, QueryValue>;
interface RequestOptions {
  signal?: AbortSignal;
}

export function buildUrl(path: string, query?: Query): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(query ?? {})) {
    if (value !== null && value !== undefined && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return `${API_BASE}${path}${text ? `?${text}` : ""}`;
}

function parseJson(text: string): { ok: true; value: unknown } | { ok: false } {
  try {
    return { ok: true, value: JSON.parse(text) };
  } catch {
    return { ok: false };
  }
}

/** The API's own `{"detail": "..."}`. Validation errors (a list) are summarized, never echoed. */
function detailOf(body: unknown): string | null {
  if (typeof body !== "object" || body === null || !("detail" in body)) return null;
  const detail = (body as { detail: unknown }).detail;
  if (typeof detail === "string") return detail;
  return Array.isArray(detail) ? "invalid request parameters" : null;
}

async function send(path: string, query: Query | undefined, options: RequestOptions, track = true) {
  let response: Response;
  const url = buildUrl(path, query);
  const started = performance.now();
  try {
    response = await fetch(url, {
      method: "GET",
      headers: { Accept: "application/json" },
      // Read-only, anonymous, uncached: no cookies or credentials are ever sent, and sensitive
      // trace evidence is not kept in the browser cache.
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
      ...(options.signal ? { signal: options.signal } : {}),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    if (track) recordRequest({ method: "GET", path: url, status: null, ms: Math.round(performance.now() - started) });
    throw new ApiError("network", "Could not reach the AgentTrace API.");
  }
  const parsed = parseJson(await response.text());
  // The health poll is not shown as "last request": it would overwrite the user's own requests every 30 s.
  if (track) recordRequest({ method: "GET", path: url, status: response.status, ms: Math.round(performance.now() - started) });
  return { response, parsed };
}

async function get<T>(path: string, query?: Query, options: RequestOptions = {}): Promise<T> {
  const { response, parsed } = await send(path, query, options);
  if (!response.ok) {
    const detail = parsed.ok ? detailOf(parsed.value) : null;
    throw new ApiError("http", detail ?? `The API answered with status ${response.status}.`, response.status, detail);
  }
  if (!parsed.ok) throw new ApiError("invalid_response", "The API sent a response that is not JSON.", response.status);
  return parsed.value as T;
}

function segment(value: string | number): string {
  return encodeURIComponent(String(value));
}

function isHealth(value: unknown): value is Health {
  return typeof value === "object" && value !== null && "status" in value && "database" in value;
}

export const api = {
  /**
   * `/health` answers 503 WITH a Health body when the database is down or the schema is wrong;
   * that body is a result, not a failure. Only a missing or foreign body is an error.
   */
  async health(options: RequestOptions = {}): Promise<Health> {
    const { response, parsed } = await send("/health", undefined, options, false);
    if (parsed.ok && isHealth(parsed.value)) return parsed.value;
    const detail = parsed.ok ? detailOf(parsed.value) : null;
    throw new ApiError("http", detail ?? `The API answered with status ${response.status}.`, response.status, detail);
  },
  listRuns: (query?: RunsQuery, options?: RequestOptions) => get<RunPage>("/runs", query, options),
  getRun: (runId: string, options?: RequestOptions) => get<RunDetail>(`/runs/${segment(runId)}`, undefined, options),
  getRunCases: (runId: string, options?: RequestOptions) =>
    get<RunCases>(`/runs/${segment(runId)}/cases`, undefined, options),
  getTrial: (trialId: number, options?: RequestOptions) =>
    get<TrialDetail>(`/trials/${segment(trialId)}`, undefined, options),
  getTrialTrace: (trialId: number, options?: RequestOptions) =>
    get<TrialTraces>(`/trials/${segment(trialId)}/trace`, undefined, options),
  getTrialAssertions: (trialId: number, options?: RequestOptions) =>
    get<TrialAssertions>(`/trials/${segment(trialId)}/assertions`, undefined, options),
  getTrialJudge: (trialId: number, options?: RequestOptions) =>
    get<TrialJudge>(`/trials/${segment(trialId)}/judge`, undefined, options),
  listVersions: (query?: VersionsQuery, options?: RequestOptions) => get<VersionPage>("/versions", query, options),
  compare: (baseline: string, candidate: string, options?: RequestOptions) =>
    get<ComparisonView>("/comparisons", { baseline, candidate }, options),
};
