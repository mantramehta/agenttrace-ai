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
 * aborted AND marked superseded, so even an answer that arrives late cannot write.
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
    // `superseded` is set by the cleanup, which runs as soon as a newer request (or an unmount) replaces
    // this one. Aborting alone is not enough: an answer that has already arrived would still be written,
    // and it would overwrite the newer request's result.
    let superseded = false;
    loadRef
      .current(controller.signal)
      .then(
        (data) => {
          if (!superseded) setResult({ id, state: { status: "ready", data } });
        },
        (error: unknown) => {
          if (!superseded && !isAbort(error)) setResult({ id, state: { status: "error", error: toApiError(error) } });
        },
      );
    return () => {
      superseded = true;
      controller.abort();
    };
  }, [id]);

  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const state: ApiState<T> = result?.id === id ? result.state : { status: "loading" };
  return { state, retry };
}
