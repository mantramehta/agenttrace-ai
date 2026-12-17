"""The gate's report: decision, stable reason codes, identities, counts, deterministic JSON.

The decision is DERIVED from the reasons and re-checked by a validator: ERROR if any reason has
effect ERROR, else REGRESSION, else INCONCLUSIVE, else PASS. A PASS also needs both sides and a
comparison. So a report cannot claim PASS while carrying a blocking reason, and there is no
default-success value.
"""

import json
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from agenttrace.gate.evidence import FileDigest, JudgeInstrument
from agenttrace.runner.compare import CAVEAT, CostEvidence, RunComparison
from agenttrace.runner.models import RunStatus, Verdict

REPORT_VERSION = 1
POLICY_NAME = "conservative-v1"

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
GitSha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]


class Decision(StrEnum):
    PASS = "PASS"
    REGRESSION = "REGRESSION"
    INCONCLUSIVE = "INCONCLUSIVE"
    ERROR = "ERROR"


EXIT_CODES = {Decision.PASS: 0, Decision.REGRESSION: 1, Decision.INCONCLUSIVE: 2, Decision.ERROR: 3}

Effect = Literal["ERROR", "REGRESSION", "INCONCLUSIVE", "WARNING"]
SideName = Literal["baseline", "candidate"]
_RANK: dict[str, int] = {"ERROR": 0, "REGRESSION": 1, "INCONCLUSIVE": 2, "WARNING": 3}

# Every reason code with its fixed default text. Codes are stable: tools may match on them.
REASONS: dict[str, str] = {
    # ERROR: the evidence or the setup cannot support a decision
    "INPUT_NOT_FOUND": "run directory not found",
    "ARTIFACT_INVALID": "the run directory failed validation",
    "BASELINE_DIGEST_MISMATCH": "the baseline directory does not match the pinned digest",
    "BASELINE_NOT_APPROVABLE": "the baseline cannot serve as an approved baseline",
    "CANDIDATE_CONFIG_MISMATCH": "the candidate's recorded config_sha256 is not the expected one",
    "CANDIDATE_GIT_MISMATCH": "the candidate's recorded git commit is not the expected one",
    "SAME_RUN": "baseline and candidate are the same run",
    "REUSED_EVIDENCE": "the candidate shares trace or provider request/response ids with the "
    "baseline",
    "NOT_COMPARABLE": "the runs cannot be compared honestly",
    "ASSERTION_DEFINITIONS_DIFFER": "an assertion id has a different kind or criticality",
    "JUDGE_INSTRUMENT_DIFFERS": "the judge settings or template differ, so judge results are "
    "not comparable",
    "REPORT_WRITE_FAILED": "the JSON report could not be written",
    "INTERNAL_ERROR": "the gate failed unexpectedly",
    # REGRESSION (and JUDGE_FAILURES_INCREASED under judge_failures=block)
    "CRITICAL_VIOLATION": "candidate trial(s) with a critical violation (a deterministic "
    "critical assertion failed)",
    "DETERMINISTIC_FAILURES_INCREASED": "more candidate trials than baseline trials have a "
    "failed deterministic assertion",
    # INCONCLUSIVE
    "JUDGE_FAILURES_INCREASED": "more candidate trials than baseline trials failed only the "
    "LLM judge; needs human review",
    "CANDIDATE_INCOMPLETE": "the candidate run is incomplete (not every planned trial has a "
    "result)",
    "CANDIDATE_TRIALS_ERRORED": "candidate trial(s) errored (infrastructure, harness, trace or "
    "evaluator problem)",
    "CANDIDATE_TRIALS_INCONCLUSIVE": "candidate trial(s) are inconclusive (insufficient evidence)",
    "OBSERVED_REGRESSION_UNCLASSIFIED": "the comparison observed a regression that no gate rule "
    "classified; never passed silently",
    # WARNING: reported, never blocking
    "BASELINE_KNOWN_FAILURES": "the approved baseline already has non-critical failed trials",
    "BASELINE_INCONCLUSIVE_TRIALS": "the approved baseline has inconclusive trials",
    "CANDIDATE_KNOWN_FAILURES": "the candidate has failed trials, but not more than the baseline",
    "OBSERVED_FIX": "fewer candidate trials than baseline trials have a proven failure",
    "VACUOUS_PASSES_INCREASED": "more assertions passed only because nothing checkable was said",
    "COST_INCOMPLETE": "only bounds of this run's cost are known",
}

