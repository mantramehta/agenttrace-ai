// TEST DATA ONLY. Typed against the generated API contract, so a backend change breaks these at compile
// time. Values are synthetic and are never shown by the app; the app displays only what the API returns.
import type { ComparisonView, RunCases, RunDetail, RunPage, RunSummary, TrialAssertions, TrialDetail, TrialJudge, TrialSummary, TrialTraces, VersionPage } from "../api/types";
import { buildUrl } from "../api/client";
import { DEFAULT_VIEW, type RunsView, toApiQuery } from "../runsQuery";

export const SHA_A = "a1".repeat(32);
export const SHA_B = "b2".repeat(32);

export function makeRun(over: Partial<RunSummary> = {}): RunSummary {
  return {
    run_id: "run-20261201t100000z-aaaa0001",
    suite_id: "synthetic-suite",
    source: "provider_run",
    status: "completed",
    verdict: "PASS",
    version: { config_sha256: SHA_A, version: "vx", model: "synthetic-model", effort: "low" },
    started_at: "2026-12-01T10:00:00Z",
    finished_at: "2026-12-01T10:00:30Z",
    trials: { planned: 2, recorded: 2, passed: 2, failed: 0, inconclusive: 0, errored: 0 },
    critical_violations: 0,
    cost: {
      agent_known_usd: "0.0000300", agent_upper_bound_usd: "0.0000300", agent_complete: true,
      judge_known_usd: null, judge_upper_bound_usd: null, judge_complete: null,
      embedding_upper_bound_usd: null,
    },
    ...over,
  };
}

export function makePage(items: RunSummary[], total = items.length, over: Partial<RunPage> = {}): RunPage {
  return { items, total, limit: 20, offset: 0, ...over };
}

export function makeVersions(total = 2, shown = total): VersionPage {
  const all = [
    { config_sha256: SHA_A, version: "vx", model: "synthetic-model", effort: "low", settings: {}, runs: 3, first_started_at: null, last_started_at: null },
    { config_sha256: SHA_B, version: "vy", model: "synthetic-model", effort: null, settings: {}, runs: 1, first_started_at: null, last_started_at: null },
  ];
  return { items: all.slice(0, shown), total, limit: 100, offset: 0 };
}

export function makeTrial(over: Partial<TrialSummary> = {}): TrialSummary {
  return {
    trial_id: 1, case_id: "case-a", trial_index: 0, outcome: "passed", critical_violation: false,
    proven_failure: false, finding: "passed", agent_cost_usd: "0.0000150", ...over,
  };
}

export function makeRunDetail(over: Partial<RunDetail> = {}): RunDetail {
  const { cost, version, ...summary } = makeRun();
  return {
    ...summary, cost, version, notice: "synthetic test fixture", git_sha: null, trials_per_case: 1,
    persisted_at: "2026-12-16T08:11:54Z", trial_list: [], ...over,
  };
}

export function makeCase(over: Partial<RunCases["cases"][number]> = {}): RunCases["cases"][number] {
  return { case_id: "case-a", position: 0, recorded: 0, passed: 0, failed: 0, inconclusive: 0, errored: 0, critical_violations: 0, trials: [], ...over };
}

export function makeTrialDetail(over: Partial<TrialDetail> = {}): TrialDetail {
  return {
    trial_id: 7, run_id: "run-20261201t100000z-aaaa0001", case_id: "case-a", trial_index: 0, outcome: "passed",
    critical_violation: false, proven_failure: false, finding: "passed", agent_cost_usd: "0.0000150",
    execution_complete: true, infrastructure_failure: null, agent_status: "completed", errors: [],
    evidence_truncated: false, agent_trace_id: null, judge_trace_id: null, assertion_outcomes: {}, judge_kinds: [], ...over,
  };
}

export function makeAssertion(position: number, over: Partial<TrialAssertions["assertions"][number]> = {}): TrialAssertions["assertions"][number] {
  return {
    assertion_id: `check-${position + 1}`, position, kind: "synthetic_kind", critical: false, outcome: "passed",
    explanation: `synthetic explanation ${position + 1}`, expected: null, actual: null, evidence: [], ...over,
  };
}

