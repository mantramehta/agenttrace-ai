import { describe, expect, it } from "vitest";
import { describeCost, describeTrialCost, formatDuration, formatUtc, formatUtcExact } from "./format";

const none = {
  agent_known_usd: null, agent_upper_bound_usd: null, agent_complete: null,
  judge_known_usd: null, judge_upper_bound_usd: null, judge_complete: null,
  embedding_upper_bound_usd: null,
};

describe("formatUtc", () => {
  it("is UTC, labelled, and independent of the machine's time zone", () => {
    expect(formatUtc("2026-12-14T12:09:14.564589+00:00")).toBe("2026-12-14 12:09 UTC");
    expect(formatUtc("2026-12-14T12:09:14Z", true)).toBe("2026-12-14 12:09:14 UTC");
    expect(formatUtc("2026-12-14T23:30:00-05:00")).toBe("2026-12-15 04:30 UTC"); // converted, not just relabelled
  });

  it("can leave the zone off where a column header already says UTC", () => {
    expect(formatUtc("2026-12-14T12:09:14Z", false, false)).toBe("2026-12-14 12:09");
  });

  it("shows unparseable input as it came instead of throwing", () => {
    expect(formatUtc("not a date")).toBe("not a date");
  });
});

describe("describeCost: the backend's meaning is kept", () => {
  it("a complete cost is exact, shown with its exact string", () => {
    const parts = describeCost({ ...none, agent_known_usd: "0.0009134", agent_upper_bound_usd: "0.0009134", agent_complete: true });
    expect(parts).toEqual([{ label: "Agent", text: "$0.0009134", kind: "exact", caveat: null }]);
  });

  it("an incomplete cost is a floor and a ceiling, never 'spent'", () => {
    const [agent] = describeCost({ ...none, agent_known_usd: "0.0000600", agent_upper_bound_usd: "0.0200600", agent_complete: false });
    expect(agent).toMatchObject({ kind: "partial", text: "at least $0.0000600, at most $0.0200600" });
    expect(agent?.caveat).toMatch(/not known exactly/);
  });

  it("embeddings are only ever an upper bound", () => {
    const parts = describeCost({ ...none, agent_known_usd: "0.001", agent_upper_bound_usd: "0.001", agent_complete: true, embedding_upper_bound_usd: "0.00000176" });
    expect(parts[1]).toMatchObject({ label: "Embeddings", kind: "bound", text: "at most $0.00000176" });
    expect(parts[1]?.caveat).toMatch(/not a measured cost/);
  });

  it("a missing agent record says so, and a missing judge record is simply absent", () => {
    expect(describeCost(none)).toEqual([{ label: "Agent", text: "not recorded", kind: "unknown", caveat: null }]);
  });

  it("includes the judge when its cost was recorded", () => {
    const parts = describeCost({ ...none, agent_known_usd: "0.1", agent_upper_bound_usd: "0.1", agent_complete: true, judge_known_usd: "0.0003365", judge_upper_bound_usd: "0.0003365", judge_complete: true });
    expect(parts.map((p) => [p.label, p.text])).toEqual([["Agent", "$0.1"], ["Judge", "$0.0003365"]]);
  });

  it("never adds, rounds or reformats an amount: text is built from the API's strings", () => {
    const parts = describeCost({ ...none, agent_known_usd: "0.10", agent_upper_bound_usd: "0.10", agent_complete: true, judge_known_usd: "0.20", judge_upper_bound_usd: "0.20", judge_complete: true });
    expect(parts.map((p) => p.text)).toEqual(["$0.10", "$0.20"]); // trailing zeros kept, no 0.30 anywhere
  });

  it("a known zero is shown as zero, not as missing", () => {
    expect(describeCost({ ...none, agent_known_usd: "0", agent_upper_bound_usd: "0", agent_complete: true })[0]?.text).toBe("$0");
  });
});

describe("describeTrialCost", () => {
  it("separates unknown from a known zero", () => {
    expect(describeTrialCost(null)).toBe("unknown");
    expect(describeTrialCost("0")).toBe("$0");
    expect(describeTrialCost("0.0002295")).toBe("$0.0002295");
  });
});

describe("formatUtcExact", () => {
  it("shows a recorded timestamp with every fractional digit, labelled UTC", () => {
    expect(formatUtcExact("2026-12-14T11:50:16.183386Z")).toBe("2026-12-14 11:50:16.183386 UTC");
    expect(formatUtcExact("2026-12-14T11:50:16Z")).toBe("2026-12-14 11:50:16 UTC");
    expect(formatUtcExact("2026-12-14T11:50:16.5+00:00")).toBe("2026-12-14 11:50:16.5 UTC");
  });

  it("converts a non-UTC offset, omits the zone on request, and shows garbage as is", () => {
    expect(formatUtcExact("2026-12-14T13:50:16.25+02:00")).toBe("2026-12-14 11:50:16.250 UTC");
    expect(formatUtcExact("2026-12-14T11:50:16.183386Z", false)).toBe("2026-12-14 11:50:16.183386");
    expect(formatUtcExact("yesterday")).toBe("yesterday");
  });
});

describe("formatDuration", () => {
  it("is readable at every scale", () => {
    expect(formatDuration(0.3322)).toBe("0.33 ms");
    expect(formatDuration(135.4853)).toBe("135.5 ms");
    expect(formatDuration(3942.9749)).toBe("3.94 s");
    expect(formatDuration(0)).toBe("0.00 ms");
  });

  it("never shows a missing duration as zero", () => {
    expect(formatDuration(null)).toBe("not recorded");
    expect(formatDuration(Number.NaN)).toBe("not recorded");
  });
});
