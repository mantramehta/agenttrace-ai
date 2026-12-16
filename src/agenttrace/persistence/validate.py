"""Parse a run directory with the existing Pydantic models and check every file against the
others BEFORE anything is written. Every rule rejects; nothing is repaired or synthesized.

What is checked (each failure is an `ImportRejected` naming the file and the rule):
- the run result through `RunResult` itself (identity, planned order, trial indices, counts,
  outcomes, status and verdict are recomputed by its validators);
- manifest <-> result: run id, source, suite, planned cases, trials per case, start time;
- the configuration identity (version, config hash, model) in the manifest and in every record;
- per trial: the full record exists whenever the result has an evaluation or a trace (a missing
  record is never replaced by the summary); the record's evaluation equals the result's; its
  errors are a prefix of the result's (later runner checks may append); the full trace
  reproduces the result's trace summary exactly;
- traces: span ids unique across the run, every span in its own trace, every parent inside the
  same trace, no cycles; the agent and judge traces are different traces;
- judge: present only for RAG runs; a judge trace only with a judge result; the judge request
  recorded exactly when the result says a request was made;
- costs: every per-trial cost record equals the run summary's records for that trial, and no
  summary has records for a trial the run does not contain;
- truncation: the parts stored in their own columns or tables (traces, evaluation, judge result,
  cost records) must carry no sanitizer truncation marker; truncation elsewhere in a record is
  kept and flagged (`evidence_truncated`).

Only `provider_run` evidence is accepted (the current M3 storage policy).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from agenttrace.db.models import PERSISTED_SOURCES
from agenttrace.evaluation.judge import GroundednessResult
from agenttrace.evaluation.models import AssertionOutcome, CaseEvaluation
from agenttrace.llm.metering import CallCost, CostSummary
from agenttrace.persistence.artifacts import (
    COST,
    EMBEDDING_COST,
    JUDGE_COST,
    MANIFEST,
    RunArtifacts,
    judge_trial_key,
    trial_key,
)
from agenttrace.persistence.errors import ImportRejected
from agenttrace.rag.budget import EmbeddingCostSummary
from agenttrace.redaction import TRUNCATED_DEPTH, TRUNCATED_ITEMS
from agenttrace.runner.models import RunResult, TrialResult
from agenttrace.runner.runner import summarize_trace
from agenttrace.tracing.models import Trace

ARTIFACT_SCHEMA_VERSION = 1
# Keys of a trial record that are stored in their own tables/columns (everything else is kept
# as the trial's JSONB evidence).
MOVED_RECORD_KEYS = frozenset({"trace", "judge_trace", "groundedness", "evaluation", "truncated"})
# The configuration snapshot kept per agent version: identity-defining settings only. Run-
# specific plan values (caps, prices, git sha, selected cases, dates) stay in the run manifest.
VERSION_PLAN_KEYS = (
    "model",
    "effort",
    "max_output_tokens",
    "max_input_tokens",
    "max_llm_turns",
    "max_tool_calls",
)
VERSION_RAG_KEYS = (
    "corpus_sha256",
    "chunks",
    "embedding_provider",
    "embedding_model",
    "embedding_dimensions",
    "top_k",
    "min_score",
    "max_evidence_chars",
    "judge_model",
    "judge_effort",
    "judge_max_output_tokens",
    "judge_max_input_tokens",
    "judge_max_claims",
)

_calls = TypeAdapter(tuple[CallCost, ...])
_aware = TypeAdapter(datetime)


@dataclass(frozen=True)
class VersionIdentity:
    config_sha256: str
    version: str
    model: str
    effort: str | None
    settings: dict[str, Any]


@dataclass(frozen=True)
class ValidatedTrial:
    result: TrialResult
    record: dict[str, Any] | None  # the full record as stored, when one exists
    agent_trace: Trace | None
    judge_trace: Trace | None
    groundedness: GroundednessResult | None
    agent_calls: tuple[CallCost, ...]  # from the run's cost summary (equal to the record's)
    judge_calls: tuple[CallCost, ...]


@dataclass(frozen=True)
class ValidatedRun:
    result: RunResult
    manifest: dict[str, Any]
    version: VersionIdentity
    git_sha: str | None
    cost: CostSummary
    judge_cost: CostSummary | None
    embedding_cost: EmbeddingCostSummary | None
    cost_documents: dict[str, Any]  # the summaries as stored, for JSONB
    trials: tuple[ValidatedTrial, ...] = field(default_factory=tuple)


def _parse[M: BaseModel](model: type[M], value: Any, label: str) -> M:
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        # The count only: pydantic messages include input values.
        raise ImportRejected(f"{label}: invalid ({exc.error_count()} problem(s))") from None


def _has_marker(value: Any) -> bool:
    if isinstance(value, str):
        return value in (TRUNCATED_DEPTH, TRUNCATED_ITEMS)
    if isinstance(value, list):
        return any(_has_marker(v) for v in value)
    if isinstance(value, dict):
        return any(k == TRUNCATED_ITEMS or _has_marker(v) for k, v in value.items())
    return False


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ImportRejected(message)


def _str(mapping: Mapping[str, Any], key: str, label: str) -> str:
    value = mapping.get(key)
    _require(isinstance(value, str) and bool(value), f"{label}: missing or invalid {key}")
    return value  # type: ignore[return-value]


def check_trace_integrity(trace: Trace, label: str, seen_spans: set[Any]) -> None:
    ids = [s.span_id for s in trace.spans]
    _require(len(set(ids)) == len(ids), f"{label}: duplicate span id")
    _require(not (set(ids) & seen_spans), f"{label}: span id reused from another trace")
    seen_spans.update(ids)
    by_id = {s.span_id: s for s in trace.spans}
    for span in trace.spans:
        _require(span.trace_id == trace.trace_id, f"{label}: span belongs to a different trace")
        if span.parent_span_id is not None:
            _require(span.parent_span_id in by_id, f"{label}: span parent outside this trace")
        # Walk up: a cycle would revisit a span before reaching a root.
        steps, current = 0, span
        while current.parent_span_id is not None:
            steps += 1
            _require(steps <= len(ids), f"{label}: span parent cycle")
            current = by_id[current.parent_span_id]


def _check_derived_ids(evaluation: CaseEvaluation, label: str) -> None:
    """failed/insufficient/error ids are not stored separately; they must follow from results."""
    ids = [r.assertion_id for r in evaluation.results]
    _require(len(set(ids)) == len(ids), f"{label}: duplicate assertion id")

    def of(outcome: AssertionOutcome) -> tuple[str, ...]:
        return tuple(r.assertion_id for r in evaluation.results if r.outcome is outcome)

    _require(
        evaluation.failed_ids == of(AssertionOutcome.FAILED)
        and evaluation.insufficient_ids == of(AssertionOutcome.INSUFFICIENT_EVIDENCE)
        and evaluation.error_ids == of(AssertionOutcome.ERROR),
        f"{label}: assertion id lists do not match the assertion outcomes",
    )
    critical_failed = any(
        r.critical and r.outcome is AssertionOutcome.FAILED for r in evaluation.results
    )
    _require(
        evaluation.critical_violation == critical_failed,
        f"{label}: critical_violation does not match the critical assertions",
    )


def _calls_by_key(summary: CostSummary) -> dict[str, list[CallCost]]:
    grouped: dict[str, list[CallCost]] = {}
    for call in summary.calls:
        grouped.setdefault(call.trial_key, []).append(call)
    return grouped


def _version_identity(manifest: Mapping[str, Any], plan: Mapping[str, Any]) -> VersionIdentity:
    label = f"{MANIFEST} plan"
    sha = _str(plan, "config_sha256", label)
    _require(
        len(sha) == 64 and all(c in "0123456789abcdef" for c in sha), f"{label}: config_sha256"
    )
    effort = plan.get("effort")
    _require(effort is None or isinstance(effort, str), f"{label}: invalid effort")
    settings: dict[str, Any] = {k: plan[k] for k in VERSION_PLAN_KEYS if k in plan}
    rag_plan = manifest.get("rag_plan")
    if rag_plan is not None:
        _require(isinstance(rag_plan, dict), f"{MANIFEST}: invalid rag_plan")
        settings["rag"] = {k: rag_plan[k] for k in VERSION_RAG_KEYS if k in rag_plan}
    return VersionIdentity(
        config_sha256=sha,
        version=_str(plan, "version", label),
        model=_str(plan, "model", label),
        effort=effort,
        settings=settings,
    )


def validate_run(artifacts: RunArtifacts) -> ValidatedRun:
    manifest = artifacts.manifest
    _require(
        manifest.get("schema_version") == ARTIFACT_SCHEMA_VERSION,
        f"{MANIFEST}: unsupported schema_version",
    )
    source = manifest.get("source")
    _require(
        source in PERSISTED_SOURCES,
        f"{MANIFEST}: source is not stored (only {', '.join(PERSISTED_SOURCES)} evidence is "
        "imported; current storage policy)",
    )
    plan = manifest.get("plan")
    _require(isinstance(plan, dict), f"{MANIFEST}: missing plan")
    assert isinstance(plan, dict)
    version = _version_identity(manifest, plan)
    git_sha = plan.get("git_sha")
    _require(git_sha is None or isinstance(git_sha, str), f"{MANIFEST}: invalid git_sha")
    try:
        manifest_started = _aware.validate_python(manifest.get("started_at"))
    except ValidationError:
        raise ImportRejected(f"{MANIFEST}: invalid started_at") from None
    _require(manifest_started.tzinfo is not None, f"{MANIFEST}: started_at has no timezone")

    # --- the run result: RunResult recomputes counts, outcomes, status and verdict ---
    try:
        result = RunResult.model_validate_json(artifacts.result_text)
    except ValidationError as exc:
        raise ImportRejected(
            f"{artifacts.result_name}: invalid run result ({exc.error_count()} problem(s))"
        ) from None
    expected_name = f"{result.source}-{result.suite_id}-{result.run_id}.json"
    _require(
        artifacts.result_name == expected_name, "run result file name does not match its content"
    )
    _require(result.run_id == manifest["run_id"], "run id differs between manifest and result")
    _require(result.source == source, "source differs between manifest and result")
    _require(result.suite_id == plan.get("suite_id"), "suite differs between manifest and result")
    _require(
        list(result.case_ids) == plan.get("case_ids"),
        "planned cases differ between manifest and result",
    )
    _require(
        result.trials_per_case == plan.get("trials"),
        "trials per case differ between manifest and result",
    )
    _require(manifest_started <= result.started_at, "result starts before its manifest")

    # --- cost summaries ---
    cost = _parse(CostSummary, artifacts.cost, COST)
    _require(cost.model == version.model, f"{COST}: model differs from the plan")
    rag_plan = manifest.get("rag_plan")
    judge_cost: CostSummary | None = None
    embedding_cost: EmbeddingCostSummary | None = None
    documents: dict[str, Any] = {"agent": artifacts.cost}
    if rag_plan is None:
        _require(
            artifacts.judge_cost is None and artifacts.embedding_cost is None,
            "judge or embedding cost file present in a run without a RAG plan",
        )
    else:
        _require(artifacts.judge_cost is not None, f"missing required file: {JUDGE_COST} (RAG run)")
        _require(
            artifacts.embedding_cost is not None,
            f"missing required file: {EMBEDDING_COST} (RAG run)",
        )
        judge_cost = _parse(CostSummary, artifacts.judge_cost, JUDGE_COST)
        embedding_cost = _parse(EmbeddingCostSummary, artifacts.embedding_cost, EMBEDDING_COST)
        _require(
            judge_cost.model == rag_plan.get("judge_model"),
            f"{JUDGE_COST}: model differs from the plan",
        )
        _require(
            embedding_cost.model == rag_plan.get("embedding_model"),
            f"{EMBEDDING_COST}: model differs from the plan",
        )
        documents["judge"] = artifacts.judge_cost
        documents["embedding"] = artifacts.embedding_cost
    for label, summary in ((COST, cost), (JUDGE_COST, judge_cost)):
        if summary is not None:
            _require(not _has_marker(summary.model_dump(mode="json")), f"{label}: truncated")

    planned = {trial_key(c, i) for c in result.case_ids for i in range(result.trials_per_case)}
    recorded = {trial_key(t.case_id, t.trial_index) for t in result.trials}
    agent_calls = _calls_by_key(cost)
    _require(
        set(agent_calls) <= recorded, f"{COST}: cost records for a trial the run does not contain"
    )
    judge_calls = _calls_by_key(judge_cost) if judge_cost is not None else {}
    _require(
        set(judge_calls) <= {judge_trial_key(t.case_id, t.trial_index) for t in result.trials},
        f"{JUDGE_COST}: cost records for a trial the run does not contain",
    )

    # --- trial records ---
    _require(
        not artifacts.partial_records,
        "partial trial record present (fallback or interrupted): the full evidence was not kept",
    )
    extra = {trial_key(c, i) for (c, i) in artifacts.records} - recorded
    _require(not extra, "trial record for a trial that is not in the run result")
    _require(recorded <= planned, "run result has an unplanned trial")  # RunResult guarantees it

    seen_traces: set[Any] = set()
    seen_spans: set[Any] = set()
    trials: list[ValidatedTrial] = []
    for t in result.trials:
        key = trial_key(t.case_id, t.trial_index)
        label = f"trials/{key}.json"
        record = artifacts.records.get((t.case_id, t.trial_index))
        if record is None:
            # Only a trial that never reached persistence (e.g. refused at setup) has no record;
            # its evaluation or trace could not have been kept anywhere else.
            _require(
                t.evaluation is None and t.trace is None,
                f"missing required file: {label} (the result has an evaluation or a trace)",
            )
            trials.append(
                ValidatedTrial(t, None, None, None, None, tuple(agent_calls.get(key, ())), ())
            )
            continue
        trials.append(
            _validate_trial(
                t, record, label, result, version, rag_plan is not None,
                tuple(agent_calls.get(key, ())),
                tuple(judge_calls.get(judge_trial_key(t.case_id, t.trial_index), ())),
                seen_traces, seen_spans,
            )
        )  # fmt: skip

    return ValidatedRun(
        result=result,
        manifest=manifest,
        version=version,
        git_sha=git_sha,
        cost=cost,
        judge_cost=judge_cost,
        embedding_cost=embedding_cost,
        cost_documents=documents,
        trials=tuple(trials),
    )


def _validate_trial(
    t: TrialResult,
    record: dict[str, Any],
    label: str,
    result: RunResult,
    version: VersionIdentity,
    rag: bool,
    agent_calls: tuple[CallCost, ...],
    judge_calls: tuple[CallCost, ...],
    seen_traces: set[Any],
    seen_spans: set[Any],
) -> ValidatedTrial:
    _require(
        record.get("schema_version") == ARTIFACT_SCHEMA_VERSION,
        f"{label}: unsupported schema_version",
    )
    for key, expected in (
        ("run_id", result.run_id),
        ("source", result.source),
        ("case_id", t.case_id),
        ("trial_index", t.trial_index),
        ("version", version.version),
        ("config_sha256", version.config_sha256),
        ("model", version.model),
    ):
        _require(record.get(key) == expected, f"{label}: {key} differs from the run")
    _require(isinstance(record.get("truncated"), bool), f"{label}: missing truncation flag")

    # errors: the record was written before the runner's last checks, so it is a prefix.
    errors = record.get("errors")
    if not isinstance(errors, list):
        raise ImportRejected(f"{label}: missing errors")
    stored = [e.model_dump(mode="json") for e in t.errors]
    _require(errors == stored[: len(errors)], f"{label}: errors differ from the run result")

    # evaluation: identical to the verdict-bearing result.
    raw_eval = record.get("evaluation")
    evaluation = (
        None if raw_eval is None else _parse(CaseEvaluation, raw_eval, f"{label} evaluation")
    )
    _require(evaluation == t.evaluation, f"{label}: evaluation differs from the run result")
    if evaluation is not None:
        _check_derived_ids(evaluation, label)
        _require(
            evaluation.execution.source == result.source, f"{label}: evaluation source differs"
        )

    # per-call cost records: identical to the run summary's.
    calls = _parse_calls(record.get("calls"), f"{label} calls")
    _require(calls == agent_calls, f"{label}: cost records differ from {COST}")

    # agent trace: never synthesized from the summary.
    raw_trace = record.get("trace")
    agent_trace = None if raw_trace is None else _parse(Trace, raw_trace, f"{label} trace")
    if t.trace is not None:
        _require(
            agent_trace is not None,
            f"{label}: the result has a trace summary but the record has no trace",
        )
        assert agent_trace is not None
        _require(
            summarize_trace(agent_trace) == t.trace,
            f"{label}: trace differs from the result's trace summary",
        )
    elif agent_trace is not None:
        _require(
            any(e.stage == "trace" for e in t.errors),
            f"{label}: trace present but the result has no trace summary and no trace error",
        )
    if agent_trace is not None:
        _require(agent_trace.trace_id not in seen_traces, f"{label}: trace id reused")
        seen_traces.add(agent_trace.trace_id)
        check_trace_integrity(agent_trace, f"{label} trace", seen_spans)

    # judge (RAG runs only).
    raw_judge, raw_judge_trace = record.get("groundedness"), record.get("judge_trace")
    groundedness: GroundednessResult | None = None
    judge_trace: Trace | None = None
    if not rag:
        _require(
            raw_judge is None and raw_judge_trace is None and not record.get("judge_calls"),
            f"{label}: judge evidence in a run without a RAG plan",
        )
        _require(not judge_calls, f"{label}: judge cost records in a run without a RAG plan")
    else:
        recorded_judge_calls = _parse_calls(record.get("judge_calls", []), f"{label} judge_calls")
        _require(
            recorded_judge_calls == judge_calls,
            f"{label}: judge cost records differ from {JUDGE_COST}",
        )
        if raw_judge is not None:
            groundedness = _parse(GroundednessResult, raw_judge, f"{label} groundedness")
            _require(not _has_marker(raw_judge), f"{label}: judge result truncated")
            _require(
                (groundedness.call is None) == (not judge_calls),
                f"{label}: judge request record does not match the judge result",
            )
        else:
            _require(not judge_calls, f"{label}: judge cost records without a judge result")
        if raw_judge_trace is not None:
            _require(groundedness is not None, f"{label}: judge trace without a judge result")
            judge_trace = _parse(Trace, raw_judge_trace, f"{label} judge_trace")
            _require(judge_trace.trace_id not in seen_traces, f"{label}: judge trace id reused")
            seen_traces.add(judge_trace.trace_id)
            check_trace_integrity(judge_trace, f"{label} judge_trace", seen_spans)

    for part in ("trace", "judge_trace", "evaluation", "calls"):
        _require(not _has_marker(record.get(part)), f"{label}: {part} truncated")

    return ValidatedTrial(
        t, record, agent_trace, judge_trace, groundedness, agent_calls, judge_calls
    )


def _parse_calls(value: Any, label: str) -> tuple[CallCost, ...]:
    _require(isinstance(value, list), f"{label}: missing")
    try:
        return _calls.validate_python(value)
    except ValidationError as exc:
        raise ImportRejected(f"{label}: invalid ({exc.error_count()} problem(s))") from None


def priced_total(calls: Iterable[CallCost]) -> Decimal | None:
    """Exact sum when every call is priced; None (unknown) if any is not. No calls: known zero."""
    total = Decimal(0)
    for call in calls:
        if call.cost.status != "priced" or call.cost.usd is None:
            return None
        total += call.cost.usd
    return total
