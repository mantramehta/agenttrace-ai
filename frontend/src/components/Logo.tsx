/**
 * The AgentTrace mark: a trace waterfall. Three span bars start at staggered offsets, the middle
 * (longest) one is the highlighted critical path, and a dashed cursor marks "now". It is drawn
 * with the theme's own colours, so it follows light and dark.
 */
export function LogoMark({ className = "size-9 sm:size-10" }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 32 32" className={className}>
      <rect x="1.5" y="1.5" width="29" height="29" fill="var(--surface)" stroke="var(--line-strong)" />
      <rect x="7" y="8" width="9" height="3.4" fill="var(--ink)" />
      <rect x="11" y="14.3" width="14" height="3.4" fill="var(--accent)" />
      <rect x="9" y="20.6" width="8" height="3.4" fill="var(--ink)" />
      <path d="M21 5v22" stroke="var(--accent)" strokeWidth="1" strokeDasharray="2 2" />
    </svg>
  );
}

export function Wordmark() {
  return (
    <span className="flex items-baseline gap-2 font-mono leading-none">
      <span className="text-[13px] font-bold uppercase tracking-[0.12em] sm:text-[15px] sm:tracking-[0.16em]">AgentTrace</span>
      <span aria-hidden="true" className="hidden border border-line-strong px-1 py-px text-[9px] font-semibold tracking-widest text-muted sm:inline">
        AI
      </span>
      <span className="sr-only">AI</span>
    </span>
  );
}
