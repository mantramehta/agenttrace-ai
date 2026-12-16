import { describe, expect, it } from "vitest";
import { makeSpan, makeTrace, spanId } from "./test/fixtures";
import { buildRows, initialSpan, isUnfinished, time, visibleRows } from "./traceTree";

const names = (rows: ReturnType<typeof buildRows>) => rows.map((r) => `${"  ".repeat(r.depth)}${r.span.name}`);

describe("buildRows", () => {
  it("nests children under their parent and keeps the recorded order among siblings", () => {
    // Recorded order: a child of `tool` is recorded after a later sibling of `tool`. It must still appear under
    // `tool`, and the siblings must keep their recorded order (never re-sorted by name or duration).
    const trace = makeTrace([
      makeSpan(0, { name: "root", kind: "agent" }),
      makeSpan(1, { name: "z-llm", parent_span_id: spanId(0) }),
      makeSpan(2, { name: "tool", kind: "tool", parent_span_id: spanId(0) }),
      makeSpan(3, { name: "a-llm", parent_span_id: spanId(0) }),
      makeSpan(4, { name: "retrieval", kind: "retrieval", parent_span_id: spanId(2) }),
    ]);
    const rows = buildRows(trace);
    expect(names(rows)).toEqual(["root", "  z-llm", "  tool", "    retrieval", "  a-llm"]);
    expect(rows.map((r) => r.parentId)).toEqual([null, spanId(0), spanId(0), spanId(2), spanId(0)]);
    expect(rows[0]!.childIds).toEqual([spanId(1), spanId(2), spanId(3)]);
  });

  it("shows a span whose parent is missing as a flagged root, never re-parented or dropped", () => {
    const rows = buildRows(makeTrace([makeSpan(0, { name: "root" }), makeSpan(1, { name: "lost", parent_span_id: spanId(99) })]));
    expect(names(rows)).toEqual(["root", "lost"]);
    expect(rows.map((r) => r.orphan)).toEqual([false, true]);
  });

  it("survives a parent loop (which the database prevents): every span appears exactly once", () => {
    const rows = buildRows(makeTrace([makeSpan(1, { parent_span_id: spanId(2) }), makeSpan(2, { parent_span_id: spanId(1) })]));
    expect(rows.map((r) => r.span.span_id).sort()).toEqual([spanId(1), spanId(2)]);
  });

  it("places spans on the trace's timeline from microsecond timestamps", () => {
    const trace = makeTrace(
      [
        makeSpan(0, { start_time: "2026-12-01T10:00:00.000000Z", duration_ms: 4000 }),
        makeSpan(1, { start_time: "2026-12-01T10:00:01.000250Z", duration_ms: 1000 }),
      ],
      { start_time: "2026-12-01T10:00:00.000000Z", end_time: "2026-12-01T10:00:04.000000Z" },
    );
    const [root, child] = buildRows(trace);
    expect(root!.bar).toEqual({ start: 0, width: 1, open: false });
    expect(child!.offsetMs).toBeCloseTo(1000.25, 6); // the 250 microseconds are kept
    expect(child!.bar!.start).toBeCloseTo(0.2500625, 6);
    expect(child!.bar!.width).toBeCloseTo(0.25, 6);
  });

  it("runs an unfinished span's bar to the end of the window and marks it open, inventing no duration", () => {
    const span = makeSpan(1, { status: "incomplete", start_time: "2026-12-01T10:00:03.000000Z", end_time: null, duration_ms: null });
    const [row] = buildRows(makeTrace([span], { start_time: "2026-12-01T10:00:00.000000Z", end_time: "2026-12-01T10:00:04.000000Z" }));
    expect(row!.bar).toEqual({ start: 0.75, width: 0.25, open: true });
    expect(isUnfinished(span)).toBe(true);
    expect(isUnfinished(makeSpan(2, { status: "running" }))).toBe(true);
    expect(isUnfinished(makeSpan(3))).toBe(false);
  });

  it("draws no bars when the trace has no usable window", () => {
    const rows = buildRows(makeTrace([makeSpan(0)], { start_time: "not a time" }));
    expect(rows[0]!.bar).toBeNull();
    expect(rows[0]!.offsetMs).toBeNull();
  });

  it("an unfinished trace's window ends at the last recorded moment", () => {
    const trace = makeTrace(
      [makeSpan(0, { start_time: "2026-12-01T10:00:00.000000Z", end_time: "2026-12-01T10:00:02.000000Z", duration_ms: 2000 })],
      { start_time: "2026-12-01T10:00:00.000000Z", end_time: null, duration_ms: null, status: "incomplete" },
    );
    expect(buildRows(trace)[0]!.bar).toEqual({ start: 0, width: 1, open: false });
  });
});

describe("visibleRows and initialSpan", () => {
  const rows = buildRows(
    makeTrace([
      makeSpan(0, { name: "root" }),
      makeSpan(1, { name: "tool", parent_span_id: spanId(0) }),
      makeSpan(2, { name: "retrieval", parent_span_id: spanId(1) }),
      makeSpan(3, { name: "llm", parent_span_id: spanId(0) }),
    ]),
  );

  it("hides every descendant of a collapsed span, and nothing else", () => {
    expect(visibleRows(rows, new Set([spanId(1)])).map((r) => r.span.name)).toEqual(["root", "tool", "llm"]);
    expect(visibleRows(rows, new Set([spanId(0)])).map((r) => r.span.name)).toEqual(["root"]);
    expect(visibleRows(rows, new Set([spanId(3)])).map((r) => r.span.name)).toEqual(["root", "tool", "retrieval", "llm"]); // a leaf
  });

  it("starts on the first span that errored or never finished, else the first span", () => {
    expect(initialSpan(rows)).toBe(spanId(0));
    const flagged = buildRows(makeTrace([makeSpan(0), makeSpan(1, { status: "error", parent_span_id: spanId(0) }), makeSpan(2, { end_time: null, duration_ms: null })]));
    expect(initialSpan(flagged)).toBe(spanId(1));
    expect(initialSpan([])).toBeNull();
  });
});

describe("time", () => {
  it("keeps microseconds and honours offsets", () => {
    expect(time("2026-12-01T10:00:00.000250Z")! - time("2026-12-01T10:00:00Z")!).toBeCloseTo(0.25, 9);
    expect(time("2026-12-01T12:00:00.5+02:00")).toBe(Date.parse("2026-12-01T10:00:00.500Z"));
    expect(time("garbage")).toBeNull();
    expect(time(null)).toBeNull();
  });
});
