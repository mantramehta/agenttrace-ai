import { ResultGlyph, type ResultKind } from "./VerdictChip";

interface Counts {
  passed: number;
  failed: number;
  inconclusive: number;
  errored: number;
}

const ROWS: { key: keyof Counts; kind: ResultKind; tone: string }[] = [
  { key: "passed", kind: "pass", tone: "text-pass" },
  { key: "failed", kind: "fail", tone: "text-fail" },
  { key: "inconclusive", kind: "inconclusive", tone: "text-inconclusive" },
  { key: "errored", kind: "error", tone: "text-error" },
];

/** Trial outcomes as counts, glyph + number + word for screen readers. Zero counts are left out. */
export function OutcomeCounts({ counts }: { counts: Counts }) {
  const shown = ROWS.filter((row) => counts[row.key] > 0);
  if (shown.length === 0) return <span className="text-muted">none</span>;
  return (
    <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
      {shown.map((row) => (
        <span key={row.key} className={`inline-flex items-center gap-1 ${row.tone}`}>
          <ResultGlyph kind={row.kind} className="size-3 shrink-0" />
          <span className="mono text-sm font-semibold">{counts[row.key]}</span>
          <span className="sr-only">{row.key}</span>
        </span>
      ))}
    </span>
  );
}
