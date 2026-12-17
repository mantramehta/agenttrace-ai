import type { ReactNode } from "react";
import { Link } from "react-router";
import { useHealth } from "../api/health";
import { useApi } from "../api/useApi";
import { PageHeader } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { EmptyState, ErrorState, LoadingState } from "../components/StateViews";
import { StateChip, VerdictChip, resultKind } from "../components/VerdictChip";
import { GATE_DOCS_URL, GATE_EXAMPLE_URL } from "../links";
import { type OverviewData, type OverviewRun, interpret, loadOverview, pickTraceTarget } from "../overview";
import { routes } from "../routes";

const TAGLINE = "Evaluate AI-agent behavior, inspect execution evidence, and detect regressions before deployment.";

/** An external link to this project's own repository: new tab, no opener, no referrer. */
function ExternalLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className="text-accent underline underline-offset-4">
      {children}
      <span aria-hidden="true"> ↗</span>
      <span className="sr-only"> (opens GitHub in a new tab)</span>
    </a>
  );
}

/** What this site is, stated plainly. The public server says "public demo"; a local dashboard does not claim to be one. */
function DemoNotice() {
  const { state } = useHealth();
  const health = state.kind === "connected" || state.kind === "schema_mismatch" ? state.health : null;
  return (
    <aside aria-label="About this demo" className="mb-10 border-l-2 border-accent bg-accent-soft px-4 py-3 text-sm">
      {health?.public ? (
        <>
          <p className="font-semibold">Public read-only demo · fictional ShopDesk data</p>
          <p className="mt-1">
            You are looking at saved evaluation evidence for ShopDesk, a fictional customer-support agent. Nothing on this site runs an agent,
            calls a provider or changes data.
          </p>
        </>
      ) : (
        <>
          <p className="font-semibold">Read-only dashboard</p>
          <p className="mt-1">This dashboard shows saved evaluation evidence. It never runs an agent, calls a provider or changes data.</p>
        </>
      )}
    </aside>
  );
}

interface CardProps {
  tag: string;
  title: string;
  description: string;
  action: string;
  /** What the link opens right now, from the real data (a trial, a pair of runs). */
  detail?: string | undefined;
}

const CARD = "panel group flex h-full flex-col gap-3 p-4 transition-colors hover:bg-sunken";

function CardBody({ tag, title, description, action, detail }: CardProps) {
  return (
    <>
      <span aria-hidden="true" className="mono text-xs text-accent">
        {tag}
      </span>
      <h3 className="text-lg font-semibold leading-snug">{title}</h3>
      <p className="text-sm text-muted">{description}</p>
      <span className="mt-auto flex flex-col gap-1 pt-1">
        {detail ? <span className="mono text-xs normal-case text-muted">{detail}</span> : null}
        <span className="label text-accent">
          {action}
          <span aria-hidden="true"> →</span>
        </span>
      </span>
    </>
  );
}

function ExploreCards({ data }: { data: OverviewData | null }) {
  const trialRun = data ? pickTraceTarget(data.runs) : null;
  const pair = data?.pair ?? null;
  return (
    <section aria-labelledby="explore-heading" className="mb-10">
      <h2 id="explore-heading" className="label mb-3">
        Explore the demo
      </h2>
      <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <li>
          <Link to={routes.runs()} className={CARD}>
            <CardBody
              tag="01"
              title="Evaluation Runs"
              description="Browse every recorded run: its verdict, the outcome of each trial, the cost, and the assertions behind the result."
              action="Open runs"
            />
          </Link>
        </li>
        <li>
          <Link to={trialRun?.trialId != null ? routes.trial(trialRun.trialId) : routes.runs()} className={CARD}>
            <CardBody
              tag="02"
              title="Trace Inspector"
              description="Follow an agent's tool calls, retrieval and model turns span by span, with the judge's own trace beside it."
              action={trialRun?.trialId != null ? "Open a trial" : "Pick a run, then a trial"}
              detail={trialRun?.trialId != null ? `Trial ${trialRun.trialId} · ${trialRun.run.verdict} run` : undefined}
            />
          </Link>
        </li>
        <li>
          <Link to={pair ? routes.comparisons(pair.baseline.run_id, pair.candidate.run_id) : routes.comparisons()} className={CARD}>
            <CardBody
              tag="03"
              title="Version Comparisons"
              description="Compare two recorded runs: observed counts per case and assertion, with cost evidence and a plain not-statistical-proof caveat."
              action={pair ? "Compare the two runs" : "Choose two runs"}
              detail={pair ? `${pair.baseline.verdict} baseline vs ${pair.candidate.verdict} candidate` : undefined}
            />
          </Link>
        </li>
        <li>
          <a href="#github" className={CARD}>
            <CardBody
              tag="04"
              title="CI Regression Gate"
              description="See how the GitHub gate treats an observed regression and incomplete evidence: it fails closed."
              action="See the gate example"
            />
          </a>
        </li>
      </ul>
    </section>
  );
}

