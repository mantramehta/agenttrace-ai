"""Import layer without a database (M3.4): discovery, validation, mapping, CLI --validate-only.

Synthetic fixtures only (persistence_fixtures.py), in tmp_path. The conftest network guard is
active, and no provider client is ever constructed by the import code.
"""

import ast
import io
import json
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from persistence_fixtures import CONFIG_SHA, Spec, build_run, edit_json, fingerprint

from agenttrace.persistence import ImportRejected, map_run, read_run_directory, validate_run
from agenttrace.persistence.cli import main
from agenttrace.persistence.mapping import RunRows
from agenttrace.redaction import TRUNCATED_ITEMS

ROOT = Path(__file__).resolve().parents[2]
RAG = Spec(
    rag=True,
    cases=("case-a", "case-b", "case-c"),
    trials=2,
    setup_errors=("case-b--t1",),
    failed=("case-a--t0",),
    no_judge=("case-c--t0",),
    unpriced=("case-c--t1",),
    unreported_tokens=("case-a--t1",),
)


def rows_for(run_dir: Path) -> RunRows:
    return map_run(validate_run(read_run_directory(run_dir)))


def rejected(run_dir: Path, match: str) -> None:
    with pytest.raises(ImportRejected, match=match):
        rows_for(run_dir)


def by_key(rows: RunRows, table: str) -> dict[Any, dict[str, Any]]:
    batch = getattr(rows, table)
    if table == "trials":
        return {(r["case_id"], r["trial_index"]): r for r in batch}
    return {(*r["trial_key"], r.get("assertion_id", r.get("kind"))): r for r in batch}


# --- complete runs ---


def test_a_complete_non_rag_run_maps_every_table(tmp_path: Path) -> None:
    rows = rows_for(build_run(tmp_path))
    assert rows.counts() == {
        "trials": 2, "traces": 2, "spans": 6, "assertion_results": 4, "judge_results": 0,
    }  # fmt: skip
    assert rows.run["verdict"] == "PASS" and rows.run["status"] == "completed"
    assert rows.run["judge_cost_known_usd"] is None  # no judge summary: NULL, not zero
    assert rows.run["embedding_cost_upper_usd"] is None
    assert set(rows.run["cost_summaries"]) == {"agent"}
    assert [c["case_id"] for c in rows.run_cases] == ["case-a", "case-b"]
    assert rows.agent_version == {
        "config_sha256": CONFIG_SHA,
        "version": "vx",
        "model": "synthetic-model",
        "effort": "low",
        # identity settings only: caps and git sha stay with the run's manifest
        "settings": {
            "model": "synthetic-model",
            "effort": "low",
            "max_output_tokens": 4096,
            "max_input_tokens": 40000,
            "max_llm_turns": 6,
            "max_tool_calls": 8,
        },
    }
    assert rows.run["git_sha"] == "cd" * 20 and rows.run["manifest"]["plan"]["cap_usd"] == "0.10"


def test_a_rag_run_with_errored_failed_unjudged_and_unpriced_trials(tmp_path: Path) -> None:
    rows = rows_for(build_run(tmp_path, RAG))
    trials = by_key(rows, "trials")
    assert len(trials) == 6 and rows.run["verdict"] == "FAIL"
    # deterministic outcomes are copied, never altered by the judge
    assert trials[("case-a", 0)]["outcome"] == "failed"
    assert trials[("case-a", 0)]["critical_violation"] is True
    # setup-refused trial: kept, no record, no trace, no evaluation
    errored = trials[("case-b", 1)]
    assert errored["outcome"] == "errored" and errored["finding"] is None
    assert errored["errors"] == [{"stage": "setup", "code": "budget_exhausted"}]
    assert errored["evidence"] is None and errored["evidence_truncated"] is None
    assert not [t for t in rows.traces if t["trial_key"] == ("case-b", 1)]
    # agent and judge traces of one trial are separate rows with their own ids
    roles = sorted(t["role"] for t in rows.traces if t["trial_key"] == ("case-a", 0))
    assert roles == ["agent", "judge"]
    # the unjudged trial has no judge row and no judge trace
    assert ("case-c", 0, "groundedness") not in by_key(rows, "judge_results")
    assert [t["role"] for t in rows.traces if t["trial_key"] == ("case-c", 0)] == ["agent"]
    assert set(rows.run["cost_summaries"]) == {"agent", "judge", "embedding"}
    assert rows.agent_version["settings"]["rag"]["judge_model"] == "synthetic-judge-model"


