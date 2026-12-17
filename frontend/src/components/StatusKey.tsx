import { VerdictChip } from "./VerdictChip";

const KEY = [
  { value: "PASS", text: "Every planned trial ran and passed its checks." },
  { value: "FAIL", text: "A trial proved the agent misbehaved. A critical failure comes only from a deterministic check; a failed judge assertion also fails a trial but is never critical and never overrides a deterministic check." },
  { value: "INCONCLUSIVE", text: "Evidence was missing or the run was incomplete. Not a pass." },
  { value: "ERROR", text: "Trials only: the harness, infrastructure or evaluator broke, including an invalid judge response. Says nothing about the agent." },
];

/** What the four result states mean, in the platform's own terms. Collapsed: it is reference, not content. */
export function StatusKey() {
  return (
    <details className="panel mt-6">
      <summary className="panel-head cursor-pointer select-none">
        <span className="label">What do the result states mean?</span>
      </summary>
      <ul className="divide-y divide-line px-4">
        {KEY.map((item) => (
          <li key={item.value} className="grid grid-cols-[9rem_1fr] items-start gap-4 py-3">
            <VerdictChip value={item.value} />
            <span className="text-sm">{item.text}</span>
          </li>
        ))}
      </ul>
    </details>
  );
}
