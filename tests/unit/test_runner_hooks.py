"""The M1.8 additive runner hook (`on_trial`) and the redacted-JSON writer."""

import json
from pathlib import Path
from typing import Any

import pytest

import agenttrace.runner.storage as storage
from agenttrace.runner import StorageError, TrialResult, run_suite, write_sanitized_json
from shopdesk.evaluation import REFUND_SUITE
from shopdesk.evaluation.runner import SCRIPTED_NOTICE, SOURCE, make_scripted_executor, run_scripted

CANARY = "sk-ant-api03-hook-canary-00000000000000"


def run(**kwargs: Any):
    return run_suite(
        REFUND_SUITE,
        case_ids=["refund-approved", "order-status-read"],
        trials=2,
        execute=make_scripted_executor(),
        source=SOURCE,
        notice=SCRIPTED_NOTICE,
        **kwargs,
    )


def test_on_trial_sees_every_trial_once_in_planned_order() -> None:
    seen: list[TrialResult] = []
    result = run(on_trial=seen.append)
    assert [(t.case_id, t.trial_index) for t in seen] == [
        ("refund-approved", 0),
        ("refund-approved", 1),
        ("order-status-read", 0),
        ("order-status-read", 1),
    ]
    assert tuple(seen) == result.trials


def test_a_failing_checkpoint_aborts_the_run_instead_of_continuing() -> None:
    seen: list[str] = []

    def hook(trial: TrialResult) -> None:
        seen.append(f"{trial.case_id}/{trial.trial_index}")
        if len(seen) == 2:
            raise OSError("disk full")

    with pytest.raises(OSError):
        run(on_trial=hook)
    assert seen == ["refund-approved/0", "refund-approved/1"]  # nothing after the failure


def test_without_a_hook_the_result_is_unchanged() -> None:
    def comparable(result: Any) -> Any:
        return [t.model_dump(exclude={"trace": {"trace_id"}}) for t in result.trials]

    assert comparable(run()) == comparable(run(on_trial=lambda t: None))
    assert run_scripted().verdict.value == "PASS"


# --- write_sanitized_json ----------------------------------------------------------------------


def test_it_redacts_a_known_secret_and_writes_atomically(tmp_path: Path) -> None:
    path = tmp_path / "a.json"
    truncated = write_sanitized_json(
        {"note": f"key {CANARY} here", "api_key": "hunter2hunter2", "n": 1},
        path,
        known_secrets=(CANARY,),
    )
    text = path.read_text(encoding="utf-8")
    assert truncated is False and CANARY not in text and "hunter2" not in text
    assert json.loads(text) == {"note": "key [REDACTED] here", "api_key": "[REDACTED]", "n": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["a.json"]  # no temp file left


def test_it_flags_truncation_and_can_write_the_flag_into_the_file(tmp_path: Path) -> None:
    payload = {"items": list(range(600))}
    assert write_sanitized_json(payload, tmp_path / "a.json", truncation_key="truncated") is True
    saved = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    assert saved["truncated"] is True and len(saved["items"]) == 501
    assert write_sanitized_json({"x": 1}, tmp_path / "b.json", truncation_key="truncated") is False
    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["truncated"] is False


def test_it_never_overwrites_and_needs_an_existing_directory(tmp_path: Path) -> None:
    write_sanitized_json({"x": 1}, tmp_path / "a.json")
    with pytest.raises(StorageError, match="overwrite"):
        write_sanitized_json({"x": 2}, tmp_path / "a.json")
    assert json.loads((tmp_path / "a.json").read_text(encoding="utf-8")) == {"x": 1}
    with pytest.raises(StorageError, match="does not exist"):
        write_sanitized_json({}, tmp_path / "missing" / "a.json")


def test_redaction_failure_writes_nothing(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="redaction failed"):
        write_sanitized_json({"x": 1}, tmp_path / "a.json", known_secrets=("short",))
    assert list(tmp_path.iterdir()) == []


def test_a_write_failure_reports_only_the_type_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path, text: str) -> None:
        raise PermissionError(f"cannot write {CANARY}")

    monkeypatch.setattr(storage, "atomic_write_text", fail)
    with pytest.raises(StorageError) as info:
        write_sanitized_json({"x": 1}, tmp_path / "a.json")
    assert str(info.value) == "write failed: PermissionError" and CANARY not in str(info.value)
    assert list(tmp_path.iterdir()) == []