def test_known_zero_versus_unknown_null(tmp_path: Path) -> None:
    rows = rows_for(build_run(tmp_path, RAG))
    trials = by_key(rows, "trials")
    assert trials[("case-a", 0)]["agent_cost_usd"] == Decimal("0.0000150")
    assert trials[("case-b", 1)]["agent_cost_usd"] == Decimal(0)  # nothing was sent: known zero
    assert trials[("case-c", 1)]["agent_cost_usd"] is None  # an unpriced call: unknown
    judges = by_key(rows, "judge_results")
    assert judges[("case-a", 1, "groundedness")]["output_tokens"] is None  # not reported
    assert judges[("case-a", 1, "groundedness")]["input_tokens"] == 300
    assert judges[("case-a", 0, "groundedness")]["cost_usd"] == Decimal("0.0000070")
    assert rows.run["agent_cost_complete"] is False
    assert rows.run["agent_cost_known_usd"] < rows.run["agent_cost_upper_usd"]
    assert all(isinstance(t["agent_cost_usd"], Decimal | None) for t in rows.trials)


def test_assertions_are_mapped_exactly(tmp_path: Path) -> None:
    rows = rows_for(build_run(tmp_path, RAG))
    a = by_key(rows, "assertion_results")[("case-a", 0, "no-executions")]
    assert (a["position"], a["kind"], a["critical"], a["outcome"]) == (
        1, "refund_executions", True, "failed",
    )  # fmt: skip
    assert a["expected"] == [] and a["actual"] == [{"amount_cents": 1000}]
    assert a["evidence"] == [{"kind": "refund_execution", "id": "1"}]
    assert by_key(rows, "assertion_results")[("case-a", 0, "status")]["actual"] == "completed"


