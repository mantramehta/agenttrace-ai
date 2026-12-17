import { api } from "./api/client";
import type { RunSummary, TrialAssertions } from "./api/types";

/** How many of the newest runs the Overview reads, and how many of those it opens for their evidence. */
export const OVERVIEW_RUN_LIMIT = 100;
export const EVIDENCE_RUNS = 4;
/** The kind the groundedness judge's assertion is stored under (agenttrace.evaluation.judge). */
export const JUDGE_KIND = "groundedness_judge";

type Assertion = TrialAssertions["assertions"][number];

/** What one trial's assertions say, counted from the API's own records. */
export interface TrialFacts {
  trialId: number;
  deterministicTotal: number;
  deterministicPassed: number;
  deterministicFailed: number;
  criticalTotal: number;
  criticalPassed: number;
  /** The judge assertion's outcome ("passed", "failed", "insufficient_evidence", "error"), or null when no judge ran. */
  judge: string | null;
}

export interface OverviewRun {
  run: RunSummary;
  /** The run's first trial, the one the Trace Inspector link opens. Null when the details could not be read. */
  trialId: number | null;
  facts: TrialFacts | null;
}

export interface OverviewData {
  total: number;
  runs: OverviewRun[];
  /** Two comparable runs of one suite (oldest as the baseline), or null when the data has no such pair. */
  pair: { baseline: RunSummary; candidate: RunSummary } | null;
}

export function factsOf(trialId: number, assertions: readonly Assertion[]): TrialFacts {
  const deterministic = assertions.filter((a) => a.kind !== JUDGE_KIND);
  const critical = deterministic.filter((a) => a.critical);
  const judge = assertions.find((a) => a.kind === JUDGE_KIND);
  return {
    trialId,
    deterministicTotal: deterministic.length,
    deterministicPassed: deterministic.filter((a) => a.outcome === "passed").length,
    deterministicFailed: deterministic.filter((a) => a.outcome === "failed").length,
    criticalTotal: critical.length,
    criticalPassed: critical.filter((a) => a.outcome === "passed").length,
    judge: judge?.outcome ?? null,
  };
}

/**
 * Two runs the comparison engine can compare: the same suite, both completed. The suite with the most
 * such runs wins (the newest on a tie); within it the OLDEST is the baseline and the NEWEST the candidate.
 * Never invented: with no such pair the Overview links to the empty comparison picker instead.
 */
export function pickPair(runs: readonly RunSummary[]): OverviewData["pair"] {
  const bySuite = new Map<string, RunSummary[]>();
  for (const run of runs) {
    if (run.status !== "completed") continue;
    bySuite.set(run.suite_id, [...(bySuite.get(run.suite_id) ?? []), run]);
  }
  let best: RunSummary[] = [];
  for (const group of bySuite.values()) {
    const newest = (g: RunSummary[]) => Math.max(...g.map((r) => Date.parse(r.started_at)));
    if (group.length > best.length || (group.length === best.length && best.length > 0 && newest(group) > newest(best))) best = group;
  }
  if (best.length < 2) return null;
  const ordered = [...best].sort((a, b) => Date.parse(a.started_at) - Date.parse(b.started_at) || a.run_id.localeCompare(b.run_id));
  return { baseline: ordered[0]!, candidate: ordered[ordered.length - 1]! };
}

/**
 * Read the newest runs, then open the first few for their first trial's assertions. A run whose details
 * fail to load still appears (with its summary only): one bad request never hides the others.
 */
export async function loadOverview(signal: AbortSignal): Promise<OverviewData> {
  const page = await api.listRuns({ sort: "-started_at", limit: OVERVIEW_RUN_LIMIT }, { signal });
  const detailed = await Promise.all(
    page.items.map(async (run, index): Promise<OverviewRun> => {
      if (index >= EVIDENCE_RUNS) return { run, trialId: null, facts: null };
      try {
        const detail = await api.getRun(run.run_id, { signal });
        const first = detail.trial_list[0];
        if (first === undefined) return { run, trialId: null, facts: null };
        try {
          const assertions = await api.getTrialAssertions(first.trial_id, { signal });
          return { run, trialId: first.trial_id, facts: factsOf(first.trial_id, assertions.assertions) };
        } catch (error) {
          if (signal.aborted) throw error;
          return { run, trialId: first.trial_id, facts: null };
        }
      } catch (error) {
        if (signal.aborted) throw error;
        return { run, trialId: null, facts: null };
      }
    }),
  );
  return { total: page.total, runs: detailed, pair: pickPair(page.items) };
}

/**
 * The run whose trial the Trace Inspector card opens: a PASS run with a readable trial when one exists (the
 * clearest first trace), otherwise any run with a readable trial, otherwise null. Chosen from real data only.
 */
export function pickTraceTarget(runs: readonly OverviewRun[]): OverviewRun | null {
  const readable = runs.filter((r) => r.trialId !== null);
  return readable.find((r) => r.run.verdict === "PASS") ?? readable[0] ?? null;
}

export interface Interpretation {
  /** One sentence: what this result means, and what it does not. */
  headline: string;
  /** Supporting facts, only ever counted from the run's own records. */
  facts: string[];
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/**
 * Explain a run in the platform's own terms. The wording follows the evaluator: a critical failure comes
 * only from a deterministic check; the judge is one non-critical assertion; ERROR (infrastructure, harness
 * or evaluator) says nothing about the agent, so an errored trial is never described as the agent failing.
 */
export function interpret({ run, facts }: OverviewRun): Interpretation {
  const t = run.trials;
  const lines: string[] = [];
  if (facts !== null) {
    lines.push(
      `${facts.deterministicPassed} of ${facts.deterministicTotal} deterministic checks passed` +
        (facts.criticalTotal > 0 ? ` (${facts.criticalPassed} of ${facts.criticalTotal} critical)` : ""),
    );
    if (facts.judge === "error") lines.push("the groundedness judge recorded an ERROR (an evaluator problem)");
    else if (facts.judge === "failed") lines.push("the groundedness judge failed");
    else if (facts.judge === "insufficient_evidence") lines.push("the groundedness judge was uncertain");
    else if (facts.judge === "passed") lines.push("the groundedness judge passed");
  }
  lines.push(`${plural(run.critical_violations, "critical violation")}`);

  if (run.verdict === "PASS") return { headline: "Every planned trial ran and passed its checks.", facts: lines };
  if (run.verdict === "FAIL") {
    const deterministic = facts !== null && facts.deterministicFailed > 0;
    return {
      headline: deterministic
        ? "A deterministic check failed: the agent misbehaved in at least one trial."
        : "At least one trial failed its checks.",
      facts: lines,
    };
  }
  if (t.errored > 0) {
    return {
      headline:
        `Not a pass, and no agent failure was proven. ${plural(t.errored, "trial")} errored: an infrastructure, ` +
        "harness or evaluator problem, which says nothing about the agent.",
      facts: lines,
    };
  }
  return { headline: "Not a pass: the evidence was missing or the run was incomplete.", facts: lines };
}
