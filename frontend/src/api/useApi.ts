import { useCallback, useEffect, useRef, useState } from "react";
import { type ApiError, isAbort, toApiError } from "./errors";

type ApiState<T> =
  | { status: "loading" }
  | { status: "ready"; data: T }
  | { status: "error"; error: ApiError };

/**
 * Load one resource. `key` identifies the request (change it to load something else); `retry`
 * loads it again. Loading is DERIVED (the stored result belongs to another request), so the hook
 * never sets state synchronously inside an effect. A request that is superseded or unmounted is
 * aborted and its late answer ignored.
 */
export function useApi<T>(key: string, load: (signal: AbortSignal) => Promise<T>) {
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<{ id: string; state: ApiState<T> } | null>(null);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });

  const id = `${key}#${attempt}`;
  useEffect(() => {
    const controller = new AbortController();
    loadRef
      .current(controller.signal)
      .then(
        (data) => setResult({ id, state: { status: "ready", data } }),
        (error: unknown) => {
          if (!isAbort(error)) setResult({ id, state: { status: "error", error: toApiError(error) } });
        },
      );
    return () => controller.abort();
  }, [id]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const state: ApiState<T> = result?.id === id ? result.state : { status: "loading" };
  return { state, retry };
}
