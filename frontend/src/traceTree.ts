import type { TrialTraces } from "./api/types";

export type Trace = NonNullable<TrialTraces["agent"]>;
export type Span = Trace["spans"][number];

/** One row of the span tree, in display order. */
export interface SpanRow {
  span: Span;
  /** 0 for a root. */
  depth: number;
  /** The parent's id when the parent is in this trace. */
  parentId: string | null;
  /** The span names a parent that is not in this trace. It is shown as a root and flagged, never re-parented. */
  orphan: boolean;
  childIds: string[];
  /** Milliseconds from the trace's start to the span's start (wall clock), or null when either is unreadable. */
  offsetMs: number | null;
  /**
   * The span's place on the trace's timeline, as fractions of the trace window. `open` marks a span with no
   * recorded end: its bar runs to the end of the window and is drawn differently, because its real length is
   * unknown. Null when the trace has no usable window.
   */
  bar: { start: number; width: number; open: boolean } | null;
}

const NOT_FINISHED = new Set(["running", "incomplete"]);

/** A span that never finished: the API stores no end and no duration for it (none is invented). */
export function isUnfinished(span: Pick<Span, "status" | "end_time">): boolean {
  return span.end_time === null || NOT_FINISHED.has(span.status);
}

const ISO = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$/;

/**
 * A timestamp in milliseconds, keeping the recorded microseconds (`Date.parse` drops them, and spans in one
 * trace are often well under a millisecond apart). Null when unreadable.
 */
export function time(iso: string | null): number | null {
  if (iso === null) return null;
  const match = ISO.exec(iso);
  if (!match) {
    const value = Date.parse(iso);
    return Number.isNaN(value) ? null : value;
  }
  const whole = Date.parse(`${match[1]}${match[3]}`);
  if (Number.isNaN(whole)) return null;
  const fraction = match[2] ? Number(`0.${match[2]}`) * 1000 : 0;
  return whole + fraction;
}

function timelineWindow(trace: Trace): { start: number; length: number } | null {
  const start = time(trace.start_time);
  if (start === null) return null;
  let end = time(trace.end_time);
  if (end === null) {
    // An unfinished trace: the window ends at the last moment anything in it was recorded.
    for (const span of trace.spans) {
      for (const t of [time(span.start_time), time(span.end_time)]) if (t !== null && (end === null || t > end)) end = t;
    }
  }
  if (end === null || end <= start) return null;
  return { start, length: end - start };
}

const clamp = (n: number) => Math.min(1, Math.max(0, n));

/**
 * The spans as a tree, in the order they were recorded. Children keep their recorded order under their parent,
 * and the rows are a depth-first walk, so a parent is always directly above its subtree. Spans are not re-sorted
 * by time or name. A span whose parent is missing from the trace is shown as a root and marked `orphan`; a parent
 * loop (which the database prevents) cannot hang the page: every span appears exactly once.
 */
export function buildRows(trace: Trace): SpanRow[] {
  const byId = new Map(trace.spans.map((span) => [span.span_id, span]));
  const children = new Map<string, Span[]>();
  const roots: Span[] = [];
  for (const span of trace.spans) {
    const parent = span.parent_span_id;
    if (parent !== null && parent !== span.span_id && byId.has(parent)) {
      const list = children.get(parent) ?? [];
      list.push(span);
      children.set(parent, list);
    } else {
      roots.push(span);
    }
  }

  const frame = timelineWindow(trace);
  const traceStart = time(trace.start_time);
  const rows: SpanRow[] = [];
  const seen = new Set<string>();

  const place = (span: Span, depth: number, parentId: string | null) => {
    const start = time(span.start_time);
    const end = time(span.end_time);
    let bar: SpanRow["bar"] = null;
    if (frame && start !== null) {
      const from = clamp((start - frame.start) / frame.length);
      const open = isUnfinished(span);
      // The duration is measured with a monotonic clock, so it is preferred to end minus start.
      const length = open ? frame.start + frame.length - start : (span.duration_ms ?? (end !== null ? end - start : 0));
      bar = { start: from, width: clamp(length / frame.length), open };
    }
    rows.push({
      span,
      depth,
      parentId,
      orphan: parentId === null && span.parent_span_id !== null,
      childIds: (children.get(span.span_id) ?? []).map((child) => child.span_id),
      offsetMs: start !== null && traceStart !== null ? start - traceStart : null,
      bar,
    });
  };

  const walk = (span: Span, depth: number, parentId: string | null) => {
    if (seen.has(span.span_id)) return;
    seen.add(span.span_id);
    place(span, depth, parentId);
    for (const child of children.get(span.span_id) ?? []) walk(child, depth + 1, span.span_id);
  };
  for (const root of roots) walk(root, 0, null);
  // Only a parent loop can leave spans unvisited. Show them rather than drop them.
  for (const span of trace.spans) if (!seen.has(span.span_id)) walk(span, 0, null);
  return rows;
}

/** The rows that are visible when the given spans are collapsed (their descendants are hidden). */
export function visibleRows(rows: SpanRow[], collapsed: ReadonlySet<string>): SpanRow[] {
  const visible: SpanRow[] = [];
  let hideBelow: number | null = null;
  for (const row of rows) {
    if (hideBelow !== null && row.depth > hideBelow) continue;
    hideBelow = collapsed.has(row.span.span_id) && row.childIds.length > 0 ? row.depth : null;
    visible.push(row);
  }
  return visible;
}

/** The span to select first: the first that errored or never finished (that is where to look), else the first. */
export function initialSpan(rows: SpanRow[]): string | null {
  const flagged = rows.find((row) => row.span.status === "error" || row.span.error !== null || isUnfinished(row.span));
  return (flagged ?? rows[0])?.span.span_id ?? null;
}
