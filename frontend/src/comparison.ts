import { ApiError } from "./api/errors";
import type { ComparisonView } from "./api/types";
import { parseRunId } from "./routes";

export type Comparison = ComparisonView["comparison"];
export type RunSide = Comparison["a"];
export type CaseDiff = Comparison["cases"][number];
export type AssertionDiff = CaseDiff["assertions"][number];
export type CostEvidence = NonNullable<RunSide["cost"]>;

// --- selection, kept in the address -------------------------------------------------------------

export interface Selection {
  baseline: string | null;
  candidate: string | null;
  /** Parameters that were present but not valid run ids. They are ignored and named, never sent. */
  ignored: ("baseline" | "candidate")[];
}

export function parseSelection(search: URLSearchParams): Selection {
  const ignored: Selection["ignored"] = [];
  const read = (name: "baseline" | "candidate") => {
    const raw = search.get(name);
    if (raw === null || raw === "") return null;
    const id = parseRunId(raw);
    if (id === null) ignored.push(name);
    return id;
  };
  return { baseline: read("baseline"), candidate: read("candidate"), ignored };
}

// --- labels, from the comparison engine ----------------------------------------------------------

/**
 * Display of the engine's per-case labels. The engine decides them (runner/compare.py): more proven failures in
 * the candidate is an observed regression, fewer an observed fix, the same number but different outcome counts
 * is changed, otherwise unchanged. This table only names and styles them.
 */
export const LABELS: Record<string, { text: string; kind: "fail" | "pass" | "inconclusive" | "neutral" }> = {
  observed_regression: { text: "observed regression", kind: "fail" },
  observed_fix: { text: "observed fix", kind: "pass" },
  changed: { text: "changed", kind: "inconclusive" },
  unchanged: { text: "unchanged", kind: "neutral" },
};
export const LABEL_ORDER = ["observed_regression", "observed_fix", "changed", "unchanged"];

// --- money: exact decimal strings, never floats -----------------------------------------------------

const ZERO = /^-?0+(\.0+)?$/;

/** A signed amount from the API's decimal string, by text only: "-0.00017046" -> "−$0.00017046". */
export function signedUsd(value: string): string {
  if (ZERO.test(value)) return "$0";
  return value.startsWith("-") ? `−$${value.slice(1)}` : `+$${value}`;
}

export interface CostText {
  text: string;
  kind: "exact" | "partial" | "unknown";
  note: string | null;
}

/** One run's total as the comparison engine computed it (agent, plus judge and embeddings when recorded). */
export function describeSideCost(cost: CostEvidence | null): CostText {
  if (cost === null) return { text: "no cost record", kind: "unknown", note: "No cost was recorded for this run, so its spending is unknown." };
  if (cost.complete) return { text: `$${cost.known_usd}`, kind: "exact", note: null };
  const embeddings = cost.parts.includes("embeddings");
  return {
    text: `at least $${cost.known_usd}, at most $${cost.upper_bound_usd}`,
    kind: "partial",
    note: embeddings
      ? "The lower figure is priced requests; the upper adds an embeddings upper bound estimated from text size, which is not measured spending."
      : "Some requests have no recorded price, so the actual spending is not known exactly.",
  };
}

export interface DifferenceText {
  /** The exact difference, candidate minus baseline, or why it is unknown. */
  exact: { text: string; known: boolean };
  /** The API's difference of the two upper bounds, shown only when the exact difference is unknown. */
  bounds: string | null;
}

/**
 * The backend's cost difference, shown for what it is. `known_usd` exists only when both totals are exact.
 * `upper_bound_usd` is the candidate's upper bound minus the baseline's: a difference of two bounds, which is
 * neither spending nor a bound on the spending difference, so it is labelled as such and never as a cost.
 */
export function describeDifference(view: ComparisonView): DifferenceText {
  const { known_usd: known, upper_bound_usd: upper } = view.cost_difference;
  const { a, b } = view.comparison;
  if (known !== null) return { exact: { text: signedUsd(known), known: true }, bounds: null };
  const reason =
    a.cost === null || b.cost === null
      ? "unknown: a run has no cost record"
      : "unknown: at least one total is not exact";
  return { exact: { text: reason, known: false }, bounds: upper === null ? null : signedUsd(upper) };
}

// --- errors ----------------------------------------------------------------------------------------

const NOT_COMPARABLE = "not comparable: ";

/** The engine's fixed reason when the API refuses a pair (HTTP 422 "not comparable: ..."), else null. */
export function notComparableReason(error: ApiError): string | null {
  if (error.status !== 422 || error.detail === null || !error.detail.startsWith(NOT_COMPARABLE)) return null;
  return error.detail.slice(NOT_COMPARABLE.length);
}

// --- shape check ---------------------------------------------------------------------------------

const isObject = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);
const isCounts = (v: unknown) => isObject(v) && Object.values(v).every((n) => typeof n === "number");
const isSide = (v: unknown) =>
  isObject(v) && typeof v.run_id === "string" && typeof v.verdict === "string" && typeof v.trials === "number" &&
  isCounts(v.outcomes) && typeof v.critical_violations === "number" && (v.cost === null || isObject(v.cost));
const isAssertion = (v: unknown) =>
  isObject(v) && typeof v.assertion_id === "string" && isCounts(v.a) && isCounts(v.b) && typeof v.vacuous_a === "number" && typeof v.vacuous_b === "number";
const isCase = (v: unknown) =>
  isObject(v) && typeof v.case_id === "string" && typeof v.label === "string" && isCounts(v.outcomes_a) && isCounts(v.outcomes_b) &&
  typeof v.proven_failures_a === "number" && typeof v.proven_failures_b === "number" && typeof v.critical_a === "number" &&
  typeof v.critical_b === "number" && Array.isArray(v.assertions) && v.assertions.every(isAssertion);

/**
 * A comparison this page can display faithfully, or an "unexpected response" error. A partly missing comparison
 * is refused as a whole rather than shown with gaps that could read as zero.
 */
export function checkComparison(value: unknown): ComparisonView {
  const c = isObject(value) && isObject(value.comparison) ? value.comparison : null;
  const ok =
    c !== null && isObject(value) && isObject(value.cost_difference) && isSide(c.a) && isSide(c.b) &&
    Array.isArray(c.cases) && c.cases.every(isCase) && typeof c.regression_observed === "boolean" &&
    typeof c.caveat === "string" && Array.isArray(c.coverage_notes);
  if (!ok) throw new ApiError("invalid_response", "The API sent a comparison this app cannot read.", 200);
  return value as unknown as ComparisonView;
}
