import { afterEach, describe, expect, it, vi } from "vitest";
import { buildUrl } from "./api/client";
import { EVIDENCE_RUNS, OVERVIEW_RUN_LIMIT, factsOf, interpret, loadOverview, pickPair, pickTraceTarget } from "./overview";
import { makeAssertion, makePage, makeRun, makeRunDetail, makeTrial } from "./test/fixtures";
import { fakeApi, json } from "./test/helpers";

afterEach(() => vi.unstubAllGlobals());

const run = (id: string, over: Parameters<typeof makeRun>[0] = {}) =>
  makeRun({ run_id: `run-20261201t100000z-${id}`, ...over });
const RUNS_KEY = buildUrl("/runs", { sort: "-started_at", limit: OVERVIEW_RUN_LIMIT }).replace(/^\/api/, "");

describe("factsOf: counted from the trial's own assertions", () => {
  const judge = (outcome: string) => makeAssertion(14, { assertion_id: "groundedness", kind: "groundedness_judge", outcome });
  const checks = (n: number, critical = 0) =>
    Array.from({ length: n }, (_, i) => makeAssertion(i, { critical: i < critical }));

  it("separates the deterministic checks from the judge, and counts the critical ones", () => {
    const facts = factsOf(7, [...checks(14, 3), judge("error")]);
    expect(facts).toEqual({
      trialId: 7, deterministicTotal: 14, deterministicPassed: 14, deterministicFailed: 0,
      criticalTotal: 3, criticalPassed: 3, judge: "error",
    }); // fmt: skip
  });

  it("counts a failed deterministic check and reports no judge when none ran", () => {
    const facts = factsOf(1, [...checks(3), makeAssertion(9, { outcome: "failed" })]);
    expect([facts.deterministicTotal, facts.deterministicPassed, facts.deterministicFailed, facts.judge]).toEqual([4, 3, 1, null]);
  });
});

describe("pickPair: a real comparable pair or nothing", () => {
  it("takes the oldest as the baseline and the newest as the candidate of one suite", () => {
    const a = run("aaaa0001", { started_at: "2026-12-01T10:00:00Z" });
    const b = run("aaaa0002", { started_at: "2026-12-03T10:00:00Z" });
    const c = run("aaaa0003", { started_at: "2026-12-02T10:00:00Z" });
    const pair = pickPair([b, c, a]);
    expect([pair?.baseline.run_id, pair?.candidate.run_id]).toEqual([a.run_id, b.run_id]);
  });

  it("never pairs runs of different suites, and ignores incomplete runs", () => {
    expect(pickPair([run("aaaa0001"), run("aaaa0002", { suite_id: "other-suite" })])).toBeNull();
    expect(pickPair([run("aaaa0001"), run("aaaa0002", { status: "incomplete" })])).toBeNull();
    expect(pickPair([run("aaaa0001")])).toBeNull();
    expect(pickPair([])).toBeNull();
  });

  it("prefers the suite with more comparable runs", () => {
    const rag = [run("aaaa0001", { suite_id: "rag" }), run("aaaa0002", { suite_id: "rag" }), run("aaaa0003", { suite_id: "rag" })];
    const refunds = [run("bbbb0001", { suite_id: "refunds", started_at: "2026-12-30T10:00:00Z" }), run("bbbb0002", { suite_id: "refunds", started_at: "2026-12-31T10:00:00Z" })];
    expect(pickPair([...refunds, ...rag])?.baseline.suite_id).toBe("rag");
  });
});

describe("interpret: what a result means, and what it does not", () => {
  const incon = (over: Parameters<typeof makeRun>[0] = {}) =>
    makeRun({ verdict: "INCONCLUSIVE", trials: { planned: 1, recorded: 1, passed: 0, failed: 0, inconclusive: 0, errored: 1 }, ...over });
  const facts = (over: Partial<NonNullable<ReturnType<typeof factsOf>>> = {}) => ({
    ...factsOf(1, Array.from({ length: 14 }, (_, i) => makeAssertion(i, { critical: i < 3 }))), judge: "error", ...over,
  }); // fmt: skip

  it("an errored trial is never described as the agent failing", () => {
    const text = interpret({ run: incon(), trialId: 1, facts: facts() });
    const all = [text.headline, ...text.facts].join(" | ");
    expect(text.headline).toContain("Not a pass, and no agent failure was proven");
    expect(text.headline).toContain("says nothing about the agent");
    expect(text.facts).toEqual([
      "14 of 14 deterministic checks passed (3 of 3 critical)",
      "the groundedness judge recorded an ERROR (an evaluator problem)",
      "0 critical violations",
    ]);
    expect(all).not.toMatch(/misbehav|business-rule|regression|agent failed/i);
  });

  it("a PASS says only what a pass means", () => {
    const text = interpret({ run: makeRun({ verdict: "PASS" }), trialId: 1, facts: facts({ judge: "passed" }) });
    expect(text.headline).toBe("Every planned trial ran and passed its checks.");
    expect(text.facts).toContain("the groundedness judge passed");
  });

  it("a FAIL blames the agent only when a deterministic check failed", () => {
    const run = makeRun({ verdict: "FAIL" });
    const deterministic = interpret({ run, trialId: 1, facts: facts({ deterministicFailed: 1, deterministicPassed: 13 }) });
    expect(deterministic.headline).toContain("A deterministic check failed");
    const judgeOnly = interpret({ run, trialId: 1, facts: facts({ judge: "failed" }) });
    expect(judgeOnly.headline).toBe("At least one trial failed its checks.");
    expect(judgeOnly.facts).toContain("the groundedness judge failed");
  });

  it("still explains a run whose details could not be read, without inventing facts", () => {
    const text = interpret({ run: incon(), trialId: null, facts: null });
    expect(text.headline).toContain("no agent failure was proven");
    expect(text.facts).toEqual(["0 critical violations"]);
  });

  it("an incomplete or evidence-poor INCONCLUSIVE run is described as such", () => {
    const run = incon({ trials: { planned: 2, recorded: 1, passed: 1, failed: 0, inconclusive: 0, errored: 0 } });
    expect(interpret({ run, trialId: null, facts: null }).headline).toBe("Not a pass: the evidence was missing or the run was incomplete.");
  });

  it("pluralizes counts", () => {
    const two = incon({ critical_violations: 2, trials: { planned: 3, recorded: 3, passed: 1, failed: 0, inconclusive: 0, errored: 2 } });
    const text = interpret({ run: two, trialId: null, facts: null });
    expect(text.headline).toContain("2 trials errored");
    expect(text.facts).toEqual(["2 critical violations"]);
  });
});

