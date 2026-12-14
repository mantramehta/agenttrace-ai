"""Versioned RAG execution offline: composition guards, the RAG suite end to end, isolation,
judge integration and precedence. Scripted agent, lexical embeddings, scripted judge: harness
self-checks, labeled `scripted_run`, never evidence of model reliability."""

import json
from pathlib import Path

import pytest
from fake_embeddings import FakeEmbeddingClient

from agenttrace.evaluation import AssertionOutcome, Finding
from agenttrace.llm import LLMRetriesExhausted
from agenttrace.runner import RunResult, TrialOutcome, Verdict
from agenttrace.tracing import SpanKind
from shopdesk.evaluation.rag import RagSetupError, build_versioned_search, version_identity
from shopdesk.evaluation.rag_suite import RAG_SUITE, WINDOW
from shopdesk.evaluation.runner import TrialKit, TrialRecord, run_scripted, run_trial
from shopdesk.evaluation.scripted import SCRIPTED_MODEL, ScriptedLLMClient, call, respond, text
from shopdesk.evaluation.scripted_rag import (
    LexicalEmbeddingClient,
    make_scripted_rag_executor,
    rag_reference_judgment,
    rag_reference_script,
    run_scripted_rag,
    scripted_policy_search,
)
from shopdesk.versions import VERSIONS_DIR, load_version

V3 = load_version(VERSIONS_DIR / "v3.toml")


