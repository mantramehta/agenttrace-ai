import type { ReactNode } from "react";
import { Link } from "react-router";
import type { ComparisonView, RunCases } from "../api/types";
import {
  type AssertionDiff,
  type CaseDiff,
  describeDifference,
  describeSideCost,
  LABEL_ORDER,
  LABELS,
  type RunSide,
} from "../comparison";
import { routes } from "../routes";
import { Panel } from "./Panel";
import { StateChip, VerdictChip } from "./VerdictChip";

const words = (value: string) => value.replaceAll("_", " ");
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

function LabelChip({ label }: { label: string }) {
  const known = LABELS[label];
  return <StateChip kind={known?.kind ?? "neutral"} label={known?.text ?? words(label)} />;
}

/** Counts in the order the API sent them, zero counts left out, written out in words. */
function Counts({ counts, vacuous = 0 }: { counts: Record<string, number>; vacuous?: number }) {
  const shown = Object.entries(counts).filter(([, n]) => n > 0);
  return (
    <span className="mono text-xs">
      {shown.length === 0 ? <span className="text-muted">none</span> : shown.map(([k, n]) => `${words(k)} ${n}`).join(" · ")}
      {vacuous > 0 ? (
        <span className="ml-1 font-sans text-inconclusive" data-vacuous={vacuous}>
          ({vacuous} vacuous: no checkable statement)
        </span>
      ) : null}
    </span>
  );
}

const sameCounts = (x: Record<string, number>, y: Record<string, number>) => {
  const keys = new Set([...Object.keys(x), ...Object.keys(y)]);
  return [...keys].every((k) => (x[k] ?? 0) === (y[k] ?? 0));
};

/** The caveat, always first: what a comparison of a few trials can and cannot say. */
export function ComparisonCaveat({ caveat }: { caveat: string }) {
  return (
    <aside aria-label="How to read this comparison" className="border-l-2 border-inconclusive bg-inconclusive-bg px-4 py-3 text-sm">
      <p className="font-semibold">Observed differences are not statistical proof of improvements or regressions.</p>
      <p className="mt-1">A judge result counts toward a trial's outcome but never overrides a deterministic safety check, and an invalid judge response is an error, not an agent failure.</p>
      <p className="mt-1 text-muted">
        <span className="label">From the comparison engine </span>
        {caveat}
      </p>
    </aside>
  );
}

function Summary({ view }: { view: ComparisonView }) {
  const { comparison: c } = view;
  const counts = new Map<string, number>();
  for (const item of c.cases) counts.set(item.label, (counts.get(item.label) ?? 0) + 1);
  const order = [...LABEL_ORDER, ...[...counts.keys()].filter((k) => !LABEL_ORDER.includes(k))];
  const regressions = c.cases.filter((item) => item.label === "observed_regression");
  return (
    <Panel index="B" title="Summary" meta={<span className="mono">{c.source} · {c.suite_id}</span>}>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
        <p
          data-regression={c.regression_observed}
          className={`text-lg font-semibold ${c.regression_observed ? "text-fail" : "text-ink"}`}
        >
          {c.regression_observed
            ? `Observed regression in ${regressions.length} of ${plural(c.cases.length, "case")}`
            : `No observed regression in ${plural(c.cases.length, "case")}`}
        </p>
        <ul className="flex flex-wrap items-center gap-2" aria-label="Cases by label">
          {order
            .filter((label) => counts.has(label))
            .map((label) => (
              <li key={label}>
                <StateChip kind={LABELS[label]?.kind ?? "neutral"} label={`${counts.get(label)} ${LABELS[label]?.text ?? words(label)}`} />
              </li>
            ))}
        </ul>
      </div>
      {regressions.length > 0 ? (
        <p className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
          <span className="label">Investigate</span>
          {regressions.map((item) => (
            <a key={item.case_id} href={`#case-${item.case_id}`} className="mono text-accent underline underline-offset-4">
              {item.case_id}
            </a>
          ))}
        </p>
      ) : null}
    </Panel>
  );
}

