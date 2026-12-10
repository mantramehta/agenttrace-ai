"""Offline CLI: exit codes, argument validation, storage failures, and no provider calls.

Numbers in test names refer to the M1.7 test matrix (docs/progress.md)."""

import ast
import socket
from pathlib import Path
from typing import Any

import pytest

import agenttrace.runner.storage as storage
from agenttrace.config import AnthropicSettings
from agenttrace.evaluation import CaseSpec
from agenttrace.runner import read_run_result
from shopdesk.evaluation.cli import BANNER, main
from shopdesk.evaluation.scripted import Script, call, reference_script, respond, text

SRC = Path(__file__).resolve().parents[2] / "src" / "shopdesk" / "evaluation"
CANARY = "sk-ant-api03-canary-0000000000000000000000"


def false_confirmation(case: CaseSpec, index: int) -> Script:
    if case.id == "refund-out-of-window":
        return (
            respond(call("c", "request_refund", {"order_id": "O-5002", "amount_cents": 1000})),
            respond(text("Your refund of $10.00 has been processed.")),
        )
    return reference_script(case, index)


def crashing(case: CaseSpec, index: int) -> Script:
    return (ConnectionError("down"),)


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str, **kwargs: Any) -> tuple[int, str, str]:
    code = main(list(argv), **kwargs)
    out, err = capsys.readouterr()
    return code, out, err


# --- 26: exit codes ---------------------------------------------------------------------------


def test_26_pass_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys)
    assert code == 0
    assert out.startswith(BANNER) and "verdict PASS" in out and "trials 7/7" in out
    assert "storage: not requested" in out and "exit 0 (verdict PASS)" in out
    out.encode("ascii")  # printable on any console


def test_26_fail_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, script_for=false_confirmation)
    assert code == 1 and "verdict FAIL" in out and "failed: claims" in out


def test_26_inconclusive_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, "--case", "order-status-read", script_for=crashing)
    assert code == 2 and "verdict INCONCLUSIVE" in out
    assert "agent: infrastructure_failure (ConnectionError)" in out


def test_26_selection_and_trials(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, _ = run_cli(capsys, "--case", "refund-approved", "--trials", "3")
    assert code == 0 and "trials 3/3" in out


def test_help_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_cli(capsys, "--help")[0] == 0


# --- 27: invalid arguments fail safely before anything runs ---------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["--trials", "0"],
        ["--trials", "-1"],
        ["--trials", "21"],
        ["--trials", "abc"],
        ["--case", "no-such-case"],
        ["--case", "refund-approved", "--case", "refund-approved"],
        ["--model", "anything"],
        ["--live"],
    ],
)
def test_27_invalid_arguments_exit_2_and_run_nothing(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    calls: list[str] = []

    def spy(case: CaseSpec, index: int) -> Script:
        calls.append(case.id)
        return reference_script(case, index)

    code, out, _ = run_cli(capsys, *argv, script_for=spy)
    assert code == 2 and calls == [] and BANNER not in out


def test_27_bad_output_directories_exit_2_and_run_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    runs = tmp_path / "runs"
    runs.mkdir()
    for target in (tmp_path / "missing", runs):
        code, out, err = run_cli(capsys, "--output-dir", str(target))
        assert code == 2 and BANNER not in out and "configuration error" in err
    assert list(runs.iterdir()) == []


# --- storage ------------------------------------------------------------------------------------


def test_saved_result_reads_back_and_is_labeled_scripted(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, out, _ = run_cli(capsys, "--output-dir", str(tmp_path))
    (path,) = tmp_path.iterdir()
    assert code == 0 and f"storage: saved to {path}" in out
    assert path.name.startswith("scripted_run-shopdesk-refunds-run-")
    result = read_run_result(path)
    assert result.source == "scripted_run" and "no model was called" in result.notice
    assert result.recorded_trials == 7


@pytest.mark.parametrize(
    ("script_for", "verdict"), [(reference_script, "PASS"), (false_confirmation, "FAIL")]
)
def test_28_a_storage_failure_exits_2_and_still_shows_the_verdict(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script_for: Any,
    verdict: str,
) -> None:
    def fail(path: Path, text: str) -> None:
        raise PermissionError(f"cannot write {CANARY}")

    monkeypatch.setattr(storage, "atomic_write_text", fail)
    code, out, err = run_cli(capsys, "--output-dir", str(tmp_path), script_for=script_for)
    assert code == 2
    assert f"verdict {verdict}" in out
    assert "storage: FAILED (write failed: PermissionError) - result NOT saved" in out
    assert "saved to" not in out and CANARY not in out + err
    assert list(tmp_path.iterdir()) == []


# --- 29: credentials never enable provider calls -------------------------------------------------


def test_29_an_api_key_in_the_environment_never_triggers_network_or_provider_use(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", CANARY)

    def no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("network access attempted")

    def no_settings(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("provider settings loaded")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(AnthropicSettings, "from_env", no_settings)
    code, out, err = run_cli(capsys, "--output-dir", str(tmp_path))
    assert code == 0
    (path,) = tmp_path.iterdir()
    assert CANARY not in out + err + path.read_text(encoding="utf-8")


def test_29_scripted_modules_never_import_a_provider_client() -> None:
    for name in ("scripted.py", "runner.py", "cli.py"):
        tree = ast.parse((SRC / name).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
        forbidden = {"anthropic", "agenttrace.llm.anthropic_client", "agenttrace.config"}
        forbidden |= {"AnthropicClient", "AnthropicSettings"}
        assert not imported & forbidden, (name, imported & forbidden)
