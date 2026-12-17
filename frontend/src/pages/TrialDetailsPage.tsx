import { useState } from "react";
import { Link, useParams } from "react-router";
import { api } from "../api/client";
import { ApiError } from "../api/errors";
import type { TrialAssertions, TrialDetail } from "../api/types";
import { useApi } from "../api/useApi";
import { AssertionList, NotPassing } from "../components/AssertionList";
import { JudgePanelBody } from "../components/JudgePanel";
import { PageHeader } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { ErrorState, LoadingState } from "../components/StateViews";
import { TraceInspector, type TraceRole } from "../components/TraceInspector";
import { VerdictChip } from "../components/VerdictChip";
import { describeTrialCost } from "../format";
import { parseTrialId, routes } from "../routes";

const ASSERTION_ORDER = ["failed", "error", "insufficient_evidence", "passed"];

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="label pt-0.5">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  );
}

function yesNo(value: boolean | null, none: string) {
  return value === null ? <span className="text-muted">{none}</span> : value ? "yes" : "no";
}

/** The groundedness judge results. Loaded on their own, so a failure here never hides the trial's own evidence. */
function JudgeSection({ trialId, hasTrace, onOpenTrace }: { trialId: number; hasTrace: boolean; onOpenTrace: () => void }) {
  const { state, retry } = useApi(`judge:${trialId}`, (signal) => api.getTrialJudge(trialId, { signal }));
  return (
    <Panel id="judge" index="E" title="Groundedness judge" meta="one non-critical assertion; counts toward the outcome">
      {state.status === "loading" ? (
        <LoadingState label="Loading judge results" />
      ) : state.status === "error" ? (
        <ErrorState error={state.error} onRetry={retry} />
      ) : (
        <JudgePanelBody judge={state.data} hasTrace={hasTrace} onOpenTrace={onOpenTrace} />
      )}
    </Panel>
  );
}

/** The recorded agent and judge traces, loaded on their own like the judge results. */
function TraceSection({ trialId, role, onRole }: { trialId: number; role: TraceRole; onRole: (role: TraceRole) => void }) {
  const { state, retry } = useApi(`trace:${trialId}`, (signal) => api.getTrialTrace(trialId, { signal }));
  return (
    <Panel id="traces" index="F" title="Execution traces" meta="span metadata shown; recorded input and output hidden until revealed">
      {state.status === "loading" ? (
        <LoadingState label="Loading traces" />
      ) : state.status === "error" ? (
        <ErrorState error={state.error} onRetry={retry} />
      ) : (
        <div className="-mx-[0.9rem] -mb-[1.1rem] -mt-4">
          <TraceInspector traces={state.data} role={role} onRole={onRole} />
        </div>
      )}
    </Panel>
  );
}

