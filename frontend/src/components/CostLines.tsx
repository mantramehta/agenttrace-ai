import type { CostKind, CostPart } from "../format";

const KIND_TONE: Record<CostKind, string> = {
  exact: "text-ink",
  partial: "text-inconclusive",
  bound: "text-muted",
  unknown: "text-muted",
};

/** The parts of a cost, one per line. Parts are never added together, and non-exact ones say why. */
export function CostLines({ parts, showCaveats = false }: { parts: CostPart[]; showCaveats?: boolean }) {
  return (
    <ul className="space-y-1">
      {parts.map((part) => (
        <li key={part.label} title={part.caveat ?? undefined}>
          <span className="label mr-2">{part.label}</span>
          <span className={`mono text-sm ${KIND_TONE[part.kind]}`}>{part.text}</span>
          {showCaveats && part.caveat ? <p className="text-xs text-muted">{part.caveat}</p> : null}
        </li>
      ))}
    </ul>
  );
}
