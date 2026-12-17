/** One place for every URL of the app, and the validation of ids that come from the address bar. */
const RUN_ID_PATTERN = /^run-\d{8}t\d{6}z-[0-9a-f]{8}$/;

export const routes = {
  overview: () => "/",
  runs: () => "/runs",
  run: (runId: string) => `/runs/${encodeURIComponent(runId)}`,
  trial: (trialId: number) => `/trials/${trialId}`,
  comparisons: (baseline?: string, candidate?: string) => {
    const search = new URLSearchParams();
    if (baseline) search.set("baseline", baseline);
    if (candidate) search.set("candidate", candidate);
    const text = search.toString();
    return `/comparisons${text ? `?${text}` : ""}`;
  },
};

export function parseRunId(raw: string | undefined): string | null {
  return raw !== undefined && RUN_ID_PATTERN.test(raw) ? raw : null;
}

/** A positive integer in the API's range, or null. Never a float, never trailing junk. */
export function parseTrialId(raw: string | undefined): number | null {
  if (raw === undefined || !/^[1-9][0-9]{0,15}$/.test(raw)) return null;
  const value = Number(raw);
  return Number.isSafeInteger(value) ? value : null;
}
