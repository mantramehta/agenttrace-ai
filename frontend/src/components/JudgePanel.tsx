import { type ReactNode, useState } from "react";
import type { TrialJudge } from "../api/types";
import { type ResultKind, StateChip, VerdictChip } from "./VerdictChip";

type JudgeResult = TrialJudge["results"][number];

/** Shown with every judge result, word for word. */
export const JUDGE_SCOPE =
  "The judge evaluates selected policy claims. It does not verify every statement or override deterministic safety checks.";

// The judge's own vocabularies (see agenttrace.evaluation.judge). Styles only: the text is always the recorded value.
const STATUS_KIND: Record<string, ResultKind> = {
  assessed: "neutral",
  not_assessed: "inconclusive",
  invalid_response: "error",
  judge_error: "error",
};
const VERDICT_KIND: Record<string, ResultKind> = {
  supported: "pass",
  no_assessable_claims: "neutral",
  uncertain: "inconclusive",
  unsupported: "fail",
  contradicted: "fail",
};
/** Most severe first, the order the judge's verdict is defined by. */
const CLASSIFICATIONS = ["contradicted", "unsupported", "uncertain", "supported"];

const words = (value: string) => value.replaceAll("_", " ");

interface Claim {
  claim: string | null;
  classification: string | null;
  citationIds: string[];
  explanation: string | null;
}
interface Passage {
  citationId: string;
  docVersion: number | null;
  contentSha256: string | null;
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}
const str = (value: unknown) => (typeof value === "string" ? value : null);

/** Read a stored claim defensively: claims are typed as JSON by the API, so a malformed one is shown as such. */
function readClaim(value: unknown): Claim | null {
  const r = record(value);
  if (!r) return null;
  const ids = Array.isArray(r.citation_ids) ? r.citation_ids.filter((id): id is string => typeof id === "string") : [];
  return { claim: str(r.claim), classification: str(r.classification), citationIds: ids, explanation: str(r.explanation) };
}

function readPassage(value: unknown): Passage | null {
  const r = record(value);
  const id = r ? str(r.citation_id) : null;
  if (!r || id === null) return null;
  return { citationId: id, docVersion: typeof r.doc_version === "number" ? r.doc_version : null, contentSha256: str(r.content_sha256) };
}

