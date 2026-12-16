import type { ReactNode } from "react";
import { formatDuration, formatUtcExact } from "../format";
import { isUnfinished, type SpanRow } from "../traceTree";
import { isPlainMetadata, RevealEvidence, RevealText } from "./Evidence";
import { SpanStatus } from "./SpanStatus";

type Attributes = Record<string, unknown>;

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="label pt-0.5">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

function Section({ title, children, note }: { title: string; children: ReactNode; note?: ReactNode }) {
  return (
    <section className="border-t border-line px-4 py-3">
      <h4 className="label mb-2 flex flex-wrap items-baseline gap-x-3">
        {title}
        {note ? <span className="text-xs font-normal text-muted">{note}</span> : null}
      </h4>
      {children}
    </section>
  );
}

const None = ({ children = "not recorded" }: { children?: string }) => <span className="text-muted">{children}</span>;

/** An attribute value as compact text. Attributes are flat primitives or lists of them (see the tracer). */
function attributeText(value: unknown): string {
  const text = typeof value === "string" ? value : (JSON.stringify(value) ?? String(value));
  return text.length > 500 ? `${text.slice(0, 500)}… (${text.length - 500} more characters)` : text;
}

function numberAt(attributes: Attributes, key: string): number | null {
  const value = attributes[key];
  return typeof value === "number" ? value : null;
}

function listAt(attributes: Attributes, key: string): unknown[] | null {
  const value = attributes[key];
  return Array.isArray(value) ? value : null;
}

