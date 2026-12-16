import { useState } from "react";
import type { TrialAssertions } from "../api/types";
import { VerdictChip } from "./VerdictChip";

type Assertion = TrialAssertions["assertions"][number];

const MAX_VALUE_CHARS = 4000;

/** Pretty JSON for display, clipped so one huge value cannot flood the page. */
function showValue(value: unknown): string {
  const text = JSON.stringify(value, null, 2) ?? "null";
  return text.length > MAX_VALUE_CHARS ? `${text.slice(0, MAX_VALUE_CHARS)}\n… (clipped: ${text.length - MAX_VALUE_CHARS} more characters)` : text;
}

function isReference(value: unknown): value is { kind: string; id: string } {
  return typeof value === "object" && value !== null && typeof (value as { kind?: unknown }).kind === "string" && typeof (value as { id?: unknown }).id === "string";
}

const OUTCOME_LABEL: Record<string, string> = { insufficient_evidence: "Insufficient evidence" };

/**
 * Expected and actual values, closed by default. They are not even put in the page until the user opens
 * them: they come from the stored evidence and can contain details of the evaluated case.
 */
function Values({ expected, actual }: { expected: unknown; actual: unknown }) {
  const [open, setOpen] = useState(false);
  return (
    <details className="mt-1" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm text-accent underline-offset-4 hover:underline">Expected and actual values</summary>
      {open ? (
        <>
          <p className="mt-2 text-xs text-muted">Recorded evaluation values, shown because you opened them.</p>
          <div className="mt-2 grid gap-3 lg:grid-cols-2">
            <div>
              <p className="label mb-1">Expected</p>
              <pre className="mono max-h-72 overflow-auto whitespace-pre-wrap break-words border border-line bg-sunken p-2 text-xs">{showValue(expected)}</pre>
            </div>
            <div>
              <p className="label mb-1">Actual</p>
              <pre className="mono max-h-72 overflow-auto whitespace-pre-wrap break-words border border-line bg-sunken p-2 text-xs">{showValue(actual)}</pre>
            </div>
          </div>
        </>
      ) : null}
    </details>
  );
}

function rowEmphasis(item: Assertion): string {
  if (item.outcome === "failed" && item.critical) return "bg-fail-bg shadow-[inset_4px_0_0_var(--fail)]";
  if (item.outcome === "failed") return "shadow-[inset_4px_0_0_var(--fail)]";
  if (item.outcome === "error") return "shadow-[inset_4px_0_0_var(--error)]";
  if (item.outcome === "insufficient_evidence") return "shadow-[inset_4px_0_0_var(--inconclusive)]";
  return "";
}

/**
 * The trial's assertions in the order the evaluator recorded them (never re-sorted). Failed and critical
 * ones stand out, and the expected and actual values stay closed until asked for: they come from the stored
 * evidence and can contain details of the evaluated case.
 */
export function AssertionList({ assertions }: { assertions: Assertion[] }) {
  if (assertions.length === 0) {
    return <p className="px-4 py-4 text-sm text-muted">This trial has no assertion results (it was not evaluated).</p>;
  }
  return (
    <ol className="divide-y divide-line">
      {assertions.map((item) => (
        <li
          key={item.assertion_id}
          id={`assertion-${item.position + 1}`}
          data-outcome={item.outcome}
          data-critical={item.critical}
          className={`scroll-mt-6 px-4 py-2.5 target:outline target:outline-2 target:-outline-offset-2 target:outline-accent ${rowEmphasis(item)}`}
        >
          <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
            <span className="mono w-6 pt-0.5 text-right text-xs text-muted" aria-label={`Position ${item.position + 1}`}>
              {item.position + 1}
            </span>
            <div className="flex min-w-[14rem] flex-1 flex-col gap-1">
              <div className="flex flex-wrap items-center gap-2">
                <VerdictChip value={item.outcome} label={OUTCOME_LABEL[item.outcome]} />
                {item.critical ? <span className="chip chip-neutral">Critical check</span> : null}
                <span className="mono text-sm font-semibold">{item.assertion_id}</span>
                <span className="mono text-xs text-muted">{item.kind}</span>
              </div>
              <p className="max-w-4xl text-sm">{item.explanation}</p>
              {item.evidence.length > 0 ? (
                <p className="flex flex-wrap items-center gap-1.5 text-xs">
                  <span className="label">Evidence</span>
                  {item.evidence.map((ref, index) => (
                    <span key={index} className="mono border border-line-strong bg-sunken px-1.5 py-0.5">
                      {isReference(ref) ? `${ref.kind} · ${ref.id}` : showValue(ref)}
                    </span>
                  ))}
                </p>
              ) : null}
              <Values expected={item.expected} actual={item.actual} />
            </div>
          </div>
        </li>
      ))}
    </ol>
  );
}

/**
 * Everything that did not pass, with a link to its row. The full list stays in the evaluator's order, so a
 * failure at position 15 would otherwise be found only by scrolling past every passed assertion.
 */
export function NotPassing({ assertions }: { assertions: Assertion[] }) {
  const flagged = assertions.filter((item) => item.outcome !== "passed");
  if (flagged.length === 0) return null;
  return (
    <ul className="divide-y divide-line" aria-label="Assertions that did not pass">
      {flagged.map((item) => (
        <li key={item.assertion_id} data-outcome={item.outcome} data-critical={item.critical} className={`flex flex-wrap items-start gap-x-4 gap-y-1 px-4 py-3 ${rowEmphasis(item)}`}>
          <div className="flex min-w-[14rem] flex-1 flex-col gap-1">
            <div className="flex flex-wrap items-center gap-2">
              <VerdictChip value={item.outcome} label={OUTCOME_LABEL[item.outcome]} />
              {item.critical ? <span className="chip chip-neutral">Critical check</span> : null}
              <span className="mono text-sm font-semibold">{item.assertion_id}</span>
            </div>
            <p className="max-w-4xl text-sm">{item.explanation}</p>
          </div>
          <a href={`#assertion-${item.position + 1}`} className="text-sm text-accent underline underline-offset-4">
            Go to assertion {item.position + 1}
          </a>
        </li>
      ))}
    </ul>
  );
}