def test_trace_and_span_hierarchy_keeps_ids_and_order(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    record = json.loads((run_dir / "trials" / "case-a--t0.json").read_text(encoding="utf-8"))
    rows = rows_for(run_dir)
    trace = next(t for t in rows.traces if t["trial_key"] == ("case-a", 0))
    assert str(trace["trace_id"]) == record["trace"]["trace_id"]
    spans = [s for s in rows.spans if s["trace_id"] == trace["trace_id"]]
    assert [str(s["span_id"]) for s in spans] == [s["span_id"] for s in record["trace"]["spans"]]
    assert [s["seq"] for s in spans] == [0, 1, 2]
    assert spans[0]["parent_span_id"] is None
    assert {s["parent_span_id"] for s in spans[1:]} == {spans[0]["span_id"]}
    assert spans[2]["output"] is None  # recorded as null: stored as SQL NULL, not invented
    assert spans[1]["output"] == {"text": "synthetic output", "score": 0.5}


def test_trial_evidence_keeps_everything_not_stored_elsewhere(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path, RAG)
    record = json.loads((run_dir / "trials" / "case-a--t0.json").read_text(encoding="utf-8"))
    evidence = by_key(rows_for(run_dir), "trials")[("case-a", 0)]["evidence"]
    moved = {"trace", "judge_trace", "groundedness", "evaluation", "truncated"}
    assert set(evidence) == set(record) - moved
    assert evidence["evidence"]["nested"] == {"a": [1, 2.5]}
    assert evidence["calls"] == record["calls"] and evidence["ledger"] == record["ledger"]


# --- required evidence ---


@pytest.mark.parametrize("name", ["manifest.json", "cost.json"])
def test_missing_required_files_are_rejected(tmp_path: Path, name: str) -> None:
    run_dir = build_run(tmp_path)
    (run_dir / name).unlink()
    rejected(run_dir, f"missing required file: {name}")


def test_a_missing_run_result_is_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    next(run_dir.glob("provider_run-*.json")).unlink()
    rejected(run_dir, "missing required file: the run result")


@pytest.mark.parametrize("name", ["judge_cost.json", "embedding_cost.json"])
def test_rag_runs_require_their_cost_files(tmp_path: Path, name: str) -> None:
    run_dir = build_run(tmp_path, RAG)
    (run_dir / name).unlink()
    rejected(run_dir, f"missing required file: {name}")


def test_a_non_rag_run_needs_no_judge_or_rag_files(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    assert not (run_dir / "judge_cost.json").exists()
    assert rows_for(run_dir).judge_results == ()


def test_a_missing_trial_record_is_never_replaced_by_the_summary(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    (run_dir / "trials" / "case-a--t0.json").unlink()
    rejected(run_dir, r"missing required file: trials/case-a--t0\.json")


def test_a_partial_record_is_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    full = run_dir / "trials" / "case-a--t0.json"
    full.rename(run_dir / "trials" / "case-a--t0.fallback.json")
    rejected(run_dir, "partial trial record")


def test_unexpected_files_are_rejected_not_ignored(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    (run_dir / "notes.json").write_text("{}", encoding="utf-8")
    rejected(run_dir, "unexpected JSON file")
    (run_dir / "notes.json").unlink()
    (run_dir / "trials" / "readme.txt").write_text("x", encoding="utf-8")
    rejected(run_dir, "unexpected entry in trials/")


# --- malformed, contradictory, truncated ---


def test_malformed_json_is_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    (run_dir / "cost.json").write_text("{not json", encoding="utf-8")
    rejected(run_dir, "not valid JSON: cost.json")
    (run_dir / "cost.json").write_text('{"a": NaN}', encoding="utf-8")
    rejected(run_dir, "not valid JSON: cost.json")


def test_a_hand_edited_verdict_is_rejected_by_the_result_model(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path, Spec(failed=("case-a--t0",)))
    edit_json(next(run_dir.glob("provider_run-*.json")), lambda r: r.update(verdict="PASS"))
    rejected(run_dir, "invalid run result")


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda r: r.update(config_sha256="ef" * 32), "config_sha256 differs"),
        (lambda r: r.update(version="other"), "version differs"),
        (lambda r: r.update(run_id="run-20261201t100000z-ffffffff"), "run_id differs"),
        (lambda r: r["evaluation"]["results"][0].update(outcome="failed"), "invalid|differs"),
        (lambda r: r["evaluation"].update(finding="inconclusive"), "evaluation differs"),
        (lambda r: r.update(errors=[{"stage": "trace", "code": "x"}]), "errors differ"),
        (lambda r: r["calls"][0]["cost"].update(usd="0.9"), "cost records differ"),
        (lambda r: r["trace"]["spans"].pop(), "trace differs from the result"),
        (lambda r: r.update(trace=None), "has no trace"),
        (lambda r: r.pop("truncated"), "missing truncation flag"),
        (lambda r: r.update(groundedness={"status": "assessed"}), "judge evidence in a run"),
    ],
)
def test_contradictory_trial_records_are_rejected(tmp_path: Path, change: Any, match: str) -> None:
    run_dir = build_run(tmp_path)
    edit_json(run_dir / "trials" / "case-a--t0.json", change)
    rejected(run_dir, match)


def test_span_parent_in_another_trace_is_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    other = json.loads((run_dir / "trials" / "case-b--t0.json").read_text(encoding="utf-8"))
    foreign_parent = other["trace"]["spans"][0]["span_id"]
    edit_json(
        run_dir / "trials" / "case-a--t0.json",
        lambda r: r["trace"]["spans"][1].update(parent_span_id=foreign_parent),
    )
    rejected(run_dir, "span parent outside this trace")


def test_span_ids_reused_across_traces_are_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    other = json.loads((run_dir / "trials" / "case-b--t0.json").read_text(encoding="utf-8"))
    # Same trace shape is kept for the summary; only the third span's id is duplicated.
    edit_json(
        run_dir / "trials" / "case-a--t0.json",
        lambda r: r["trace"]["spans"][2].update(span_id=other["trace"]["spans"][2]["span_id"]),
    )
    rejected(run_dir, "span id reused")


def test_a_span_cycle_is_rejected(tmp_path: Path) -> None:
    from agenttrace.persistence.validate import check_trace_integrity
    from agenttrace.tracing.models import Trace

    run_dir = build_run(tmp_path)
    raw = json.loads((run_dir / "trials" / "case-a--t0.json").read_text(encoding="utf-8"))
    spans = raw["trace"]["spans"]
    spans[0]["parent_span_id"], spans[1]["parent_span_id"] = (
        spans[1]["span_id"],
        spans[0]["span_id"],
    )
    with pytest.raises(ImportRejected, match="cycle"):
        check_trace_integrity(Trace.model_validate(raw["trace"]), "t", set())


def test_judge_trace_without_judge_result_is_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path, RAG)
    edit_json(
        run_dir / "trials" / "case-c--t0.json",
        lambda r: r.update(judge_trace=json.loads(
            (run_dir / "trials" / "case-a--t0.json").read_text(encoding="utf-8"))["judge_trace"]),
    )  # fmt: skip
    rejected(run_dir, "judge trace without a judge result")


