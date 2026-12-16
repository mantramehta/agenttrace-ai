import { describe, expect, it } from "vitest";
import { ApiError } from "./api/errors";
import { checkComparison, describeDifference, describeSideCost, notComparableReason, parseSelection, signedUsd } from "./comparison";
import { makeComparison, makeSide, RUN_BASE, RUN_CAND } from "./test/fixtures";

describe("parseSelection", () => {
  it("reads valid run ids and keeps their order", () => {
    expect(parseSelection(new URLSearchParams(`baseline=${RUN_BASE}&candidate=${RUN_CAND}`))).toEqual({ baseline: RUN_BASE, candidate: RUN_CAND, ignored: [] });
    expect(parseSelection(new URLSearchParams(`candidate=${RUN_BASE}`))).toEqual({ baseline: null, candidate: RUN_BASE, ignored: [] });
    expect(parseSelection(new URLSearchParams(""))).toEqual({ baseline: null, candidate: null, ignored: [] });
  });

  it("ignores and names anything that is not a run id, so it is never sent", () => {
    expect(parseSelection(new URLSearchParams(`baseline=<img>&candidate=${RUN_CAND}`))).toEqual({ baseline: null, candidate: RUN_CAND, ignored: ["baseline"] });
    expect(parseSelection(new URLSearchParams("baseline=run-1&candidate=RUN-20261202T100000Z-BBBB0002")).ignored).toEqual(["baseline", "candidate"]);
  });
});

describe("money, by text only", () => {
  it("signs a difference without converting it to a number", () => {
    expect(signedUsd("-0.00017046")).toBe("−$0.00017046");
    expect(signedUsd("0.0009437")).toBe("+$0.0009437");
    expect(signedUsd("0.000000000000000001")).toBe("+$0.000000000000000001"); // beyond float precision, kept exactly
    expect(signedUsd("0")).toBe("$0");
    expect(signedUsd("-0.0000")).toBe("$0");
  });

  it("keeps a run's exact, partial and unknown cost apart", () => {
    expect(describeSideCost(makeSide().cost)).toEqual({ text: "$0.0000300", kind: "exact", note: null });
    const partial = describeSideCost({ known_usd: "0.0011926", upper_bound_usd: "0.00142212", complete: false, parts: ["agent", "judge", "embeddings"] });
    expect(partial.text).toBe("at least $0.0011926, at most $0.00142212");
    expect(partial.kind).toBe("partial");
    expect(partial.note).toMatch(/embeddings upper bound .* not measured spending/);
    expect(describeSideCost({ known_usd: "1", upper_bound_usd: "2", complete: false, parts: ["agent"] }).note).toMatch(/no recorded price/);
    expect(describeSideCost(null)).toMatchObject({ text: "no cost record", kind: "unknown" });
  });

  it("shows the exact difference only when the API has one, and labels the bounds difference as bounds", () => {
    expect(describeDifference(makeComparison({}, { cost_difference: { known_usd: "0.0009437", upper_bound_usd: "0.0009437" } }))).toEqual({
      exact: { text: "+$0.0009437", known: true },
      bounds: null,
    });
    const partial = makeComparison(
      { a: makeSide({ cost: { known_usd: "1", upper_bound_usd: "2", complete: false, parts: ["agent"] } }) },
      { cost_difference: { known_usd: null, upper_bound_usd: "-0.00017046" } },
    );
    expect(describeDifference(partial)).toEqual({ exact: { text: "unknown: at least one total is not exact", known: false }, bounds: "−$0.00017046" });
    const missing = makeComparison({ b: makeSide({ cost: null }) }, { cost_difference: { known_usd: null, upper_bound_usd: null } });
    expect(describeDifference(missing)).toEqual({ exact: { text: "unknown: a run has no cost record", known: false }, bounds: null });
  });
});

describe("notComparableReason", () => {
  it("recognises only the engine's refusal", () => {
    expect(notComparableReason(new ApiError("http", "x", 422, "not comparable: the runs used different suites or cases"))).toBe("the runs used different suites or cases");
    expect(notComparableReason(new ApiError("http", "x", 422, "invalid request parameters"))).toBeNull(); // a validation error
    expect(notComparableReason(new ApiError("http", "x", 404, "baseline run not found"))).toBeNull();
    expect(notComparableReason(new ApiError("network", "x"))).toBeNull();
  });
});

describe("checkComparison", () => {
  it("accepts a complete comparison", () => {
    const view = makeComparison();
    expect(checkComparison(view)).toBe(view);
  });

  it.each([
    ["no comparison", {}],
    ["cases missing", (() => { const v = makeComparison() as unknown as { comparison: Record<string, unknown> }; delete v.comparison.cases; return v; })()],
    ["a count that is not a number", makeComparison({ a: makeSide({ outcomes: { passed: "2" as unknown as number } }) })],
    ["an assertion without counts", makeComparison({ cases: [{ ...makeComparison().comparison.cases[0]!, assertions: [{ assertion_id: "x" } as never] }] })],
    ["no cost difference", { ...makeComparison(), cost_difference: undefined }],
  ])("refuses %s as a whole instead of showing gaps", (_name, value) => {
    expect(() => checkComparison(value)).toThrow(ApiError);
    try {
      checkComparison(value);
    } catch (error) {
      expect((error as ApiError).kind).toBe("invalid_response");
    }
  });
});