function RunSummaryRow({ entry }: { entry: OverviewRun }) {
  const { run } = entry;
  const { headline, facts } = interpret(entry);
  const t = run.trials;
  return (
    <li className="grid gap-3 py-4 first:pt-0 last:pb-0 lg:grid-cols-[minmax(0,17rem)_1fr] lg:gap-6">
      <div className="flex min-w-0 flex-col items-start gap-2">
        <VerdictChip value={run.verdict} />
        <Link to={routes.run(run.run_id)} className="mono break-all text-sm text-accent underline-offset-4 hover:underline">
          {run.run_id}
        </Link>
        <p className="label normal-case tracking-normal">
          {run.suite_id} · {t.recorded} of {t.planned} {t.planned === 1 ? "trial" : "trials"} recorded
        </p>
      </div>
      <div className="min-w-0 text-sm">
        <p>{headline}</p>
        <ul className="mt-2 list-inside list-disc text-muted">
          {facts.map((fact) => (
            <li key={fact}>{fact}</li>
          ))}
        </ul>
        {entry.trialId !== null ? (
          <p className="mt-2">
            <Link to={routes.trial(entry.trialId)} className="text-accent underline underline-offset-4">
              Open its trial and trace
            </Link>
          </p>
        ) : null}
      </div>
    </li>
  );
}

function DemoEvidence({ overview }: { overview: ReturnType<typeof useApi<OverviewData>> }) {
  const { state, retry } = overview;
  const data = state.status === "ready" ? state.data : null;
  const counts = new Map<string, number>();
  for (const { run } of data?.runs ?? []) counts.set(run.verdict, (counts.get(run.verdict) ?? 0) + 1);
  return (
    <Panel
      id="evidence"
      title="Demo evidence"
      meta={data ? `${data.total} ${data.total === 1 ? "run" : "runs"}, read from the API` : "read from the API"}
      className="mb-10"
    >
      {state.status === "loading" ? <LoadingState label="Loading the demo runs" /> : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={retry} /> : null}
      {data && data.total === 0 ? (
        <EmptyState title="No runs are available yet">
          Evaluation runs appear here once evidence has been imported. The pages above still work and will show their own empty states.
        </EmptyState>
      ) : null}
      {data && data.total > 0 ? (
        <>
          <p className="mb-4 flex flex-wrap items-center gap-2" aria-label="Runs by verdict">
            {[...counts].map(([verdict, n]) => (
              <StateChip key={verdict} kind={resultKind(verdict)} label={`${n} ${verdict}`} />
            ))}
          </p>
          <ul className="divide-y divide-line">
            {data.runs.map((entry) => (
              <RunSummaryRow key={entry.run.run_id} entry={entry} />
            ))}
          </ul>
          {data.runs.length < data.total ? (
            <p className="mt-4 text-sm text-muted">
              Showing the newest {data.runs.length} of {data.total} runs.{" "}
              <Link to={routes.runs()} className="text-accent underline underline-offset-4">
                See all runs
              </Link>
            </p>
          ) : null}
          <p className="mt-4 border-t border-line pt-3 text-sm text-muted">
            Each demo run is a smoke test: one case, one trial. It shows how results are recorded and read, not how reliable an agent is.
            Observed counts from a few trials are not statistical evidence.
          </p>
        </>
      ) : null}
    </Panel>
  );
}