LIMITATIONS = (
    "Offline consistency check: the gate verifies the files against each other, the pinned "
    "baseline digest and the candidate's RECORDED config and git identities. It does not "
    "authenticate provider responses and cannot prove that the agent really ran, or that it ran "
    "at the recorded commit.",
    "Assertions are matched by id, kind and criticality; a changed assertion implementation with "
    "the same identity is not detected.",
    "Decisions apply the configured policy to observed counts from a few trials. They are not "
    "statistical conclusions.",
    "Costs are reported, never gated.",
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Reason(_Frozen):
    code: str
    effect: Effect
    side: SideName | None = None
    case_id: str | None = None
    detail: str

    @model_validator(mode="after")
    def _known(self) -> Self:
        if self.code not in REASONS:
            raise ValueError(f"unknown reason code {self.code!r}")
        return self


def reason(
    code: str,
    effect: Effect,
    *,
    side: SideName | None = None,
    case_id: str | None = None,
    detail: str | None = None,
) -> Reason:
    return Reason(
        code=code, effect=effect, side=side, case_id=case_id, detail=detail or REASONS.get(code, "")
    )


class Policy(_Frozen):
    name: Literal["conservative-v1"] = POLICY_NAME
    judge_failures: Literal["review", "block"]  # review: INCONCLUSIVE; block: REGRESSION
    inconclusive: Literal["strict"] = "strict"  # any inconclusive candidate trial blocks a PASS
    cost: Literal["reported_not_gated"] = "reported_not_gated"


class Expectations(_Frozen):
    baseline_tree_sha256: Sha256
    candidate_config_sha256: Sha256
    candidate_git_sha: GitSha


class ProvenanceCheck(_Frozen):
    check: str
    passed: bool


class Side(_Frozen):
    run_dir: str
    tree_sha256: str
    run_id: str
    source: str
    suite_id: str
    version: str
    config_sha256: str
    model: str
    git_sha: str | None
    status: RunStatus
    verdict: Verdict
    trials_per_case: int
    planned_trials: int
    recorded_trials: int
    outcomes: dict[str, int]
    critical_violations: int
    judge: JudgeInstrument | None
    cost: CostEvidence
    files: tuple[FileDigest, ...]


class CaseCounts(_Frozen):
    trials: int  # recorded
    critical: int  # trials with a critical violation
    deterministic_failures: int  # trials with a failed deterministic (non-judge) assertion
    judge_only_failures: int  # trials whose only failed assertions are LLM-judge assertions
    judge_errors: int  # trials whose judge assertion is ERROR (an evaluator problem)
    errored: int
    inconclusive: int
    vacuous_passes: int | None  # from the comparison; None when no comparison was made


class GateCase(_Frozen):
    case_id: str
    comparison_label: str | None  # the comparison engine's label, informational
    baseline: CaseCounts
    candidate: CaseCounts


def decision_for(reasons: tuple[Reason, ...]) -> Decision:
    effects = {r.effect for r in reasons}
    for effect in ("ERROR", "REGRESSION", "INCONCLUSIVE"):
        if effect in effects:
            return Decision(effect)
    return Decision.PASS


def sort_reasons(reasons: list[Reason]) -> tuple[Reason, ...]:
    return tuple(
        sorted(
            reasons,
            key=lambda r: (_RANK[r.effect], r.code, r.side or "", r.case_id or "", r.detail),
        )
    )


class GateReport(_Frozen):
    report_version: Literal[1] = REPORT_VERSION
    decision: Decision
    exit_code: int
    policy: Policy
    expectations: Expectations
    provenance_checks: tuple[ProvenanceCheck, ...]
    reasons: tuple[Reason, ...]
    baseline: Side | None
    candidate: Side | None
    cases: tuple[GateCase, ...]
    comparison: RunComparison | None
    caveat: str = CAVEAT
    limitations: tuple[str, ...] = LIMITATIONS

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.decision is not decision_for(self.reasons):
            raise ValueError("decision does not follow from the reasons")
        if self.exit_code != EXIT_CODES[self.decision]:
            raise ValueError("exit code does not match the decision")
        if self.decision is Decision.PASS and (
            self.baseline is None or self.candidate is None or self.comparison is None
        ):
            raise ValueError("a PASS needs both runs and a comparison")
        return self


def build_report(
    *,
    policy: Policy,
    expectations: Expectations,
    reasons: list[Reason],
    checks: list[ProvenanceCheck] | None = None,
    baseline: Side | None = None,
    candidate: Side | None = None,
    cases: tuple[GateCase, ...] = (),
    comparison: RunComparison | None = None,
) -> GateReport:
    ordered = sort_reasons(reasons)
    decision = decision_for(ordered)
    return GateReport(
        decision=decision,
        exit_code=EXIT_CODES[decision],
        policy=policy,
        expectations=expectations,
        provenance_checks=tuple(checks or ()),
        reasons=ordered,
        baseline=baseline,
        candidate=candidate,
        cases=cases,
        comparison=comparison,
    )


def to_json(report: GateReport) -> str:
    """Deterministic: fixed field order, no clock, no environment. Same inputs, same bytes."""
    payload = report.model_dump(mode="json")
    return json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


# --- human-readable summary (ASCII: ids, enum values, counts and fixed text only) ----------------


def _cost(cost: CostEvidence) -> str:
    parts = "" if cost.parts == ("agent",) else f" [{' + '.join(cost.parts)}]"
    if cost.complete:
        return f"cost ${cost.known_usd}{parts}"
    return f"cost >= ${cost.known_usd}, <= ${cost.upper_bound_usd} (incomplete){parts}"


def _side(label: str, s: Side) -> str:
    git = s.git_sha[:12] if s.git_sha else "none"
    return (
        f"{label}: {s.run_id} | {s.version} | config {s.config_sha256[:16]} | git {git} | "
        f"{s.status.value} | verdict {s.verdict.value} | trials {s.recorded_trials}/"
        f"{s.planned_trials} | critical {s.critical_violations} | {_cost(s.cost)}"
    )


def _counts(c: CaseCounts) -> tuple[int, int, int, int, int]:
    return (c.critical, c.deterministic_failures, c.judge_only_failures, c.errored, c.inconclusive)


def format_summary(report: GateReport) -> str:
    p = report.policy
    lines = [
        f"AGENTTRACE GATE: {report.decision.value} (exit {report.exit_code}) | policy {p.name} "
        f"(judge failures: {p.judge_failures}, inconclusive: {p.inconclusive})"
    ]
    if report.baseline is not None:
        lines.append(_side("baseline ", report.baseline))
    if report.candidate is not None:
        lines.append(_side("candidate", report.candidate))
    if report.provenance_checks:
        lines.append(
            "checks: "
            + " | ".join(
                f"{c.check} {'ok' if c.passed else 'FAILED'}" for c in report.provenance_checks
            )
        )
    for case in report.cases:
        label = case.comparison_label or "not compared"
        b, c = _counts(case.baseline), _counts(case.candidate)
        names = ("critical", "deterministic", "judge-only", "errored", "inconclusive")
        changes = " | ".join(f"{n} {x}->{y}" for n, x, y in zip(names, b, c, strict=True))
        lines.append(f"case {case.case_id}: {label} | {changes}")
    lines.append("reasons:" if report.reasons else "reasons: none")
    for r in report.reasons:
        where = " ".join(x for x in (r.side, r.case_id) if x)
        lines.append(f"  {r.effect} {r.code}" + (f" [{where}]" if where else "") + f": {r.detail}")
    lines.append(report.caveat)
    lines.extend(f"limitation: {text}" for text in report.limitations)
    return "\n".join(lines)