/** The key the fake API uses for the runs request of a view (the client's own URL building, minus /api). */
export function runsKey(view: Partial<RunsView> = {}): string {
  return buildUrl("/runs", toApiQuery({ ...DEFAULT_VIEW, ...view })).replace(/^\/api/, "");
}

type Trace = NonNullable<TrialTraces["agent"]>;
type Span = Trace["spans"][number];
type JudgeResult = TrialJudge["results"][number];

/** A synthetic span id: a valid UUID whose last group is the given number. */
export const spanId = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

export function makeSpan(n: number, over: Partial<Span> = {}): Span {
  return {
    span_id: spanId(n), parent_span_id: null, seq: n, kind: "llm", name: `span-${n}`, status: "ok",
    start_time: "2026-12-01T10:00:00.000000Z", end_time: "2026-12-01T10:00:01.000000Z", duration_ms: 1000,
    input: null, output: null, attributes: {}, error: null, ...over,
  };
}

export function makeTrace(spans: Span[], over: Partial<Trace> = {}): Trace {
  return {
    trace_id: "00000000-0000-4000-9000-000000000001", role: "agent", name: "synthetic-suite/case-a/trial-0", status: "ok",
    start_time: "2026-12-01T10:00:00.000000Z", end_time: "2026-12-01T10:00:04.000000Z", duration_ms: 4000,
    attributes: {}, error: null, spans, ...over,
  };
}

export function makeJudgeResult(over: Partial<JudgeResult> = {}): JudgeResult {
  return {
    kind: "groundedness", template_version: "synthetic-template-v1", template_sha256: "c3".repeat(32), status: "assessed",
    verdict: "supported", reason: null, trace_id: "00000000-0000-4000-9000-000000000002", requested_model: "synthetic-model",
    responding_model: "synthetic-model", response_id: "synthetic-response", input_tokens: 100, output_tokens: 20,
    cost_usd: "0.0000420", problems: [], passages: [], claims: [], ...over,
  };
}

export function makeJudge(results: JudgeResult[], trialId = 7, outcome = "passed"): TrialJudge {
  return { trial_id: trialId, trial_outcome: outcome, note: "synthetic advisory note", results };
}

type Comparison = ComparisonView["comparison"];
type Side = Comparison["a"];
type CaseDiff = Comparison["cases"][number];
type AssertionDiffT = CaseDiff["assertions"][number];

export const RUN_BASE = "run-20261201t100000z-aaaa0001";
export const RUN_CAND = "run-20261202t100000z-bbbb0002";

export function makeSide(over: Partial<Side> = {}): Side {
  return {
    label: "baseline", run_id: RUN_BASE, verdict: "PASS", trials: 2,
    outcomes: { passed: 2, failed: 0, inconclusive: 0, errored: 0 }, critical_violations: 0,
    cost: { known_usd: "0.0000300", upper_bound_usd: "0.0000300", complete: true, parts: ["agent"] }, ...over,
  };
}

export function makeAssertionDiff(id: string, over: Partial<AssertionDiffT> = {}): AssertionDiffT {
  return { assertion_id: id, a: { passed: 1 }, b: { passed: 1 }, vacuous_a: 0, vacuous_b: 0, ...over };
}

export function makeCaseDiff(caseId: string, over: Partial<CaseDiff> = {}): CaseDiff {
  return {
    case_id: caseId, label: "unchanged",
    outcomes_a: { passed: 1, failed: 0, inconclusive: 0, errored: 0 }, outcomes_b: { passed: 1, failed: 0, inconclusive: 0, errored: 0 },
    proven_failures_a: 0, proven_failures_b: 0, critical_a: 0, critical_b: 0,
    assertions: [makeAssertionDiff("status")], ...over,
  };
}

export function makeComparison(over: Partial<Comparison> = {}, view: Partial<ComparisonView> = {}): ComparisonView {
  const comparison: Comparison = {
    source: "provider_run", suite_id: "synthetic-suite",
    a: makeSide(), b: makeSide({ label: "candidate", run_id: RUN_CAND }),
    cases: [makeCaseDiff("case-a")], regression_observed: false, coverage_notes: [],
    caveat: "synthetic engine caveat", ...over,
  };
  return {
    baseline_run_id: comparison.a.run_id, candidate_run_id: comparison.b.run_id, comparison,
    cost_difference: { known_usd: "0", upper_bound_usd: "0" }, ...view,
  };
}