function Fact({ label, children }: { label: string; children: ReactNode }) {
  return (
    <>
      <dt className="label pt-0.5">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}
const None = ({ children = "not recorded" }: { children?: string }) => <span className="text-muted">{children}</span>;

function CitationTag({ id }: { id: string }) {
  return <span className="mono border border-line-strong bg-sunken px-1.5 py-0.5 text-xs break-all">{id}</span>;
}

function Claims({ claims }: { claims: unknown[] }) {
  // Claims are quoted from the agent's answer, so their text is recorded internal evidence: hidden until revealed.
  const [reveal, setReveal] = useState(false);
  const parsed = claims.map(readClaim);
  const counts = new Map<string, number>();
  for (const c of parsed) if (c?.classification) counts.set(c.classification, (counts.get(c.classification) ?? 0) + 1);
  const order = [...CLASSIFICATIONS, ...[...counts.keys()].filter((k) => !CLASSIFICATIONS.includes(k))];
  return (
    <div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h4 className="label">Selected claims ({claims.length})</h4>
        {order
          .filter((name) => counts.has(name))
          .map((name) => (
            <StateChip key={name} kind={VERDICT_KIND[name] ?? "neutral"} label={`${counts.get(name)} ${words(name)}`} />
          ))}
        <button
          type="button"
          aria-expanded={reveal}
          onClick={() => setReveal((v) => !v)}
          className="label ml-auto border border-line-strong bg-surface px-2.5 py-1 text-ink transition-colors hover:border-accent hover:text-accent"
        >
          {reveal ? "Hide claim text" : "Show claim text"}
        </button>
      </div>
      <p className="mt-1 text-xs text-muted">
        Claim text is quoted from the agent&apos;s answer and the explanations are the judge&apos;s own words: recorded internal evidence, hidden until you choose to show it.
      </p>
      <ol className="mt-2 divide-y divide-line border border-line">
        {parsed.map((claim, index) => (
          <li key={index} data-classification={claim?.classification ?? "unreadable"} className="px-3 py-2">
            {claim === null ? (
              <p className="text-sm text-fail">Claim {index + 1}: this stored claim could not be read.</p>
            ) : (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="mono w-14 text-xs text-muted">Claim {index + 1}</span>
                  {claim.classification ? (
                    <StateChip kind={VERDICT_KIND[claim.classification] ?? "neutral"} label={words(claim.classification)} />
                  ) : (
                    <None>no classification recorded</None>
                  )}
                  <span className="label">Cites</span>
                  {claim.citationIds.length === 0 ? <None>no passage</None> : claim.citationIds.map((id) => <CitationTag key={id} id={id} />)}
                </div>
                {reveal ? (
                  <div className="mt-2 space-y-1 pl-16 text-sm">
                    <p className="whitespace-pre-wrap border-l-2 border-line-strong pl-2">{claim.claim ?? <None>no claim text recorded</None>}</p>
                    <p className="text-muted">
                      <span className="label">Judge&apos;s explanation </span>
                      {claim.explanation ?? "not recorded"}
                    </p>
                  </div>
                ) : null}
              </>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}

function Passages({ passages, claims }: { passages: unknown[]; claims: unknown[] }) {
  const parsed = passages.map(readPassage);
  const citedBy = (id: string) =>
    claims.flatMap((c, i) => (readClaim(c)?.citationIds.includes(id) ? [i + 1] : []));
  return (
    <div>
      <h4 className="label">Passages given to the judge ({passages.length})</h4>
      <p className="mt-1 text-xs text-muted">References and content hashes only: the passage text is not part of the stored judge result.</p>
      {passages.length === 0 ? (
        <p className="mt-2 text-sm text-muted">No passages were given to the judge.</p>
      ) : (
        <div className="mt-2 overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-1 pr-3 font-semibold">Citation</th>
                <th scope="col" className="py-1 pr-3 font-semibold">Version</th>
                <th scope="col" className="whitespace-nowrap py-1 pr-3 font-semibold">Content SHA-256</th>
                <th scope="col" className="whitespace-nowrap py-1 font-semibold">Cited by</th>
              </tr>
            </thead>
            <tbody className="mono">
              {parsed.map((p, i) =>
                p === null ? (
                  <tr key={i} className="border-b border-line last:border-0">
                    <td colSpan={4} className="py-1 text-fail">this stored passage reference could not be read</td>
                  </tr>
                ) : (
                  <tr key={i} className="border-b border-line last:border-0">
                    <td className="break-all py-1 pr-3">{p.citationId}</td>
                    <td className="py-1 pr-3">{p.docVersion ?? "?"}</td>
                    <td className="py-1 pr-3" title={p.contentSha256 ?? undefined}>
                      {p.contentSha256 ? `${p.contentSha256.slice(0, 12)}…` : "?"}
                    </td>
                    <td className="whitespace-nowrap py-1">{citedBy(p.citationId).map((n) => `claim ${n}`).join(", ") || <None>no claim</None>}</td>
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function ResultView({ result, hasTrace, onOpenTrace }: { result: JudgeResult; hasTrace: boolean; onOpenTrace: () => void }) {
  const models =
    result.requested_model === null && result.responding_model === null ? (
      <None />
    ) : result.requested_model === result.responding_model ? (
      <span className="mono">
        {result.requested_model} <span className="text-xs text-muted">(requested and responded)</span>
      </span>
    ) : (
      <span className="mono">
        {result.requested_model ?? "?"} → {result.responding_model ?? <None>no response</None>}
      </span>
    );
  return (
    <article className="space-y-4" aria-label={`Judge result: ${result.kind}`}>
      <div className="flex flex-wrap items-center gap-3">
        <span className="mono text-sm font-semibold">{result.kind}</span>
        <StateChip kind={STATUS_KIND[result.status] ?? "neutral"} label={words(result.status)} />
        {result.verdict ? (
          <span className="flex items-center gap-2 text-sm">
            <span className="label">Verdict</span>
            <StateChip kind={VERDICT_KIND[result.verdict] ?? "neutral"} label={words(result.verdict)} />
          </span>
        ) : (
          <span className="text-sm text-muted">no verdict (not assessed)</span>
        )}
        {result.trace_id && hasTrace ? (
          <button type="button" onClick={onOpenTrace} className="ml-auto text-sm text-accent underline underline-offset-4">
            Open the judge trace
          </button>
        ) : null}
      </div>
      {result.status === "invalid_response" || result.status === "judge_error" ? (
        <p role="note" className="border-l-2 border-error bg-error-bg px-3 py-2 text-sm">
          <strong>Recorded as an ERROR.</strong> The judge&apos;s response could not be used. That is an evaluator problem, not a demonstrated
          agent failure; it makes the trial errored, which is inconclusive for the run.
        </p>
      ) : null}
      {result.reason ? <p className="text-sm">{result.reason}</p> : null}
      {result.problems.length > 0 ? (
        <div>
          <h4 className="label">Problems found in the judge&apos;s output ({result.problems.length})</h4>
          <ul className="mt-1 list-inside list-disc text-sm">
            {result.problems.map((problem, i) => (
              <li key={i} className="mono text-xs">
                {typeof problem === "string" ? problem : JSON.stringify(problem)}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <dl className="grid h-fit grid-cols-[9rem_1fr] gap-x-4 gap-y-1.5 text-sm">
          <Fact label="Template">
            <span className="mono">{result.template_version}</span>
          </Fact>
          <Fact label="Template SHA-256">
            <span className="mono text-xs break-all">{result.template_sha256}</span>
          </Fact>
          <Fact label="Model">{models}</Fact>
          <Fact label="Response id">{result.response_id ? <span className="mono text-xs break-all">{result.response_id}</span> : <None />}</Fact>
          <Fact label="Input tokens">{result.input_tokens === null ? <None /> : <span className="mono">{result.input_tokens.toLocaleString("en-US")}</span>}</Fact>
          <Fact label="Output tokens">{result.output_tokens === null ? <None /> : <span className="mono">{result.output_tokens.toLocaleString("en-US")}</span>}</Fact>
          <Fact label="Cost">
            {result.cost_usd === null ? (
              <None>not recorded (no priced response)</None>
            ) : (
              <span className="mono">${result.cost_usd}</span>
            )}
          </Fact>
        </dl>
        <div className="min-w-0 space-y-5">
          {result.status === "assessed" ? (
            result.claims.length > 0 ? (
              <Claims claims={result.claims} />
            ) : (
              <p className="text-sm text-muted">The judge found no policy claims it could assess in the answer.</p>
            )
          ) : (
            <p className="text-sm text-muted">No claims: the judge did not assess this answer.</p>
          )}
          <Passages passages={result.passages} claims={result.claims} />
        </div>
      </div>
    </article>
  );
}

/**
 * The groundedness judge results for one trial. The stored trial outcome is shown first (every assertion counts
 * toward it, including the judge's, which is never critical and never overrides a deterministic check); the
 * judge's verdict is displayed exactly as stored.
 */
export function JudgePanelBody({ judge, hasTrace, onOpenTrace }: { judge: TrialJudge; hasTrace: boolean; onOpenTrace: () => void }) {
  return (
    <div className="space-y-4">
      <div className="border-l-2 border-accent bg-accent-soft px-3 py-2 text-sm">
        <p className="font-semibold">{JUDGE_SCOPE}</p>
        <p className="mt-1 text-muted">{judge.note}</p>
      </div>
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <span className="label">Trial outcome (every assertion counts, including this judge&apos;s)</span>
        <VerdictChip value={judge.trial_outcome} />
      </p>
      {judge.results.length === 0 ? (
        <p className="border border-dashed border-line-strong px-4 py-5 text-sm text-muted">No judge ran for this trial.</p>
      ) : (
        judge.results.map((result, i) => (
          <div key={`${result.kind}-${i}`} className={i > 0 ? "border-t border-line pt-4" : ""}>
            <ResultView result={result} hasTrace={hasTrace} onOpenTrace={onOpenTrace} />
          </div>
        ))
      )}
    </div>
  );
}