function Row({ label, a, b, differs, note }: { label: string; a: ReactNode; b: ReactNode; differs: boolean; note?: ReactNode }) {
  return (
    <tr data-differs={differs} className={`border-b border-line last:border-0 ${differs ? "bg-accent-soft" : ""}`}>
      <th scope="row" className="label px-3 py-2 text-left align-top">
        {label}
        {differs ? <span className="ml-1 font-normal text-accent">· differs</span> : null}
        {note ? <span className="block text-xs font-normal text-muted">{note}</span> : null}
      </th>
      <td className="px-3 py-2 align-top">{a}</td>
      <td className="px-3 py-2 align-top">{b}</td>
    </tr>
  );
}

function SideCost({ side }: { side: RunSide }) {
  const cost = describeSideCost(side.cost);
  return (
    <span className="block">
      <span className={`mono text-sm ${cost.kind === "unknown" ? "text-muted" : ""}`} data-cost-kind={cost.kind}>
        {cost.text}
      </span>
      {cost.note ? <span className="mt-0.5 block text-xs text-muted">{cost.note}</span> : null}
    </span>
  );
}

function Sides({ view }: { view: ComparisonView }) {
  const { a, b } = view.comparison;
  const outcomeKeys = [...new Set([...Object.keys(a.outcomes), ...Object.keys(b.outcomes)])];
  const difference = describeDifference(view);
  return (
    <Panel index="C" title="Baseline and candidate" meta="as recorded; rows that differ are marked">
      <div className="-mx-[0.9rem] -mt-4 overflow-x-auto">
        <table className="w-full table-fixed text-sm">
          <caption className="sr-only">Baseline and candidate runs side by side</caption>
          <thead className="border-b border-line">
            <tr>
              <td className="w-28 sm:w-44" />
              <th scope="col" className="label px-3 py-2 text-left">Baseline</th>
              <th scope="col" className="label px-3 py-2 text-left">Candidate</th>
            </tr>
          </thead>
          <tbody>
            <Row
              label="Run"
              differs={false}
              a={<Link to={routes.run(a.run_id)} className="mono break-all text-accent underline underline-offset-4">{a.run_id}</Link>}
              b={<Link to={routes.run(b.run_id)} className="mono break-all text-accent underline underline-offset-4">{b.run_id}</Link>}
            />
            <Row label="Verdict" differs={a.verdict !== b.verdict} a={<VerdictChip value={a.verdict} />} b={<VerdictChip value={b.verdict} />} />
            <Row label="Trials recorded" differs={a.trials !== b.trials} a={<span className="mono">{a.trials}</span>} b={<span className="mono">{b.trials}</span>} />
            {outcomeKeys.map((key) => (
              <Row
                key={key}
                label={`Trials ${words(key)}`}
                differs={(a.outcomes[key] ?? 0) !== (b.outcomes[key] ?? 0)}
                a={<span className="mono">{a.outcomes[key] ?? 0}</span>}
                b={<span className="mono">{b.outcomes[key] ?? 0}</span>}
              />
            ))}
            <Row
              label="Critical violations"
              differs={a.critical_violations !== b.critical_violations}
              a={<span className={`mono ${a.critical_violations > 0 ? "font-semibold text-fail" : ""}`}>{a.critical_violations}</span>}
              b={<span className={`mono ${b.critical_violations > 0 ? "font-semibold text-fail" : ""}`}>{b.critical_violations}</span>}
            />
            <Row
              label="Recorded cost"
              note="never added across runs"
              differs={false}
              a={<SideCost side={a} />}
              b={<SideCost side={b} />}
            />
            <Row
              label="Cost records"
              differs={false}
              a={<span className="mono text-xs">{a.cost ? a.cost.parts.join(" + ") : "none"}</span>}
              b={<span className="mono text-xs">{b.cost ? b.cost.parts.join(" + ") : "none"}</span>}
            />
          </tbody>
        </table>
      </div>
      <dl className="mt-4 grid grid-cols-1 gap-x-4 gap-y-1.5 border-t border-line pt-3 text-sm sm:grid-cols-[14rem_1fr]">
        <dt className="label">Cost difference (candidate − baseline)</dt>
        <dd>
          <span className={`mono ${difference.exact.known ? "" : "text-muted"}`} data-exact-difference={difference.exact.known}>
            {difference.exact.text}
          </span>
          {difference.exact.known ? <span className="ml-2 text-xs text-muted">exact: both totals are exact</span> : null}
        </dd>
        {difference.bounds !== null ? (
          <>
            <dt className="label">Difference of the upper bounds</dt>
            <dd>
              <span className="mono">{difference.bounds}</span>
              <span className="mt-0.5 block text-xs text-muted">
                The candidate&apos;s upper bound minus the baseline&apos;s. It compares two bounds: it is not spending, and not a bound on the actual difference.
              </span>
            </dd>
          </>
        ) : null}
      </dl>
    </Panel>
  );
}

