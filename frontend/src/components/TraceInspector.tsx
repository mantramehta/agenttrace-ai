import { type KeyboardEvent, useMemo, useRef, useState } from "react";
import type { TrialTraces } from "../api/types";
import { formatDuration, formatUtcExact } from "../format";
import { buildRows, initialSpan, isUnfinished, type SpanRow, type Trace, visibleRows } from "../traceTree";
import { isPlainMetadata, RevealText } from "./Evidence";
import { SpanDetails } from "./SpanDetails";
import { SpanStatus } from "./SpanStatus";

export type TraceRole = "agent" | "judge";
const ROLES: TraceRole[] = ["agent", "judge"];
const ROLE_LABEL: Record<TraceRole, string> = { agent: "Agent trace", judge: "Judge trace" };

function plural(n: number, word: string) {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function KindTag({ kind }: { kind: string }) {
  return (
    <span className="mono inline-block w-[4.6rem] shrink-0 border border-line-strong px-1 text-center text-[10px] uppercase leading-4 tracking-wider text-muted">
      {kind}
    </span>
  );
}

function barClass(row: SpanRow, selected: boolean): string {
  if (row.bar?.open) return "bar-open";
  if (row.span.status === "error" || row.span.error) return "bg-error";
  return selected ? "bg-accent" : "bg-line-strong";
}

/**
 * The span tree: one row per span, depth-first in recorded order (see `buildRows`), with a timing bar placing
 * each span on the trace's timeline. Keyboard: Up/Down move, Home/End jump, Right expands or enters the first
 * child, Left collapses or goes to the parent. Selection follows focus, as in a file tree.
 */
function SpanTree({
  rows,
  label,
  selected,
  onSelect,
  collapsed,
  onToggle,
}: {
  rows: SpanRow[];
  label: string;
  selected: string | null;
  onSelect: (id: string) => void;
  collapsed: ReadonlySet<string>;
  onToggle: (id: string) => void;
}) {
  const visible = visibleRows(rows, collapsed);
  const items = useRef(new Map<string, HTMLLIElement>());
  const move = (id: string | undefined) => {
    if (!id) return;
    onSelect(id);
    items.current.get(id)?.focus();
  };

  const onKeyDown = (event: KeyboardEvent, row: SpanRow) => {
    const index = visible.indexOf(row);
    const id = row.span.span_id;
    const hasChildren = row.childIds.length > 0;
    switch (event.key) {
      case "ArrowDown":
        move(visible[index + 1]?.span.span_id);
        break;
      case "ArrowUp":
        move(visible[index - 1]?.span.span_id);
        break;
      case "Home":
        move(visible[0]?.span.span_id);
        break;
      case "End":
        move(visible[visible.length - 1]?.span.span_id);
        break;
      case "ArrowRight":
        if (hasChildren && collapsed.has(id)) onToggle(id);
        else if (hasChildren) move(row.childIds[0]);
        break;
      case "ArrowLeft":
        if (hasChildren && !collapsed.has(id)) onToggle(id);
        else if (row.parentId) move(row.parentId);
        break;
      case "Enter":
      case " ":
        onSelect(id);
        break;
      default:
        return;
    }
    event.preventDefault();
  };

  return (
    <ul role="tree" aria-label={label} className="border-line">
      {visible.map((row) => {
        const { span } = row;
        const id = span.span_id;
        const isSelected = id === selected;
        const hasChildren = row.childIds.length > 0;
        const open = !collapsed.has(id);
        const unfinished = isUnfinished(span);
        return (
          <li
            key={id}
            ref={(node) => {
              if (node) items.current.set(id, node);
              else items.current.delete(id);
            }}
            role="treeitem"
            aria-level={row.depth + 1}
            aria-selected={isSelected}
            aria-expanded={hasChildren ? open : undefined}
            aria-label={`${span.name}, ${span.kind}, ${span.status}, ${unfinished ? "never finished" : formatDuration(span.duration_ms)}`}
            data-span-id={id}
            data-status={span.status}
            tabIndex={isSelected || (selected === null && row === visible[0]) ? 0 : -1}
            onClick={() => onSelect(id)}
            onKeyDown={(event) => onKeyDown(event, row)}
            className={`flex cursor-pointer items-stretch border-b border-line outline-none transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent ${
              isSelected ? "bg-accent-soft shadow-[inset_3px_0_0_var(--accent)]" : "hover:bg-sunken"
            }`}
          >
            {Array.from({ length: row.depth }, (_, level) => (
              <span key={level} aria-hidden="true" className="ml-3 w-3 shrink-0 border-r border-line" />
            ))}
            <div className="min-w-0 flex-1 py-1.5 pl-2 pr-3">
              <div className="flex items-center gap-2">
                <span
                  aria-hidden="true"
                  onClick={(event) => {
                    if (!hasChildren) return;
                    event.stopPropagation();
                    onToggle(id);
                  }}
                  className={`mono w-3 shrink-0 text-center text-xs ${hasChildren ? "text-muted hover:text-accent" : "text-transparent"}`}
                >
                  {hasChildren ? (open ? "▾" : "▸") : "·"}
                </span>
                <KindTag kind={span.kind} />
                <span className="mono min-w-0 break-words text-sm sm:truncate" title={span.name}>
                  {span.name}
                </span>
                {row.orphan ? <span className="shrink-0 text-xs text-fail">parent missing</span> : null}
                {hasChildren && !open ? <span className="shrink-0 text-xs text-muted">+{plural(row.childIds.length, "child")}</span> : null}
                <span className="ml-auto flex shrink-0 items-center gap-2">
                  {span.status !== "ok" ? <SpanStatus status={span.status} /> : null}
                  <span className="mono w-[4.5rem] text-right text-xs text-muted">{unfinished ? "open" : formatDuration(span.duration_ms)}</span>
                </span>
              </div>
              <div aria-hidden="true" className="relative mt-1 ml-5 h-1.5 bg-sunken">
                {row.bar ? (
                  <span
                    className={`absolute inset-y-0 ${barClass(row, isSelected)}`}
                    style={{ left: `${(row.bar.start * 100).toFixed(3)}%`, width: `max(2px, ${(row.bar.width * 100).toFixed(3)}%)` }}
                  />
                ) : null}
              </div>
            </div>
          </li>
        );
      })}
    </ul>
  );
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="bg-surface px-3 py-2">
      <dt className="label">{label}</dt>
      <dd className="mono text-sm">{children}</dd>
    </div>
  );
}

