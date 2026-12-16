import { type ResultKind, StateChip } from "./VerdictChip";

/**
 * A span's or trace's execution status (the tracer's `ok`, `error`, `running`, `incomplete`). It is not a trial
 * verdict, so `ok` is shown quietly rather than as a PASS, and `error` uses the ERROR style (something broke while
 * executing), never FAIL. Unknown values are shown as recorded.
 */
const KIND: Record<string, ResultKind> = { ok: "neutral", error: "error", running: "inconclusive", incomplete: "inconclusive" };

export function SpanStatus({ status }: { status: string }) {
  return <StateChip kind={KIND[status] ?? "neutral"} label={status} />;
}