function TrialBody({ trial, assertions }: { trial: TrialDetail; assertions: TrialAssertions }) {
  const outcomes = ASSERTION_ORDER.filter((name) => (trial.assertion_outcomes[name] ?? 0) > 0);
  const [traceRole, setTraceRole] = useState<TraceRole>("agent");
  const openJudgeTrace = () => {
    setTraceRole("judge");
    // After the tab switch renders: move focus (and the view) to the judge tab, so keyboard users land there too.
    setTimeout(() => document.getElementById("trace-tab-judge")?.focus(), 0);
  };
  return (
    <div className="space-y-6">
      <div className="grid gap-6 xl:grid-cols-2">
        <Panel index="A" title="Outcome" meta={`Trial #${trial.trial_id}`}>
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-lg">
              <VerdictChip value={trial.outcome} />
            </span>
            {trial.critical_violation ? <span className="chip chip-fail">Critical violation</span> : null}
            {trial.proven_failure && trial.outcome !== "failed" ? <span className="chip chip-fail">Proven failure</span> : null}
          </div>
          {trial.outcome === "errored" ? (
            <p className="mt-3 text-sm text-muted">Errored means the harness or infrastructure broke. It says nothing about the agent unless a failure was also proven.</p>
          ) : null}
          <dl className="mt-4 grid grid-cols-[9rem_1fr] gap-x-4 gap-y-2.5 text-sm">
            <Fact label="Run">
              <Link to={routes.run(trial.run_id)} className="mono break-all text-accent underline underline-offset-4">
                {trial.run_id}
              </Link>
            </Fact>
            <Fact label="Case">
              <span className="mono">{trial.case_id}</span> <span className="text-muted">· attempt {trial.trial_index}</span>
            </Fact>
            <Fact label="Finding">{trial.finding ? <span className="mono">{trial.finding}</span> : <span className="text-muted">no evaluation</span>}</Fact>
            <Fact label="Agent cost">
              <span className="mono">{describeTrialCost(trial.agent_cost_usd)}</span>
              {trial.agent_cost_usd === null ? <span className="ml-2 text-xs text-muted">a request has no recorded price</span> : null}
            </Fact>
          </dl>
        </Panel>

        <Panel index="B" title="Execution and recorded problems">
          <dl className="grid grid-cols-[9rem_1fr] gap-x-4 gap-y-2.5 text-sm">
            <Fact label="Run completed">{yesNo(trial.execution_complete, "not evaluated")}</Fact>
            <Fact label="Agent status">{trial.agent_status ? <span className="mono">{trial.agent_status}</span> : <span className="text-muted">not recorded</span>}</Fact>
            <Fact label="Infrastructure">
              {trial.infrastructure_failure ? <span className="mono text-fail">{trial.infrastructure_failure}</span> : <span className="text-muted">no failure recorded</span>}
            </Fact>
            <Fact label="Errors">
              {trial.errors.length === 0 ? (
                <span className="text-muted">none</span>
              ) : (
                <ul className="space-y-1">
                  {trial.errors.map((error, index) => (
                    <li key={index} className="mono text-xs">
                      <span className="text-muted">{error.stage}</span> · <span className="text-fail">{error.code}</span>
                    </li>
                  ))}
                </ul>
              )}
            </Fact>
            <Fact label="Evidence">{trial.evidence_truncated ? "Some stored evidence was truncated when it was saved." : <span className="text-muted">stored in full</span>}</Fact>
            <Fact label="Traces">
              <span className="text-muted">
                {trial.agent_trace_id ? "agent trace recorded" : "no agent trace"} · {trial.judge_trace_id ? "judge trace recorded" : "no judge trace"}
                {trial.judge_kinds.length > 0 ? ` · judge: ${trial.judge_kinds.join(", ")}` : ""}
              </span>
              <span className="mt-1 flex flex-wrap gap-x-4">
                <a href="#traces" className="text-accent underline underline-offset-4">
                  Inspect the traces
                </a>
                <a href="#judge" className="text-accent underline underline-offset-4">
                  Groundedness judge
                </a>
              </span>
            </Fact>
          </dl>
        </Panel>
      </div>

      {assertions.assertions.some((item) => item.outcome !== "passed") ? (
        <Panel index="C" title="What did not pass" meta="jump to the assertion below">
          <div className="-mx-[0.9rem] -mb-[1.1rem] -mt-4">
            <NotPassing assertions={assertions.assertions} />
          </div>
        </Panel>
      ) : null}

      <Panel
        index="D"
        title={`All assertions (${assertions.assertions.length})`}
        meta={
          outcomes.length > 0 ? (
            <span className="flex flex-wrap items-center gap-2 normal-case">
              {outcomes.map((name) => (
                <VerdictChip key={name} value={name} label={`${trial.assertion_outcomes[name]} ${name === "insufficient_evidence" ? "insufficient" : name}`} />
              ))}
            </span>
          ) : undefined
        }
      >
        <div className="-mx-[0.9rem] -mb-[1.1rem] -mt-4">
          <AssertionList assertions={assertions.assertions} />
        </div>
        <p className="mt-6 pt-2 text-xs text-muted">Assertions are listed in the order the evaluator recorded them. Deterministic assertions decide the outcome.</p>
      </Panel>

      <JudgeSection trialId={trial.trial_id} hasTrace={trial.judge_trace_id !== null} onOpenTrace={openJudgeTrace} />
      <TraceSection trialId={trial.trial_id} role={traceRole} onRole={setTraceRole} />
    </div>
  );
}

function TrialLoader({ trialId }: { trialId: number }) {
  const { state, retry } = useApi(`trial:${trialId}`, (signal) =>
    Promise.all([api.getTrial(trialId, { signal }), api.getTrialAssertions(trialId, { signal })]),
  );
  if (state.status === "loading") return <LoadingState label="Loading trial" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={retry} />;
  const [trial, assertions] = state.data;
  return <TrialBody trial={trial} assertions={assertions} />;
}

export function TrialDetailsPage() {
  const trialId = parseTrialId(useParams().trialId);
  return (
    <>
      <PageHeader
        eyebrow="Trial"
        title="Trial details"
        crumbs={[{ label: "Runs", to: routes.runs() }]}
        description={trialId ? <span className="mono text-sm">{`Trial #${trialId}`}</span> : undefined}
      />
      {trialId === null ? (
        <ErrorState error={new ApiError("http", "This is not a valid trial id.", 404, "invalid trial id")} />
      ) : (
        <TrialLoader trialId={trialId} />
      )}
    </>
  );
}