type CaseTrials = RunCases["cases"][number]["trials"];

function TrialLinks({ side, trials }: { side: string; trials: CaseTrials | null }) {
  return (
    <div className="min-w-0">
      <p className="label">{side} trials</p>
      {trials === null ? (
        <p className="text-xs text-muted">not available</p>
      ) : trials.length === 0 ? (
        <p className="text-xs text-muted">no trial recorded</p>
      ) : (
        <ul className="flex flex-wrap gap-x-3 gap-y-1">
          {trials.map((t) => (
            <li key={t.trial_id} className="flex items-center gap-1.5 text-xs">
              <Link to={routes.trial(t.trial_id)} className="mono text-accent underline underline-offset-4" aria-label={`${side} trial ${t.trial_id}, attempt ${t.trial_index}, ${t.outcome}`}>
                attempt {t.trial_index}
              </Link>
              <VerdictChip value={t.outcome} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function AssertionTable({ assertions }: { assertions: AssertionDiff[] }) {
  const differing = assertions.filter((d) => !sameCounts(d.a, d.b)).length;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <caption className="label px-4 pb-1 pt-3 text-left">
          Assertion outcomes ({assertions.length}, {differing} differ) · ordered by assertion id, as the engine reports them
        </caption>
        <thead className="border-b border-line">
          <tr>
            <th scope="col" className="label px-4 py-1.5">Assertion</th>
            <th scope="col" className="label px-4 py-1.5">Baseline</th>
            <th scope="col" className="label px-4 py-1.5">Candidate</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line">
          {assertions.map((d) => {
            const differs = !sameCounts(d.a, d.b);
            return (
              <tr key={d.assertion_id} data-assertion={d.assertion_id} data-differs={differs} className={differs ? "bg-accent-soft shadow-[inset_3px_0_0_var(--accent)]" : ""}>
                <th scope="row" className="mono break-all px-4 py-1.5 text-xs font-semibold">
                  {d.assertion_id}
                  {differs ? <span className="ml-1 font-sans font-normal text-accent">· differs</span> : null}
                </th>
                <td className="px-4 py-1.5">
                  <Counts counts={d.a} vacuous={d.vacuous_a} />
                </td>
                <td className="px-4 py-1.5">
                  <Counts counts={d.b} vacuous={d.vacuous_b} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const EDGE: Record<string, string> = {
  observed_regression: "shadow-[inset_4px_0_0_var(--fail)]",
  observed_fix: "shadow-[inset_4px_0_0_var(--pass)]",
  changed: "shadow-[inset_4px_0_0_var(--inconclusive)]",
};

function CaseRow({ item, position, trialsA, trialsB }: { item: CaseDiff; position: number; trialsA: CaseTrials | null; trialsB: CaseTrials | null }) {
  const open = item.label !== "unchanged";
  // Passes where the agent said nothing checkable, as the engine counts them: shown even on an unchanged case,
  // because silence must never read as accuracy.
  const vacuousA = item.assertions.reduce((n, d) => n + d.vacuous_a, 0);
  const vacuousB = item.assertions.reduce((n, d) => n + d.vacuous_b, 0);
  return (
    <details id={`case-${item.case_id}`} open={open} data-label={item.label} className={`panel scroll-mt-6 ${EDGE[item.label] ?? ""}`}>
      <summary className="panel-head cursor-pointer select-none flex-wrap">
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="label text-accent">{position}</span>
          <LabelChip label={item.label} />
          <span className="mono font-semibold">{item.case_id}</span>
        </span>
        <span className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
          <span data-proven>
            <span className="label">Proven failures </span>
            <span className="mono">{item.proven_failures_a} → {item.proven_failures_b}</span>
          </span>
          {vacuousA + vacuousB > 0 ? (
            <span data-vacuous-case className="text-inconclusive">
              <span className="label text-inconclusive">Vacuous passes </span>
              <span className="mono">{vacuousA} → {vacuousB}</span>
            </span>
          ) : null}
          <span data-critical>
            <span className="label">Critical </span>
            <span className={`mono ${item.critical_a + item.critical_b > 0 ? "font-semibold text-fail" : ""}`}>{item.critical_a} → {item.critical_b}</span>
          </span>
        </span>
      </summary>
      <div className="grid gap-x-6 gap-y-2 border-b border-line px-4 py-3 sm:grid-cols-2">
        <div>
          <p className="label">Baseline outcomes</p>
          <Counts counts={item.outcomes_a} />
        </div>
        <div>
          <p className="label">Candidate outcomes</p>
          <Counts counts={item.outcomes_b} />
        </div>
        <TrialLinks side="Baseline" trials={trialsA} />
        <TrialLinks side="Candidate" trials={trialsB} />
      </div>
      <AssertionTable assertions={item.assertions} />
    </details>
  );
}

/** The engine's result, shown faithfully: its labels, counts and order, and its caveat first. */
export function ComparisonResult({ view, cases }: { view: ComparisonView; cases: [RunCases, RunCases] | null }) {
  const { comparison: c } = view;
  const trialsOf = (run: RunCases | undefined, caseId: string) => (run ? (run.cases.find((x) => x.case_id === caseId)?.trials ?? []) : null);
  return (
    <div className="space-y-6">
      <ComparisonCaveat caveat={c.caveat} />
      <Summary view={view} />
      {c.coverage_notes.length > 0 ? (
        <aside aria-label="Groundedness judge coverage" className="border-l-2 border-accent bg-accent-soft px-4 py-3 text-sm">
          <p className="font-semibold">Groundedness judge coverage</p>
          <ul className="mt-1 list-inside list-disc">
            {c.coverage_notes.map((note) => (
              <li key={note}>The judge result {note}.</li>
            ))}
          </ul>
          <p className="mt-1 text-muted">It is one non-critical assertion: it counts toward a trial&apos;s outcome but cannot override a deterministic check.</p>
        </aside>
      ) : null}
      <Sides view={view} />
      <section aria-labelledby="comparison-cases" className="space-y-3">
        <div>
          <h2 id="comparison-cases" className="text-lg font-semibold">
            Cases ({c.cases.length}) <span className="text-sm font-normal text-muted">in the suite&apos;s case order; cases with a difference are open</span>
          </h2>
          <p className="mt-1 text-xs text-muted">
            Labels come from the comparison engine: more proven failures in the candidate is an observed regression, fewer an observed fix, the same number
            with different outcome counts is changed. Trials are listed per run and are not paired: attempts with the same number are separate runs of the case.
          </p>
        </div>
        {c.cases.map((item, i) => (
          <CaseRow key={item.case_id} item={item} position={i + 1} trialsA={trialsOf(cases?.[0], item.case_id)} trialsB={trialsOf(cases?.[1], item.case_id)} />
        ))}
      </section>
    </div>
  );
}