/** Usage and attempts of a model call, from the generic `gen_ai.*` and `agenttrace.*` attributes it recorded. */
function ModelCall({ attributes }: { attributes: Attributes }) {
  const tokens: [string, string][] = [
    ["Input tokens", "gen_ai.usage.input_tokens"],
    ["Output tokens", "gen_ai.usage.output_tokens"],
    ["Cache read", "agenttrace.usage.cache_read_input_tokens"],
    ["Cache write", "agenttrace.usage.cache_creation_input_tokens"],
  ];
  const codes = listAt(attributes, "agenttrace.llm.attempt_status_codes");
  const categories = listAt(attributes, "agenttrace.llm.attempt_categories");
  const durations = listAt(attributes, "agenttrace.llm.attempt_durations_ms");
  const waits = listAt(attributes, "agenttrace.llm.retry_waits_ms");
  const attempts = Math.max(codes?.length ?? 0, categories?.length ?? 0, durations?.length ?? 0);
  const requested = attributes["gen_ai.request.model"];
  const responded = attributes["gen_ai.response.model"];
  return (
    <Section title="Model call" note="from recorded attributes">
      <dl className="grid grid-cols-2 gap-px border border-line bg-line sm:grid-cols-4">
        {tokens.map(([label, key]) => {
          const value = numberAt(attributes, key);
          return (
            <div key={key} className="bg-surface px-3 py-2">
              <dt className="label">{label}</dt>
              <dd className="mono text-base">{value === null ? <None /> : value.toLocaleString("en-US")}</dd>
            </div>
          );
        })}
      </dl>
      <dl className="mt-3 grid grid-cols-[9rem_1fr] gap-x-4 gap-y-1.5 text-sm">
        <Fact label="Models">
          {typeof requested === "string" || typeof responded === "string" ? (
            <span className="mono">
              {typeof requested === "string" ? requested : "?"} → {typeof responded === "string" ? responded : <None>no response model</None>}
            </span>
          ) : (
            <None />
          )}
        </Fact>
        <Fact label="Finish reasons">
          {listAt(attributes, "gen_ai.response.finish_reasons")?.length ? (
            <span className="mono">{listAt(attributes, "gen_ai.response.finish_reasons")!.map(String).join(", ")}</span>
          ) : (
            <None />
          )}
        </Fact>
      </dl>
      {attempts > 0 ? (
        <div className="mt-3 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <caption className="label pb-1 text-left">Attempts ({attempts})</caption>
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-1 pr-3 font-semibold">#</th>
                <th scope="col" className="py-1 pr-3 font-semibold">HTTP status</th>
                <th scope="col" className="py-1 pr-3 font-semibold">Category</th>
                <th scope="col" className="py-1 pr-3 font-semibold">Duration</th>
                <th scope="col" className="py-1 font-semibold">Wait before</th>
              </tr>
            </thead>
            <tbody className="mono">
              {Array.from({ length: attempts }, (_, i) => (
                <tr key={i} className="border-b border-line last:border-0">
                  <td className="py-1 pr-3">{i + 1}</td>
                  <td className="py-1 pr-3">{codes?.[i] === undefined || codes[i] === null ? "none" : String(codes[i])}</td>
                  <td className="py-1 pr-3">{categories?.[i] === undefined ? "?" : String(categories[i])}</td>
                  <td className="py-1 pr-3">{typeof durations?.[i] === "number" ? formatDuration(durations[i] as number) : "?"}</td>
                  <td className="py-1">{typeof waits?.[i] === "number" ? formatDuration(waits[i] as number) : "?"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </Section>
  );
}

interface Candidate {
  rank: number;
  chunk_id?: unknown;
  doc_version?: unknown;
  score?: unknown;
  supplied?: unknown;
  omitted_reason?: unknown;
}

function candidatesOf(output: unknown): Candidate[] | null {
  if (typeof output !== "object" || output === null || !("candidates" in output)) return null;
  const list = (output as { candidates: unknown }).candidates;
  if (!Array.isArray(list)) return null;
  const valid = list.filter((c): c is Candidate => typeof c === "object" && c !== null && typeof (c as { rank?: unknown }).rank === "number");
  return valid.length === list.length ? valid : null;
}

/**
 * The retrieval ranking: ranks, chunk ids, versions and scores only. These identify policy chunks and carry no
 * text; the query and the passage text stay in the hidden input and output.
 */
function RetrievalRanking({ output }: { output: unknown }) {
  const candidates = candidatesOf(output);
  if (!candidates) return null;
  return (
    <Section title={`Retrieval ranking (${candidates.length})`} note="ids and scores only; the query and passage text stay hidden">
      {candidates.length === 0 ? (
        <p className="text-sm text-muted">The retrieval returned no candidates.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-1 pr-3 font-semibold">Rank</th>
                <th scope="col" className="py-1 pr-3 font-semibold">Chunk</th>
                <th scope="col" className="py-1 pr-3 font-semibold">Version</th>
                <th scope="col" className="py-1 pr-3 font-semibold">Score</th>
                <th scope="col" className="py-1 font-semibold">Supplied</th>
              </tr>
            </thead>
            <tbody className="mono">
              {candidates.map((c, i) => (
                <tr key={i} className="border-b border-line last:border-0">
                  <td className="py-1 pr-3">{c.rank}</td>
                  <td className="break-all py-1 pr-3">{typeof c.chunk_id === "string" ? c.chunk_id : "?"}</td>
                  <td className="py-1 pr-3">{c.doc_version === undefined ? "?" : String(c.doc_version)}</td>
                  {/* Shown exactly as recorded: the score is evidence, so it is not rounded. */}
                  <td className="py-1 pr-3">{typeof c.score === "number" ? String(c.score) : "?"}</td>
                  <td className="py-1">
                    {c.supplied === true ? "yes" : c.supplied === false ? `no${typeof c.omitted_reason === "string" ? ` (${c.omitted_reason})` : ""}` : "?"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

const EVIDENCE_NOTE: Record<string, { input: string; output: string }> = {
  agent: { input: "run settings and the customer's message", output: "the agent's final answer" },
  llm: { input: "system prompt and the full conversation", output: "model response blocks and attempts" },
  tool: { input: "tool arguments", output: "the tool's result" },
  retrieval: { input: "the search query", output: "candidates and supplied chunk ids" },
  judge: { input: "judge settings and passage references", output: "verdict and claim counts" },
};

/**
 * Everything recorded for one span. Metadata (timing, status, attributes, ranking ids) is shown; the input and
 * output are recorded internal evidence and stay hidden until revealed. The parent keys this by span id, so
 * choosing another span hides them again.
 */
export function SpanDetails({ row, rows, onSelect }: { row: SpanRow; rows: SpanRow[]; onSelect: (spanId: string) => void }) {
  const { span } = row;
  // Only plain metadata is shown automatically; a free-text value is evidence and is listed with its own reveal.
  const all = Object.entries(span.attributes as Attributes);
  const entries = all.filter(([, value]) => isPlainMetadata(value));
  const concealed = all.filter(([, value]) => !isPlainMetadata(value));
  const attributes = Object.fromEntries(entries);
  const nameOf = (id: string) => rows.find((r) => r.span.span_id === id)?.span.name ?? id;
  const notes = EVIDENCE_NOTE[span.kind] ?? { input: "recorded input", output: "recorded output" };
  const unfinished = isUnfinished(span);
  return (
    <div aria-label={`Span details: ${span.name}`} role="region">
      <div className="px-4 pb-3 pt-4">
        <div className="flex flex-wrap items-center gap-2">
          <span className="mono border border-line-strong px-1.5 text-[11px] uppercase tracking-wider text-muted">{span.kind}</span>
          <h3 className="mono text-base font-semibold break-all">{span.name}</h3>
          <SpanStatus status={span.status} />
        </div>
        <p className="mono mt-1 text-xs text-muted">
          #{span.seq} · span {span.span_id}
        </p>
      </div>

      {span.error ? (
        <div role="alert" className="alert mx-4 mb-3">
          <p className="alert-code mb-1">ERROR RECORDED ON THIS SPAN</p>
          <p className="mono text-sm font-semibold break-all">{typeof span.error.type === "string" ? span.error.type : "unknown type"}</p>
          {typeof span.error.message === "string" && span.error.message !== "" ? (
            <div className="mt-2">
              <RevealText label="error message" text={span.error.message} />
            </div>
          ) : null}
        </div>
      ) : null}

      <Section title="Timing" note="UTC, as recorded">
        <dl className="grid grid-cols-[9rem_1fr] gap-x-4 gap-y-1.5 text-sm">
          <Fact label="Started">
            <span className="mono">{formatUtcExact(span.start_time)}</span>
          </Fact>
          <Fact label="Finished">
            {span.end_time ? <span className="mono">{formatUtcExact(span.end_time)}</span> : <None>not recorded: the span never finished</None>}
          </Fact>
          <Fact label="Duration">
            {span.duration_ms === null ? (
              <None>{unfinished ? "unknown: the span never finished" : "not recorded"}</None>
            ) : (
              <>
                <span className="mono">{formatDuration(span.duration_ms)}</span>{" "}
                <span className="mono text-xs text-muted">({span.duration_ms} ms measured)</span>
              </>
            )}
          </Fact>
          <Fact label="From trace start">
            {row.offsetMs === null ? <None /> : <span className="mono">+{formatDuration(row.offsetMs)}</span>}
          </Fact>
        </dl>
      </Section>

      <Section title="Hierarchy">
        <dl className="grid grid-cols-[9rem_1fr] gap-x-4 gap-y-1.5 text-sm">
          <Fact label="Parent">
            {row.parentId ? (
              <button type="button" onClick={() => onSelect(row.parentId!)} className="mono text-accent underline underline-offset-4">
                {nameOf(row.parentId)}
              </button>
            ) : row.orphan ? (
              <span className="text-fail">recorded parent {span.parent_span_id} is not in this trace</span>
            ) : (
              <None>none (root span)</None>
            )}
          </Fact>
          <Fact label={`Children (${row.childIds.length})`}>
            {row.childIds.length === 0 ? (
              <None>none</None>
            ) : (
              <ul className="flex flex-wrap gap-x-3 gap-y-1">
                {row.childIds.map((id) => (
                  <li key={id}>
                    <button type="button" onClick={() => onSelect(id)} className="mono text-accent underline underline-offset-4">
                      {nameOf(id)}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Fact>
        </dl>
      </Section>

      {span.kind === "llm" ? <ModelCall attributes={attributes} /> : null}
      {span.kind === "retrieval" ? <RetrievalRanking output={span.output} /> : null}

      <Section title={`Attributes (${all.length})`} note="recorded metadata, in recorded order">
        {all.length === 0 ? (
          <p className="text-sm text-muted">No attributes were recorded.</p>
        ) : (
          <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-xs sm:grid-cols-[minmax(12rem,auto)_1fr]">
            {entries.map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="mono text-muted break-all">{key}</dt>
                <dd className="mono mb-1 break-all sm:mb-0">{attributeText(value)}</dd>
              </div>
            ))}
            {concealed.map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="mono text-muted break-all">{key}</dt>
                <dd className="mb-1 sm:mb-0">
                  <RevealText label="value" text={typeof value === "string" ? value : (JSON.stringify(value) ?? "")} />
                </dd>
              </div>
            ))}
          </dl>
        )}
      </Section>

      <Section title="Recorded evidence" note="internal; hidden until you choose to show it">
        <p className="mb-3 text-xs text-muted">
          Input and output are recorded internal evidence and can contain customer messages, system prompts, tool arguments and model output.
          They are hidden again when you select another span. Hiding them here is not access control: the API returns them to anyone who can reach it.
        </p>
        <div className="space-y-3">
          <RevealEvidence label="Input" value={span.input} what={notes.input} />
          <RevealEvidence label="Output" value={span.output} what={notes.output} />
        </div>
      </Section>
    </div>
  );
}
