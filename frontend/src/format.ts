import type { RunSummary } from "./api/types";

const pad = (n: number, width = 2) => String(n).padStart(width, "0");

/**
 * An ISO timestamp as UTC text ("2026-12-14 12:09 UTC"). Unparseable input is shown as is. Table cells
 * pass `zone: false` because their column header already says (UTC); everywhere else it is labelled.
 */
export function formatUtc(iso: string, withSeconds = false, zone = true): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const day = `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
  const time = `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}${withSeconds ? `:${pad(date.getUTCSeconds())}` : ""}`;
  return zone ? `${day} ${time} UTC` : `${day} ${time}`;
}

/**
 * How one cost is known. The backend's meaning is preserved and never blurred:
 *  - `exact`: every request was priced, so this is the actual spend;
 *  - `partial`: some requests were not priced; the known part is a floor and the upper bound is the
 *    most it can have been ("at least X, at most Y"), never "X was spent";
 *  - `bound`: only an upper bound exists (embeddings are estimated from text size, not measured);
 *  - `unknown`: no cost record was stored.
 */
export type CostKind = "exact" | "partial" | "bound" | "unknown";

export interface CostPart {
  label: string;
  /** Exact text built from the API's decimal strings. Amounts are never added, rounded or converted. */
  text: string;
  kind: CostKind;
  /** A plain-language caveat shown beside non-exact amounts. */
  caveat: string | null;
}

type RunCostFields = RunSummary["cost"];

function lines(label: string, known: string | null, upper: string | null, complete: boolean | null): CostPart | null {
  if (known === null && upper === null) return null;
  if (known !== null && complete === true) return { label, text: `$${known}`, kind: "exact", caveat: null };
  if (known !== null && upper !== null) {
    return {
      label,
      text: `at least $${known}, at most $${upper}`,
      kind: "partial",
      caveat: "Some requests have no recorded price, so the actual spend is not known exactly.",
    };
  }
  return {
    label,
    text: known !== null ? `at least $${known}` : `at most $${upper}`,
    kind: "partial",
    caveat: "The recorded cost is incomplete.",
  };
}

/**
 * The cost parts to show for a run: agent (always, "not recorded" if absent), judge (only when a cost
 * record exists) and embeddings (an upper bound only). Parts are listed, never summed.
 */
export function describeCost(cost: RunCostFields): CostPart[] {
  const parts: CostPart[] = [
    lines("Agent", cost.agent_known_usd, cost.agent_upper_bound_usd, cost.agent_complete) ?? {
      label: "Agent",
      text: "not recorded",
      kind: "unknown",
      caveat: null,
    },
  ];
  const judge = lines("Judge", cost.judge_known_usd, cost.judge_upper_bound_usd, cost.judge_complete);
  if (judge) parts.push(judge);
  if (cost.embedding_upper_bound_usd !== null) {
    parts.push({
      label: "Embeddings",
      text: `at most $${cost.embedding_upper_bound_usd}`,
      kind: "bound",
      caveat: "An upper bound estimated from text size, not a measured cost.",
    });
  }
  return parts;
}

/** One trial's agent cost. `null` is unknown (a request had no recorded price); "0" is a known zero. */
export function describeTrialCost(usd: string | null): string {
  return usd === null ? "unknown" : `$${usd}`;
}
