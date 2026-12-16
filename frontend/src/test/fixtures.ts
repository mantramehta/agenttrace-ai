// TEST DATA ONLY. Typed against the generated API contract, so a backend change breaks these at compile
// time. Values are synthetic and are never shown by the app; the app displays only what the API returns.
import type { RunCases, RunDetail, RunPage, RunSummary, TrialAssertions, TrialDetail, TrialSummary, VersionPage } from "../api/types";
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
