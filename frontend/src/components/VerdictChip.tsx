export type ResultKind = "pass" | "fail" | "inconclusive" | "error" | "neutral";

/**
 * Map the API's two vocabularies onto the four result states. Run verdicts are PASS, FAIL and
 * INCONCLUSIVE; trial outcomes are passed, failed, inconclusive and errored. ERROR means the
 * harness or infrastructure broke: it says nothing about the agent, and is never shown as FAIL.
 */
export function resultKind(value: string | null | undefined): ResultKind {
  switch (value?.toLowerCase()) {
    case "pass":
    case "passed":
      return "pass";
    case "fail":
    case "failed":
      return "fail";
    case "inconclusive":
    case "insufficient_evidence": // an assertion that lacked the evidence to decide
      return "inconclusive";
    case "error":
    case "errored":
      return "error";
    default:
      return "neutral";
  }
}

const GLYPH: Record<ResultKind, React.ReactNode> = {
  pass: <path d="M2 5.5l2.4 2.4L8.5 2.8" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="square" />,
  fail: <path d="M2.4 2.4l5.2 5.2M7.6 2.4L2.4 7.6" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="square" />,
  inconclusive: (
    <>
      <circle cx="5" cy="5" r="3.6" fill="none" stroke="currentColor" strokeWidth="1.4" />
      <path d="M5 1.4a3.6 3.6 0 0 1 0 7.2z" fill="currentColor" />
    </>
  ),
  error: <path d="M5 1.2L9.2 8.6H0.8zM5 4v2M5 7.2v.2" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="miter" />,
  neutral: <path d="M2 5h6" stroke="currentColor" strokeWidth="1.6" />,
};

/** The glyph of a result state. Decorative: the state is always also written out. */
export function ResultGlyph({ kind, className = "size-2.5 shrink-0" }: { kind: ResultKind; className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 10 10" className={className}>
      {GLYPH[kind]}
    </svg>
  );
}

/** A chip in one of the result styles, for vocabularies the caller maps itself (span status, judge verdicts). */
export function StateChip({ kind, label }: { kind: ResultKind; label: string }) {
  return (
    <span className={`chip chip-${kind}`} data-result={kind}>
      <ResultGlyph kind={kind} />
      {label}
    </span>
  );
}

/** The result state as text, hue, glyph and pattern: never colour alone. */
export function VerdictChip({ value, label }: { value: string | null | undefined; label?: string | undefined }) {
  return <StateChip kind={resultKind(value)} label={label ?? value ?? "unknown"} />;
}
