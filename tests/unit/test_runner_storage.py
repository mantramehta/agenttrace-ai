"""Redacted, atomic JSON persistence (all writes under pytest's tmp_path).

Numbers in test names refer to the M1.7 test matrix (docs/progress.md)."""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from test_runner_models import NOW, RUN_ID, run, trial

import agenttrace.runner.storage as storage
from agenttrace.evaluation import AssertionResult, CaseEvaluation, ExecutionSummary, Finding
from agenttrace.evaluation.models import AssertionOutcome
from agenttrace.redaction import TRUNCATED_DEPTH, SanitizationError, sanitize
from agenttrace.runner import (
    RunResult,
    StorageError,
    StoragePolicyError,
    TrialAttempt,
    TrialResult,
    Verdict,
    atomic_write_text,
    check_destination,
    read_run_result,
    write_run_result,
)
from agenttrace.runner.models import SCHEMA_VERSION

CANARY = "canary-secret-7f3a9c21"


def evaluation_with(case_id: str, *, explanation: str = "ok", actual: Any = None) -> CaseEvaluation:
    result = AssertionResult(
        assertion_id="a",
        kind="k",
        critical=False,
        outcome=AssertionOutcome.PASSED,
        explanation=explanation,
        actual=actual,
    )
    return CaseEvaluation(
        case_id=case_id,
        finding=Finding.PASSED,
        critical_violation=False,
        results=(result,),
        failed_ids=(),
        insufficient_ids=(),
        error_ids=(),
        execution=ExecutionSummary(
            complete=True,
            infrastructure_failure=None,
            agent_status="completed",
            source="scripted_run",
        ),
    )


def result_with(**kwargs: Any) -> RunResult:
    t = TrialResult.from_attempt(
        "case-a", 0, TrialAttempt(evaluation=evaluation_with("case-a", **kwargs))
    )
    return run([t], ("case-a",))


def simple() -> RunResult:
    return run([trial("case-a"), trial("case-b")], ("case-a", "case-b"))


def temp_files(directory: Path) -> list[Path]:
    return [p for p in directory.iterdir() if p.name.endswith(".tmp")]


# --- 21: write, read back, schema -----------------------------------------------------------------


def test_21_write_and_read_back_round_trip(tmp_path: Path) -> None:
    result = simple()
    path = write_run_result(result, tmp_path)
    assert path.parent == tmp_path
    assert path.name == f"scripted_run-toy-{RUN_ID}.json"
    assert read_run_result(path) == result
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == SCHEMA_VERSION == 1
    assert data["verdict"] == "PASS" and data["source"] == "scripted_run"
    assert temp_files(tmp_path) == []


def test_21_tampered_or_cut_files_do_not_read_back(tmp_path: Path) -> None:
    path = write_run_result(simple(), tmp_path)
    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    tampered = tmp_path / "tampered.json"
    tampered.write_text(json.dumps({**data, "verdict": "FAIL"}), encoding="utf-8")
    with pytest.raises(ValidationError):
        read_run_result(tampered)
    cut = tmp_path / "cut.json"
    cut.write_text(text[: len(text) // 2], encoding="utf-8")
    with pytest.raises(ValidationError):
        read_run_result(cut)
    unknown = tmp_path / "v2.json"
    unknown.write_text(json.dumps({**data, "schema_version": 2}), encoding="utf-8")
    with pytest.raises(ValidationError):
        read_run_result(unknown)


def test_existing_result_files_are_never_overwritten(tmp_path: Path) -> None:
    result = simple()
    path = write_run_result(result, tmp_path)
    before = path.read_bytes()
    with pytest.raises(StorageError):
        write_run_result(result, tmp_path)
    assert path.read_bytes() == before


def test_a_missing_output_directory_is_a_storage_error(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="does not exist"):
        write_run_result(simple(), tmp_path / "missing")


# --- 22/23: atomic replacement and temp cleanup --------------------------------------------------


def _raise(exc: BaseException) -> Any:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise exc

    return fail


@pytest.mark.parametrize(
    ("target", "exc"),
    [
        ("replace", PermissionError("locked")),
        ("fsync", OSError("disk full")),
        ("fsync", KeyboardInterrupt()),
    ],
)
def test_22_23_failed_publication_keeps_the_old_file_and_leaves_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str, exc: BaseException
) -> None:
    path = write_run_result(simple(), tmp_path)
    before = path.read_bytes()
    monkeypatch.setattr(storage.os, target, _raise(exc))
    with pytest.raises(type(exc)):
        atomic_write_text(path, "{not json")
    monkeypatch.undo()
    assert path.read_bytes() == before
    assert read_run_result(path).verdict is Verdict.PASS
    assert temp_files(tmp_path) == []


def test_22_a_failed_write_of_a_new_result_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage.os, "replace", _raise(PermissionError(f"C:\\{CANARY}\\locked")))
    with pytest.raises(StorageError) as info:
        write_run_result(simple(), tmp_path)
    assert str(info.value) == "write failed: PermissionError"  # type name only, no OS text
    assert list(tmp_path.iterdir()) == []