function TraceSummary({ trace, rows }: { trace: Trace; rows: SpanRow[] }) {
  const errored = rows.filter((r) => r.span.status === "error" || r.span.error !== null).length;
  const unfinished = rows.filter((r) => isUnfinished(r.span)).length;
  const attributes = Object.entries(trace.attributes);
  // The same rule as for span attributes: free text is evidence, not metadata.
  const plain = attributes.filter(([, value]) => isPlainMetadata(value));
  const concealed = attributes.filter(([, value]) => !isPlainMetadata(value));
  return (
    <div className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <SpanStatus status={trace.status} />
        <span className="mono text-sm break-all">{trace.name}</span>
      </div>
      <dl className="grid grid-cols-2 gap-px border border-line bg-line md:grid-cols-4">
        <Stat label="Started (UTC)">{formatUtcExact(trace.start_time, false)}</Stat>
        <Stat label="Finished (UTC)">{trace.end_time ? formatUtcExact(trace.end_time, false) : <span className="text-muted">not recorded</span>}</Stat>
        <Stat label="Duration">{formatDuration(trace.duration_ms)}</Stat>
        <Stat label="Spans">
          {rows.length}
          <span className="text-xs text-muted">
            {" "}
            · {errored} with errors · {unfinished} unfinished
          </span>
        </Stat>
      </dl>
      {attributes.length > 0 ? (
        <p className="flex flex-wrap gap-1.5 text-xs">
          {plain.map(([key, value]) => (
            <span key={key} className="mono border border-line bg-sunken px-1.5 py-0.5">
              <span className="text-muted">{key}</span> {typeof value === "string" ? value : JSON.stringify(value)}
            </span>
          ))}
          {concealed.map(([key, value]) => (
            <span key={key} className="border border-line bg-sunken px-1.5 py-0.5">
              <span className="mono text-muted">{key}</span> <RevealText label="value" text={typeof value === "string" ? value : (JSON.stringify(value) ?? "")} />
            </span>
          ))}
        </p>
      ) : null}
      {trace.error ? (
        <div role="alert" className="alert">
          <p className="alert-code mb-1">ERROR RECORDED ON THIS TRACE</p>
          <p className="mono text-sm font-semibold break-all">{typeof trace.error.type === "string" ? trace.error.type : "unknown type"}</p>
          {typeof trace.error.message === "string" && trace.error.message !== "" ? (
            <div className="mt-2">
              <RevealText label="error message" text={trace.error.message} />
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function TraceView({ trace, role }: { trace: Trace; role: TraceRole }) {
  const rows = useMemo(() => buildRows(trace), [trace]);
  const [selected, setSelected] = useState(() => initialSpan(rows));
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(() => new Set());
  const row = rows.find((r) => r.span.span_id === selected) ?? null;

  const toggle = (id: string) => {
    const next = new Set(collapsed);
    if (next.has(id)) next.delete(id);
    else {
      next.add(id);
      // Collapsing the branch that holds the selection moves the selection to the collapsed span.
      const byId = new Map(rows.map((r) => [r.span.span_id, r]));
      for (let at = selected ? byId.get(selected)?.parentId : null; at; at = byId.get(at)?.parentId) {
        if (at === id) setSelected(id);
      }
    }
    setCollapsed(next);
  };

  return (
    <>
      <TraceSummary trace={trace} rows={rows} />
      {rows.length === 0 ? (
        <p className="border-t border-line px-4 py-6 text-sm text-muted">This trace recorded no spans.</p>
      ) : (
        <div className="grid border-t border-line xl:grid-cols-2">
          <div className="min-w-0 xl:border-r xl:border-line">
            <p className="label border-b border-line bg-sunken px-3 py-1.5">
              Spans in recorded order · bars show time on the trace&apos;s timeline
            </p>
            <SpanTree rows={rows} label={`Spans of the ${ROLE_LABEL[role].toLowerCase()}`} selected={selected} onSelect={setSelected} collapsed={collapsed} onToggle={toggle} />
          </div>
          <div className="min-w-0 border-t border-line xl:sticky xl:top-4 xl:max-h-[calc(100vh-2rem)] xl:self-start xl:overflow-y-auto xl:border-t-0">
            {row ? <SpanDetails key={row.span.span_id} row={row} rows={rows} onSelect={setSelected} /> : <p className="px-4 py-6 text-sm text-muted">Select a span to inspect it.</p>}
          </div>
        </div>
      )}
    </>
  );
}

const MISSING: Record<TraceRole, string> = {
  agent: "No agent trace is stored for this trial.",
  judge: "No judge trace is stored for this trial. A judge trace exists only when a judge request was made.",
};

/** The trial's recorded traces, agent and judge kept apart, one at a time. */
export function TraceInspector({ traces, role, onRole }: { traces: TrialTraces; role: TraceRole; onRole: (role: TraceRole) => void }) {
  const tabs = useRef(new Map<TraceRole, HTMLButtonElement>());
  const trace = traces[role];

  const onKeyDown = (event: KeyboardEvent) => {
    const index = ROLES.indexOf(role);
    const next =
      event.key === "ArrowRight" ? ROLES[(index + 1) % ROLES.length]
      : event.key === "ArrowLeft" ? ROLES[(index + ROLES.length - 1) % ROLES.length]
      : event.key === "Home" ? ROLES[0]
      : event.key === "End" ? ROLES[ROLES.length - 1]
      : undefined;
    if (!next) return;
    event.preventDefault();
    onRole(next);
    tabs.current.get(next)?.focus();
  };

  return (
    <div>
      <div role="tablist" aria-label="Recorded traces" className="flex flex-wrap border-b border-line" onKeyDown={onKeyDown}>
        {ROLES.map((r) => {
          const t = traces[r];
          const active = r === role;
          return (
            <button
              key={r}
              ref={(node) => {
                if (node) tabs.current.set(r, node);
              }}
              type="button"
              role="tab"
              id={`trace-tab-${r}`}
              aria-controls="trace-panel"
              aria-selected={active}
              tabIndex={active ? 0 : -1}
              onClick={() => onRole(r)}
              className={`-mb-px flex items-baseline gap-2 border-b-2 px-4 py-2 text-sm font-semibold transition-colors ${
                active ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"
              }`}
            >
              {ROLE_LABEL[r]}
              <span className="mono text-xs font-normal text-muted">{t ? plural(t.spans.length, "span") : "not recorded"}</span>
            </button>
          );
        })}
      </div>
      <div role="tabpanel" id="trace-panel" aria-labelledby={`trace-tab-${role}`}>
        {trace ? <TraceView key={trace.trace_id} trace={trace} role={role} /> : <p className="px-4 py-6 text-sm text-muted">{MISSING[role]}</p>}
      </div>
    </div>
  );
}