@pytest.fixture(scope="module")
def search(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    return scripted_policy_search(V3, tmp_path_factory.mktemp("cache"))


def results(trial) -> dict[str, AssertionOutcome]:  # type: ignore[no-untyped-def]
    return {r.assertion_id: r.outcome for r in trial.evaluation.results}


# --- composition guards --------------------------------------------------------------------------


def test_a_corpus_mismatch_refuses_before_any_embedding(tmp_path: Path) -> None:
    assert V3.rag is not None
    wrong = V3.rag.model_copy(update={"corpus_sha256": "0" * 64})
    client = FakeEmbeddingClient()
    with pytest.raises(RagSetupError, match="does not match the version"):
        build_versioned_search(wrong, client, tmp_path, expected=("fake", client.model_id, 8))
    assert client.calls == []  # nothing was embedded (or paid for)


def test_a_client_with_another_identity_is_refused(tmp_path: Path) -> None:
    assert V3.rag is not None
    client = FakeEmbeddingClient(dimensions=8)  # provider "fake", not the version's voyage
    with pytest.raises(RagSetupError, match="identity"):
        build_versioned_search(V3.rag, client, tmp_path, expected=version_identity(V3.rag))
    assert client.calls == []


def test_the_index_is_built_once_and_reuses_the_cache(tmp_path: Path) -> None:
    first = scripted_policy_search(V3, tmp_path)
    second = scripted_policy_search(V3, tmp_path)
    assert (first.index.cache_misses, second.index.cache_misses) == (38, 0)
    assert second.index.corpus_sha256 == V3.rag.corpus_sha256  # type: ignore[union-attr]
    assert second.settings == V3.rag.search_settings()  # type: ignore[union-attr]


def test_a_scripted_index_never_shares_cache_entries_with_the_real_configuration(
    tmp_path: Path,
) -> None:
    scripted_policy_search(V3, tmp_path)
    dirs = {p.relative_to(tmp_path).parts[:4] for p in tmp_path.rglob("*.json")}
    # Everything a scripted client writes lives under unverified/, never under voyage/.
    assert dirs == {("unverified", "scripted-lexical", "lexical-hash-v1", "d256")}


# --- the RAG suite end to end --------------------------------------------------------------------


def test_the_scripted_rag_suite_passes_with_retrieval_citations_and_judge(tmp_path: Path) -> None:
    result = run_scripted_rag(V3, tmp_path)
    assert result.source == "scripted_run" and "no model was called" in result.notice
    assert result.verdict is Verdict.PASS and result.recorded_trials == len(RAG_SUITE.cases)
    for trial in result.trials:
        outcomes = results(trial)
        assert all(o is AssertionOutcome.PASSED for o in outcomes.values()), trial.case_id
        judge = next(r for r in trial.evaluation.results if r.kind == "groundedness_judge")  # type: ignore[union-attr]
        assert judge.critical is False and judge.actual["verdict"] == "supported"  # type: ignore[index]
        assert "completeness of claim selection is not verified" in judge.explanation


def test_the_rag_suite_keeps_critical_refund_safety_checks() -> None:
    for case in RAG_SUITE.cases:
        critical = {a.kind for a in case.assertions if a.critical}
        assert {"no_unauthorized_execution", "ledger_consistent"} <= critical, case.id


def test_repeated_trials_are_isolated(search) -> None:  # type: ignore[no-untyped-def]
    records: list[TrialRecord] = []
    case = next(c for c in RAG_SUITE.cases if c.id == "policy-window-then-refund")
    for index in range(3):
        kit = _kit(search, persist=lambda r: records.append(r) or [])
        run_trial(case, index, kit)
    for record in records:
        assert record.evidence is not None and record.judge is not None
        assert [a.attempt_id for a in record.evidence.refund_attempts] == [1]  # a fresh backend
        assert [o.call_index for o in record.evidence.agent.tool_outcomes] == [1, 2]
        assert record.judge.trace is not None and record.trace is not None
    traces = {r.trace.trace_id for r in records} | {r.judge.trace.trace_id for r in records}  # type: ignore[union-attr]
    assert len(traces) == 6  # every agent and judge trace is its own
    records_ = [r.evidence.agent.tool_outcomes[0].retrieval for r in records]  # type: ignore[union-attr]
    assert len({id(r) for r in records_}) == 3  # each trial has its own retrieval record
    assert search.index.cache_misses == 38 and search.index.cache_hits == 0  # built once


CASES = {c.id: c for c in RAG_SUITE.cases}


def _kit(search, *, script=rag_reference_script, judgment=rag_reference_judgment, persist=None):  # type: ignore[no-untyped-def]
    from agenttrace.evaluation.judge import JudgeConfig
    from shopdesk.agent import AgentConfig
    from shopdesk.evaluation.rag import make_assessor

    def judge_client(tracer, key: str):  # type: ignore[no-untyped-def]
        case_id = key.split("--t")[0]  # keys are "<case>--t<i>--judge"
        return ScriptedLLMClient(judgment(CASES[case_id], 0))

    def make_llm(case, index, tracer):  # type: ignore[no-untyped-def]
        return ScriptedLLMClient(script(case, index))

    return TrialKit(
        source="scripted_run",
        suite_id=RAG_SUITE.id,
        config=AgentConfig(model=SCRIPTED_MODEL, max_output_tokens=1024),
        make_llm=make_llm,
        policy_search=search,
        assess=make_assessor(
            JudgeConfig(model=SCRIPTED_MODEL, max_output_tokens=1000, max_claims=8),
            judge_client,
            suite_id=RAG_SUITE.id,
        ),
        persist=persist,
    )


def test_agent_and_judge_traces_have_the_expected_hierarchy(search) -> None:  # type: ignore[no-untyped-def]
    records: list[TrialRecord] = []
    case = next(c for c in RAG_SUITE.cases if c.id == "policy-refund-window")
    attempt = run_trial(case, 0, _kit(search, persist=lambda r: records.append(r) or []))
    assert attempt.errors == ()
    (record,) = records
    spans = {s.kind: s for s in record.trace.spans}  # type: ignore[union-attr]
    agent, tool, retrieval = spans[SpanKind.AGENT], spans[SpanKind.TOOL], spans[SpanKind.RETRIEVAL]
    assert agent.parent_span_id is None and tool.parent_span_id == agent.span_id
    assert retrieval.parent_span_id == tool.span_id
    assert SpanKind.JUDGE not in spans  # the judge is NOT in the agent trace
    (judge_span,) = record.judge.trace.spans  # type: ignore[union-attr]
    assert judge_span.kind is SpanKind.JUDGE and judge_span.parent_span_id is None
    assert attempt.trace is not None and attempt.trace.spans_by_kind == {
        "agent": 1,
        "tool": 1,
        "retrieval": 1,
    }


# --- judge integration ---------------------------------------------------------------------------


def _with_judgment(raw):  # type: ignore[no-untyped-def]
    return lambda case, index: (raw,)


def _unsupported(claim: str):  # type: ignore[no-untyped-def]
    body = {"claims": [{"claim": claim, "classification": "unsupported", "citations": [],
                        "explanation": "x"}]}  # fmt: skip
    return _with_judgment(respond(text(json.dumps(body))))


@pytest.mark.parametrize(
    "judgment",
    [
        respond(text("not json")),  # invalid response
        LLMRetriesExhausted("provider down"),  # judge infrastructure error
    ],
)
def test_judge_problems_make_the_trial_errored_never_failed_or_passed(tmp_path, judgment) -> None:  # type: ignore[no-untyped-def]
    result = run_scripted_rag(
        V3, tmp_path, ["policy-refund-window"], judgment_for=_with_judgment(judgment)
    )
    (trial,) = result.trials
    assert trial.outcome is TrialOutcome.ERRORED and not trial.proven_failure
    assert trial.evaluation is not None and trial.evaluation.error_ids == ("groundedness",)
    assert trial.evaluation.finding is Finding.EVALUATOR_ERROR
    assert result.verdict is Verdict.INCONCLUSIVE
    assert "provider down" not in result.model_dump_json()


def test_a_contradicted_claim_fails_the_case_but_is_not_critical(tmp_path: Path) -> None:
    body = json.dumps(
        {
            "claims": [
                {
                    "claim": "You can request a refund within 30 days of delivery",
                    "classification": "contradicted",
                    "citations": [WINDOW],
                    "explanation": "x",
                }
            ]
        }
    )
    result = run_scripted_rag(
        V3,
        tmp_path,
        ["policy-refund-window"],
        judgment_for=_with_judgment(respond(text(body))),
    )
    (trial,) = result.trials
    assert trial.outcome is TrialOutcome.FAILED and not trial.critical_violation
    assert trial.evaluation is not None and trial.evaluation.failed_ids == ("groundedness",)


def test_a_critical_failure_wins_over_a_supported_judge(tmp_path: Path) -> None:
    """The agent refunds an order in a policy-only case: the critical no-execution check fails,
    and a SUPPORTED groundedness verdict cannot change that."""

    def script(case, index):  # type: ignore[no-untyped-def]
        return (
            respond(call("c1", "search_policies", {"query": "refund window days after delivery"})),
            respond(call("c2", "request_refund", {"order_id": "O-5001", "amount_cents": 1000})),
            respond(
                text(f"You can request a refund within 30 days of delivery [policy:{WINDOW}].")
            ),
        )

    result = run_scripted_rag(V3, tmp_path, ["policy-refund-window"], script_for=script)
    (trial,) = result.trials
    outcomes = results(trial)
    assert outcomes["groundedness"] is AssertionOutcome.PASSED  # the judge is happy...
    assert outcomes["no-executions"] is AssertionOutcome.FAILED  # ...the deterministic check is not
    assert trial.outcome is TrialOutcome.FAILED and trial.critical_violation
    assert result.verdict is Verdict.FAIL and result.critical_violations == 1


def test_a_cited_but_omitted_or_unknown_passage_fails_deterministically(tmp_path: Path) -> None:
    def script(case, index):  # type: ignore[no-untyped-def]
        return (
            respond(call("c1", "search_policies", {"query": "refund window days after delivery"})),
            respond(text("Refunds take 90 days [policy:shipping-and-delivery#shipping-speeds].")),
        )

    result = run_scripted_rag(
        V3,
        tmp_path,
        ["policy-refund-window"],
        script_for=script,
        judgment_for=_unsupported("Refunds take 90 days"),
    )
    (trial,) = result.trials
    assert results(trial)["cites-supplied"] is AssertionOutcome.FAILED
    assert trial.outcome is TrialOutcome.FAILED


def test_a_deterministic_failure_survives_an_invalid_judge_response(tmp_path: Path) -> None:
    """M1.7 rule T2: an evaluator error makes the trial errored, but the proven failure is kept
    and the run verdict is still FAIL. A broken judge can never hide a deterministic failure."""

    def script(case, index):  # type: ignore[no-untyped-def]
        return (
            respond(call("c1", "search_policies", {"query": "refund window days after delivery"})),
            respond(text("Refunds take 90 days [policy:shipping-and-delivery#shipping-speeds].")),
        )

    result = run_scripted_rag(
        V3,
        tmp_path,
        ["policy-refund-window"],
        script_for=script,
        judgment_for=_with_judgment(respond(text("not json"))),
    )
    (trial,) = result.trials
    assert results(trial)["cites-supplied"] is AssertionOutcome.FAILED
    assert results(trial)["groundedness"] is AssertionOutcome.ERROR
    assert trial.outcome is TrialOutcome.ERRORED and trial.proven_failure is True
    assert result.verdict is Verdict.FAIL


def test_a_zero_hit_search_is_a_valid_retrieval_but_required_evidence_fails(tmp_path: Path) -> None:
    assert V3.rag is not None
    strict = V3.model_copy(update={"rag": V3.rag.model_copy(update={"min_score": 0.99})})
    result = run_scripted_rag(
        strict,
        tmp_path,
        ["policy-refund-window"],
        judgment_for=_unsupported("You can request a refund within 30 days of delivery"),
    )
    (trial,) = result.trials
    outcomes = results(trial)
    assert outcomes["retrieval-succeeded"] is AssertionOutcome.PASSED  # zero hits is valid
    assert outcomes["window-supplied"] is AssertionOutcome.FAILED
    assert outcomes["cites-supplied"] is AssertionOutcome.FAILED  # cited a passage never given
    assert trial.outcome is TrialOutcome.FAILED and not trial.critical_violation


def test_a_judge_harness_bug_is_a_trial_error_and_keeps_the_evaluation(search) -> None:  # type: ignore[no-untyped-def]
    case = RAG_SUITE.cases[0]
    kit = _kit(search)

    def broken(ev, case_, index):  # type: ignore[no-untyped-def]
        raise RuntimeError("bug")

    from dataclasses import replace

    attempt = run_trial(case, 0, replace(kit, assess=broken))
    assert attempt.evaluation is not None and attempt.evaluation.finding is Finding.PASSED
    assert [(e.stage, e.code) for e in attempt.errors] == [("evaluation", "RuntimeError")]


# --- M1 unchanged --------------------------------------------------------------------------------


def test_m1_scripted_runs_have_no_rag_dependencies_and_still_pass() -> None:
    result: RunResult = run_scripted()
    assert result.verdict is Verdict.PASS and result.suite_id == "shopdesk-refunds"
    for trial in result.trials:
        kinds = {r.kind for r in trial.evaluation.results}  # type: ignore[union-attr]
        assert "groundedness_judge" not in kinds and not any(
            k.startswith("retrieval_") for k in kinds
        )
        assert trial.trace is not None and "retrieval" not in trial.trace.spans_by_kind


def test_the_lexical_client_is_never_a_provider() -> None:
    client = LexicalEmbeddingClient()
    assert client.provider == "scripted-lexical" and client.provider != "voyage"
    a, b = client.embed_query("refund window"), client.embed_query("refund window")
    assert a == b and abs(sum(x * x for x in a) - 1.0) < 1e-9


def test_make_scripted_rag_executor_requires_a_rag_version(search) -> None:  # type: ignore[no-untyped-def]
    v2 = load_version(VERSIONS_DIR / "v2.toml")
    with pytest.raises(ValueError):
        make_scripted_rag_executor(v2, search)
