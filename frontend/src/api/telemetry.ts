import { useSyncExternalStore } from "react";

/** What the console shows as "last request": real, measured by the client, never invented. */
export interface RequestRecord {
  method: "GET";
  /** Path and query as sent (`/api/runs?limit=1`); ids in it are not secrets. */
  path: string;
  /** HTTP status, or null when no response arrived. */
  status: number | null;
  /** Milliseconds from sending to the end of the response. */
  ms: number;
}

let last: RequestRecord | null = null;
const listeners = new Set<() => void>();

export function recordRequest(record: RequestRecord): void {
  last = record;
  for (const listener of listeners) listener();
}

export function lastRequest(): RequestRecord | null {
  return last;
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useLastRequest(): RequestRecord | null {
  return useSyncExternalStore(subscribe, lastRequest, () => null);
}

/** Test helper: forget the last request. */
export function resetTelemetry(): void {
  last = null;
  for (const listener of listeners) listener();
}
