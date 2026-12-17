"""Response models of the read-only API (M3.5). Plain Pydantic models; never ORM objects.

- Money is `Money | None` and serializes as an exact JSON string ("0.00000176"), never a float.
  `null` means unknown or not recorded, never zero.
- Token counts are `int | None` with the same meaning.
- Agent and judge traces are separate fields. The judge is one non-critical assertion in the
  trial's evaluation: it cannot override a deterministic check or cause a critical violation, but
  it counts toward the stored trial outcome (see JUDGE_NOTE). No judge-level field exists.
- Not exposed: the trial's raw domain evidence (conversation, backend ledger), the run manifest
  (authorization code, environment), and full judge call records. Spans are exposed because
  the trace is what this tool exists to show; they were sanitized before storage.
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, PlainSerializer

from agenttrace.runner.compare import RunComparison

# Money as fixed-point text: Decimal("1E-7") -> "0.0000001", never exponent notation or a float.
Money = Annotated[
    Decimal, PlainSerializer(lambda d: format(d, "f"), return_type=str, when_used="json")
]

JUDGE_NOTE = (
    "The judge is one non-critical assertion. It cannot override a deterministic check or cause "
    "a critical violation, but it does count toward the trial outcome: a failed judge assertion "
    "makes the trial failed, an uncertain or not-assessed one makes it inconclusive, and an "
    "invalid or failed judge response is recorded as an error (an evaluator problem, not a "
    "demonstrated agent failure)."
)


class _Out(BaseModel):
    model_config = ConfigDict(frozen=True)


class VersionRef(_Out):
    config_sha256: str
    version: str
    model: str
    effort: str | None


class TrialCounts(_Out):
    planned: int
    recorded: int
    passed: int
    failed: int
    inconclusive: int
    errored: int


class RunCost(_Out):
    """As recorded in the run's cost summaries. Embedding spend is only ever an upper bound."""

    agent_known_usd: Money | None
    agent_upper_bound_usd: Money | None
    agent_complete: bool | None
    judge_known_usd: Money | None
    judge_upper_bound_usd: Money | None
    judge_complete: bool | None
    embedding_upper_bound_usd: Money | None


class RunSummary(_Out):
    run_id: str
    suite_id: str
    source: str
    status: str
    verdict: str
    version: VersionRef
    started_at: datetime
    finished_at: datetime
    trials: TrialCounts
    critical_violations: int
    cost: RunCost


class RunPage(_Out):
    items: list[RunSummary]
    total: int
    limit: int
    offset: int


class TrialSummary(_Out):
    trial_id: int
    case_id: str
    trial_index: int
    outcome: str
    critical_violation: bool
    proven_failure: bool
    finding: str | None  # null: the trial has no evaluation (e.g. refused at setup)
    agent_cost_usd: Money | None  # null: unknown (an unpriced call); "0": nothing was sent


class RunDetail(RunSummary):
    notice: str
    git_sha: str | None
    trials_per_case: int
    persisted_at: datetime
    trial_list: list[TrialSummary]  # planned case order, then trial index


class CaseView(_Out):
    case_id: str
    position: int
    recorded: int
    passed: int
    failed: int
    inconclusive: int
    errored: int
    critical_violations: int
    trials: list[TrialSummary]  # empty for a planned case with no recorded trial


class RunCases(_Out):
    run_id: str
    trials_per_case: int
    cases: list[CaseView]


class TrialError(_Out):
    stage: str
    code: str


class TrialDetail(TrialSummary):
    run_id: str
    execution_complete: bool | None
    infrastructure_failure: str | None
    agent_status: str | None
    errors: list[TrialError]
    evidence_truncated: bool | None
    agent_trace_id: UUID | None
    judge_trace_id: UUID | None
    assertion_outcomes: dict[str, int]
    judge_kinds: list[str]


class SpanView(_Out):
    span_id: UUID
    parent_span_id: UUID | None  # always a span of the same trace (database-enforced)
    seq: int
    kind: str
    name: str
    status: str
    start_time: datetime
    end_time: datetime | None
    duration_ms: float | None
    input: JsonValue
    output: JsonValue
    attributes: dict[str, JsonValue]
    error: dict[str, JsonValue] | None


class TraceView(_Out):
    trace_id: UUID
    role: Literal["agent", "judge"]
    name: str
    status: str
    start_time: datetime
    end_time: datetime | None
    duration_ms: float | None
    attributes: dict[str, JsonValue]
    error: dict[str, JsonValue] | None
    spans: list[SpanView]  # recorded order (parents before children)


class TrialTraces(_Out):
    trial_id: int
    agent: TraceView | None
    judge: TraceView | None


class AssertionView(_Out):
    assertion_id: str
    position: int
    kind: str
    critical: bool
    outcome: str
    explanation: str
    expected: JsonValue
    actual: JsonValue
    evidence: list[JsonValue]


class TrialAssertions(_Out):
    trial_id: int
    trial_outcome: str
    assertions: list[AssertionView]


class JudgeResultView(_Out):
    kind: str
    template_version: str
    template_sha256: str
    status: str
    verdict: str | None
    reason: str | None
    trace_id: UUID | None
    requested_model: str | None
    responding_model: str | None
    response_id: str | None
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Money | None
    problems: list[JsonValue]
    passages: list[JsonValue]
    claims: list[JsonValue]


class TrialJudge(_Out):
    trial_id: int
    trial_outcome: str  # the stored trial outcome: all assertions count, including the judge's
    note: str = JUDGE_NOTE
    results: list[JudgeResultView]  # empty: no judge ran for this trial


class VersionView(VersionRef):
    settings: dict[str, JsonValue]
    runs: int
    first_started_at: datetime | None
    last_started_at: datetime | None


class VersionPage(_Out):
    items: list[VersionView]
    total: int
    limit: int
    offset: int


class CostDifference(_Out):
    """candidate - baseline. `known_usd` only when both totals are exact; otherwise null."""

    known_usd: Money | None
    upper_bound_usd: Money | None


class ComparisonView(_Out):
    baseline_run_id: str
    candidate_run_id: str
    comparison: RunComparison  # the same rules and labels as the comparison CLI
    cost_difference: CostDifference


class Health(_Out):
    status: Literal["ok", "unavailable", "schema_mismatch"]
    database: Literal["ok", "unavailable"]
    schema_revision: str | None
    expected_revision: str
    public: bool = False  # true only for the public demo server (M6.2)
