import { createContext, type ReactNode, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api } from "./client";
import { isAbort, toApiError } from "./errors";
import type { Health } from "./types";

/** What the app knows about the backend right now. */
export type HealthState =
  | { kind: "checking" }
  | { kind: "connected"; health: Health }
  | { kind: "schema_mismatch"; health: Health }
  | { kind: "database_unavailable"; health: Health | null }
  | { kind: "unreachable" };

const HEALTH_POLL_MS = 30_000;

function classify(health: Health): HealthState {
  if (health.status === "ok") return { kind: "connected", health };
  if (health.status === "schema_mismatch") return { kind: "schema_mismatch", health };
  return { kind: "database_unavailable", health };
}

interface HealthContextValue {
  state: HealthState;
  recheck: () => void;
}

const HealthContext = createContext<HealthContextValue | null>(null);

export function HealthProvider({
  children,
  intervalMs = HEALTH_POLL_MS,
}: {
  children: ReactNode;
  intervalMs?: number;
}) {
  const [state, setState] = useState<HealthState>({ kind: "checking" });
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    api.health({ signal: controller.signal }).then(
      (health) => setState(classify(health)),
      (error: unknown) => {
        if (isAbort(error)) return;
        const failure = toApiError(error);
        setState(failure.databaseUnavailable ? { kind: "database_unavailable", health: null } : { kind: "unreachable" });
      },
    );
    return () => controller.abort();
  }, [tick]);

  useEffect(() => {
    // Quiet background refresh: the last known state stays on screen until the answer arrives,
    // and nothing is requested while the tab is hidden.
    const timer = setInterval(() => {
      if (!document.hidden) setTick((n) => n + 1);
    }, intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);

  const recheck = useCallback(() => setTick((n) => n + 1), []);
  const value = useMemo(() => ({ state, recheck }), [state, recheck]);
  return <HealthContext.Provider value={value}>{children}</HealthContext.Provider>;
}

export function useHealth(): HealthContextValue {
  const value = useContext(HealthContext);
  if (value === null) throw new Error("useHealth must be used inside <HealthProvider>");
  return value;
}