def test_atomic_write_replaces_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    path.write_text("old", encoding="utf-8")
    atomic_write_text(path, "new")
    assert path.read_text(encoding="utf-8") == "new" and temp_files(tmp_path) == []


# --- 24: redaction happens before any write ------------------------------------------------------


def test_24_known_secrets_never_reach_the_file(tmp_path: Path) -> None:
    result = result_with(explanation=f"the key {CANARY} appeared here")
    path = write_run_result(result, tmp_path, known_secrets=(CANARY,))
    text = path.read_text(encoding="utf-8")
    assert CANARY not in text and "[REDACTED]" in text
    assert read_run_result(path).verdict is Verdict.PASS


def test_24_only_sanitized_text_is_ever_handed_to_the_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[str] = []
    monkeypatch.setattr(storage, "atomic_write_text", lambda path, text: written.append(text))
    write_run_result(result_with(explanation=f"x {CANARY}"), tmp_path, known_secrets=(CANARY,))
    assert len(written) == 1 and CANARY not in written[0]


def test_24_a_redaction_failure_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "sanitize", _raise(SanitizationError("sanitization failed")))
    with pytest.raises(StorageError, match="redaction failed"):
        write_run_result(simple(), tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_a_result_that_redaction_makes_invalid_is_refused(tmp_path: Path) -> None:
    # The case id itself is (absurdly) a known secret: the redacted copy is no longer a valid
    # result, so nothing is published rather than a file that cannot be read back.
    result = run([trial("case-alpha")], ("case-alpha",))
    with pytest.raises(StorageError, match="not a valid run result"):
        write_run_result(result, tmp_path, known_secrets=("case-alpha",))
    assert list(tmp_path.iterdir()) == []


# --- 25: scripted results can never land under runs/ ---------------------------------------------


@pytest.mark.parametrize("parts", [("runs",), ("RUNS",), ("runs", "nested"), ("x", "Runs", "y")])
def test_25_scripted_results_may_not_be_written_under_runs(
    tmp_path: Path, parts: tuple[str, ...]
) -> None:
    target = tmp_path.joinpath(*parts)
    target.mkdir(parents=True)
    with pytest.raises(StoragePolicyError):
        write_run_result(simple(), target)
    assert list(target.iterdir()) == []


def test_25_the_runs_guard_applies_only_to_non_provider_sources(tmp_path: Path) -> None:
    check_destination("provider_run", tmp_path / "runs")  # reserved for real-model results
    with pytest.raises(StoragePolicyError):
        check_destination("scripted_run", tmp_path / "runs")
    check_destination("scripted_run", tmp_path / "runs-archive")  # only an exact component


# --- 35: sanitizer limits ------------------------------------------------------------------------


def test_35_the_largest_allowed_run_is_stored_without_any_truncation(tmp_path: Path) -> None:
    from test_runner_models import passing, toy_suite

    from agenttrace.runner import run_suite

    result = run_suite(
        toy_suite(25), case_ids=None, trials=20, execute=passing, source="scripted_run", notice=""
    )
    assert result.recorded_trials == 500
    payload = sanitize(result)
    assert payload == result.model_dump(mode="json")  # nothing redacted, cut or marked
    path = write_run_result(result, tmp_path)
    assert read_run_result(path) == result


def _nested(depth: int) -> Any:
    value: Any = "leaf"
    for _ in range(depth):
        value = [value]
    return value


def test_35_structurally_truncated_results_are_refused(tmp_path: Path) -> None:
    deep = result_with(actual=_nested(15))  # would cross the sanitizer's depth limit
    assert TRUNCATED_DEPTH in json.dumps(sanitize(deep))
    with pytest.raises(StorageError, match="exceeds sanitizer limits"):
        write_run_result(deep, tmp_path)
    wide = result_with(actual=list(range(501)))  # more items than the sanitizer keeps
    with pytest.raises(StorageError, match="exceeds sanitizer limits"):
        write_run_result(wide, tmp_path)
    assert list(tmp_path.iterdir()) == []
    ok = result_with(actual=_nested(8))  # well within the budget
    assert read_run_result(write_run_result(ok, tmp_path)) == ok


def test_run_ids_cannot_be_mangled_by_redaction_patterns() -> None:
    assert sanitize(RUN_ID) == RUN_ID
    assert os.sep not in RUN_ID
    assert NOW.tzinfo is not None