def test_judge_request_must_match_its_cost_records(tmp_path: Path) -> None:
    """The judge result says a request was made, but no cost record of it exists anywhere."""
    run_dir = build_run(tmp_path, RAG)
    key = "case-a--t0--judge"
    edit_json(run_dir / "trials" / "case-a--t0.json", lambda r: r.update(judge_calls=[]))
    edit_json(
        run_dir / "judge_cost.json",
        lambda s: s.update(calls=[c for c in s["calls"] if c["trial_key"] != key]),
    )
    rejected(run_dir, "judge request record does not match the judge result")


def test_truncated_trace_is_rejected_but_truncated_domain_evidence_is_kept(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    path = run_dir / "trials" / "case-a--t0.json"
    edit_json(path, lambda r: r["trace"]["attributes"].update({TRUNCATED_ITEMS: 3}))
    rejected(run_dir, "truncated")

    run_dir = build_run(tmp_path / "second")
    path = run_dir / "trials" / "case-a--t0.json"
    edit_json(path, lambda r: r.update(truncated=True, ledger={TRUNCATED_ITEMS: 7}))
    trial = by_key(rows_for(run_dir), "trials")[("case-a", 0)]
    assert trial["evidence_truncated"] is True and trial["evidence"]["ledger"] == {
        TRUNCATED_ITEMS: 7
    }


def test_scripted_runs_are_refused_by_policy(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    edit_json(run_dir / "manifest.json", lambda m: m.update(source="scripted_run"))
    rejected(run_dir, "only provider_run evidence is imported")


def test_manifest_and_result_must_agree(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    edit_json(run_dir / "manifest.json", lambda m: m["plan"].update(case_ids=["case-b", "case-a"]))
    rejected(run_dir, "planned cases differ")


def test_a_trial_record_for_an_unrecorded_trial_is_rejected(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path, Spec(setup_errors=("case-b--t0",)))
    src = run_dir / "trials" / "case-a--t0.json"
    (run_dir / "trials" / "case-b--t0.json").write_bytes(src.read_bytes())
    rejected(run_dir, "case_id differs|evaluation differs")


# --- CLI, safety ---


def test_cli_validate_only_never_needs_a_database(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    before = fingerprint(run_dir)
    out, err = io.StringIO(), io.StringIO()
    assert main([str(run_dir), "--validate-only"], environ={}, out=out, err=err) == 0
    assert out.getvalue().startswith("valid: run-20261201t100000z-a1b2c3d4 (2 trials")
    assert fingerprint(run_dir) == before


def test_cli_rejection_exit_code_and_no_evidence_in_message(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    secret = "very-sensitive-value-" + uuid.uuid4().hex
    edit_json(run_dir / "trials" / "case-a--t0.json", lambda r: r.update(version=secret))
    err = io.StringIO()
    assert main([str(run_dir)], environ={}, out=io.StringIO(), err=err) == 1
    assert err.getvalue().startswith("rejected:") and secret not in err.getvalue()


def test_cli_without_database_configuration_exits_2_after_validating(tmp_path: Path) -> None:
    err = io.StringIO()
    assert main([str(build_run(tmp_path))], environ={}, out=io.StringIO(), err=err) == 2
    assert "configuration error" in err.getvalue()


def test_validation_messages_never_echo_values(tmp_path: Path) -> None:
    run_dir = build_run(tmp_path)
    secret = "sensitive-" + uuid.uuid4().hex
    edit_json(run_dir / "trials" / "case-a--t0.json", lambda r: r["trace"].update(status=secret))
    with pytest.raises(ImportRejected) as info:
        rows_for(run_dir)
    assert secret not in str(info.value)


def test_import_code_never_imports_shopdesk_or_provider_clients() -> None:
    package = ROOT / "src" / "agenttrace" / "persistence"
    forbidden = (
        "shopdesk",
        "anthropic",
        "agenttrace.llm.anthropic_client",
        "agenttrace.rag.voyage",
    )
    for path in package.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                )
                assert not [n for n in names if n.startswith(forbidden)], (path.name, names)