describe("loadOverview: only the existing read-only API", () => {
  const detail = (runId: string, trialId: number) => makeRunDetail({ run_id: runId, trial_list: [makeTrial({ trial_id: trialId })] });

  it("reads the newest runs, then each run's first trial, and nothing else", async () => {
    const a = run("aaaa0001", { started_at: "2026-12-01T10:00:00Z" });
    const b = run("aaaa0002", { started_at: "2026-12-02T10:00:00Z", verdict: "INCONCLUSIVE" });
    const { calls } = fakeApi({
      [RUNS_KEY]: json(makePage([b, a])),
      [`/runs/${b.run_id}`]: json(detail(b.run_id, 2)),
      [`/runs/${a.run_id}`]: json(detail(a.run_id, 1)),
      "/trials/2/assertions": json({ trial_id: 2, trial_outcome: "errored", assertions: [makeAssertion(0)] }),
      "/trials/1/assertions": json({ trial_id: 1, trial_outcome: "passed", assertions: [makeAssertion(0)] }),
    });
    const data = await loadOverview(new AbortController().signal);
    expect(data.runs.map((r) => [r.run.run_id, r.trialId, r.facts?.deterministicTotal])).toEqual([[b.run_id, 2, 1], [a.run_id, 1, 1]]);
    expect(data.pair?.baseline.run_id).toBe(a.run_id);
    expect(calls.every((c) => c.init?.method === undefined || c.init.method === "GET")).toBe(true);
    expect(calls.map((c) => c.url).sort()).toEqual(
      [`/api${RUNS_KEY}`, `/api/runs/${a.run_id}`, `/api/runs/${b.run_id}`, "/api/trials/1/assertions", "/api/trials/2/assertions"].sort(),
    );
  });

  it("opens only the newest few runs for their evidence", async () => {
    const many = Array.from({ length: EVIDENCE_RUNS + 2 }, (_, i) => run(`cccc00${String(i).padStart(2, "0")}`));
    const handlers: Record<string, ReturnType<typeof json>> = { [RUNS_KEY]: json(makePage(many, 40)) };
    many.slice(0, EVIDENCE_RUNS).forEach((r, i) => {
      handlers[`/runs/${r.run_id}`] = json(detail(r.run_id, i + 1));
      handlers[`/trials/${i + 1}/assertions`] = json({ trial_id: i + 1, trial_outcome: "passed", assertions: [] });
    });
    const { calls } = fakeApi(handlers);
    const data = await loadOverview(new AbortController().signal);
    expect(data.total).toBe(40); // the real total, even though fewer runs were read
    expect(data.runs.filter((r) => r.trialId !== null)).toHaveLength(EVIDENCE_RUNS);
    expect(calls).toHaveLength(1 + EVIDENCE_RUNS * 2);
  });

  it("a failing detail request leaves that run listed with its summary only", async () => {
    const a = run("aaaa0001");
    const b = run("aaaa0002");
    fakeApi({
      [RUNS_KEY]: json(makePage([a, b])),
      [`/runs/${a.run_id}`]: new Response("", { status: 500 }),
      [`/runs/${b.run_id}`]: json(detail(b.run_id, 9)),
      "/trials/9/assertions": new Response("", { status: 503 }),
    });
    const data = await loadOverview(new AbortController().signal);
    expect(data.runs.map((r) => [r.trialId, r.facts])).toEqual([[null, null], [9, null]]);
  });

  it("fails as a whole only when the run list itself cannot be read", async () => {
    fakeApi({ [RUNS_KEY]: new Response("", { status: 503 }) });
    await expect(loadOverview(new AbortController().signal)).rejects.toThrow();
  });
});

describe("pickTraceTarget", () => {
  const entry = (verdict: string, trialId: number | null) => ({ run: makeRun({ run_id: `r${verdict}${trialId}`, verdict }), trialId, facts: null });
  it("prefers a PASS run's trial even when it is not the newest", () => {
    const runs = [entry("INCONCLUSIVE", 9), entry("PASS", 4)];
    expect(pickTraceTarget(runs)?.trialId).toBe(4);
  });
  it("skips a PASS run whose trial could not be read", () => {
    expect(pickTraceTarget([entry("PASS", null), entry("INCONCLUSIVE", 9)])?.trialId).toBe(9);
  });
  it("is null when no trial is readable", () => {
    expect(pickTraceTarget([entry("PASS", null)])).toBeNull();
    expect(pickTraceTarget([])).toBeNull();
  });
});