const STEPS = [
  { title: "Agent execution", text: "Your agent runs a suite of cases, several trials each, with every model and tool call traced." },
  { title: "Evidence capture", text: "Traces, tool results, retrieval and the backend's own records are saved as sanitized JSON." },
  {
    title: "Evaluation",
    text: "Deterministic checks decide critical failures. A groundedness judge adds a non-critical finding and never overrides them.",
  },
  { title: "Regression comparison", text: "A candidate run is compared with an approved baseline using observed counts, never statistical claims." },
  { title: "CI decision", text: "The GitHub gate returns PASS, REGRESSION, INCONCLUSIVE or ERROR, and fails closed on anything it cannot verify." },
];

function HowItWorks() {
  return (
    <Panel title="How it works" meta="the dashboard is read-only" className="mb-10">
      <ol className="grid gap-px border border-line bg-line xl:grid-cols-5">
        {STEPS.map((step, i) => (
          <li key={step.title} className="relative flex gap-3 bg-surface p-4 xl:block">
            <span aria-hidden="true" className="mono shrink-0 text-xs text-accent xl:mb-2 xl:block">
              {String(i + 1).padStart(2, "0")}
            </span>
            <div>
              <h3 className="font-semibold">{step.title}</h3>
              <p className="mt-1 text-sm text-muted">{step.text}</p>
            </div>
            {i < STEPS.length - 1 ? (
              <span aria-hidden="true" className="absolute -right-2.5 top-4 z-10 hidden bg-surface text-accent xl:block">
                →
              </span>
            ) : null}
          </li>
        ))}
      </ol>
      <p className="mt-4 text-sm">
        <strong>The command-line tools and your CI integration perform these steps.</strong> This dashboard only reads the saved evidence: it
        cannot run an agent, call a provider or change data.
      </p>
    </Panel>
  );
}

function GateExample() {
  return (
    <Panel id="github" title="GitHub demonstration" meta="historical example · draft PR #2" className="mb-10">
      <div className="space-y-4 text-sm">
        <p>
          Draft pull request #2 is a historical example of the regression gate. It supplied one real, sanitized candidate run, the kind of
          run shown above, and the gate compared it with the approved baseline.
        </p>
        <div className="border-l-2 border-inconclusive bg-inconclusive-bg px-4 py-3">
          <p className="font-semibold">Observed result: INCONCLUSIVE (exit 2), fail-closed.</p>
          <p className="mt-1">
            The candidate&apos;s deterministic checks all passed, but the groundedness judge&apos;s response was invalid, so the trial was
            recorded as errored and the evidence was insufficient for a decision. This is <strong>not</strong> a demonstrated business-rule
            regression. The check on that pull request is red by design: the gate refuses to approve what it cannot verify.
          </p>
        </div>
        <p className="text-muted">
          One case and one trial is a smoke test, and saved JSON does not prove that a provider call happened. The pull request was never
          merged.
        </p>
        <p className="flex flex-wrap gap-x-6 gap-y-2">
          <ExternalLink href={GATE_EXAMPLE_URL}>View draft pull request #2</ExternalLink>
          <ExternalLink href={GATE_DOCS_URL}>How the gate works</ExternalLink>
        </p>
      </div>
    </Panel>
  );
}

export function OverviewPage() {
  const overview = useApi("overview", (signal) => loadOverview(signal));
  const data = overview.state.status === "ready" ? overview.state.data : null;
  return (
    <>
      <PageHeader eyebrow="00 / Overview" title="AgentTrace" description={TAGLINE} />
      <DemoNotice />
      <ExploreCards data={data} />
      <DemoEvidence overview={overview} />
      <HowItWorks />
      <GateExample />
    </>
  );
}
