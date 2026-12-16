import { useSearchParams } from "react-router";
import { PageHeader, Planned } from "../components/PageHeader";
import { Panel } from "../components/Panel";
import { parseRunId } from "../routes";

export function ComparisonsPage() {
  const [search] = useSearchParams();
  const baseline = parseRunId(search.get("baseline") ?? undefined);
  const candidate = parseRunId(search.get("candidate") ?? undefined);
  return (
    <>
      <PageHeader
        eyebrow="02 / Comparisons"
        title="Comparisons"
        description="Compare two completed runs of the same suite. Differences are observed counts, not statistics."
      />
      <div className="space-y-6">
        {baseline && candidate ? (
          <Panel index="A" title="Selected runs" meta="from the address">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
              <dt className="label">Baseline</dt>
              <dd className="mono break-all text-sm">{baseline}</dd>
              <dt className="label">Candidate</dt>
              <dd className="mono break-all text-sm">{candidate}</dd>
            </dl>
          </Panel>
        ) : null}
        <Planned
          items={[
            "Pick a baseline and a candidate run.",
            "Per-case labels (observed regression, observed fix, changed, unchanged) with the caveat always visible.",
            "PASS, FAIL and INCONCLUSIVE counts, critical violations and the cost difference (unknown stays unknown).",
          ]}
        />
      </div>
    </>
  );
}
