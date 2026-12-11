"""The live CLI: explicit authorization, guards before the key, manifest first, safe failures.

Every provider response is hand-written test data served over MockTransport; no socket is opened
and the injected client factory makes every run here a `scripted_run` (except where a test patches
the real factory's name to prove the CLI's default wiring and `provider_run` label offline).
"""

import ast
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from live_helpers import CANARY_KEY, MockProvider, body, refund_flow, usage

import shopdesk.evaluation.live as live_module
import shopdesk.evaluation.live_cli as cli_module
from agenttrace.runner import StorageError, read_run_result
from shopdesk.evaluation.live_cli import authorization_code, main, prepare
from shopdesk.versions import VERSIONS_DIR

FIXED = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
V1 = VERSIONS_DIR / "v1.toml"
SHA = "a" * 40
ARGV = [
    "--version",
    str(V1),
    "--case",
    "refund-approved",
    "--trials",
    "1",
    "--max-cost-usd",
    "0.25",
]


class SpyEnv(dict):
    """An environment that records every variable that is read."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.reads: list[str] = []

    def get(self, key: str, default: Any = None) -> Any:
        self.reads.append(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:
        self.reads.append(key)
        return super().__getitem__(key)


def clean_git() -> tuple[str, bool]:
    return SHA, False


def env_with_key(**extra: str) -> SpyEnv:
    return SpyEnv({"ANTHROPIC_API_KEY": CANARY_KEY, **extra})


def run(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    argv: list[str] | None = None,
    *,
    environ: SpyEnv | None = None,
    provider: MockProvider | None = None,
    **kwargs: Any,
) -> tuple[int, str, str]:
    kwargs.setdefault("git", clean_git)
    kwargs.setdefault("clock", lambda: FIXED)
    kwargs.setdefault("runs_root", tmp_path / "out")
    if provider is not None:
        kwargs["client_factory"] = provider.factory()
    env = environ if environ is not None else env_with_key()
    code = main(argv if argv is not None else ARGV, environ=env, **kwargs)
    out, err = capsys.readouterr()
    return code, out, err


def get_code(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, argv: list[str] | None = None, **kw: Any
) -> str:
    _, out, _ = run(capsys, tmp_path, argv, **kw)
    match = re.search(r"--authorize ([0-9a-f]{12})", out)
    assert match, out
    return match.group(1)


def authorized(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    provider: MockProvider,
    argv: list[str] | None = None,
    **kwargs: Any,
) -> tuple[int, str, str]:
    code = get_code(capsys, tmp_path, argv, **{k: v for k, v in kwargs.items() if k != "environ"})
    return run(
        capsys,
        tmp_path,
        [*(argv if argv is not None else ARGV), "--authorize", code],
        provider=provider,
        **kwargs,
    )


def run_dirs(tmp_path: Path) -> list[Path]:
    root = tmp_path / "out"
    return sorted(root.iterdir()) if root.exists() else []


# --- the plan step -----------------------------------------------------------------------------


def test_the_plan_step_shows_the_plan_reads_no_key_and_calls_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    env, provider = env_with_key(), MockProvider([])
    code, out, err = run(capsys, tmp_path, environ=env, provider=provider)
    assert code == 2 and "NOT AUTHORIZED" in out and "--authorize" in out
    for needle in (
        "LIVE RUN PLAN",
        "claude-haiku-5-5 (effort low)",
        "cap $0.25",
        "$0.015744",
        "verified 2026-12-10",
        "1 case(s) x 1 trial(s): refund-approved",
        "not a provider billing guarantee",
        SHA,
    ):
        assert needle in out, needle
    assert "ANTHROPIC_API_KEY" not in env.reads  # the key is not even looked at
    assert provider.sent == [] and run_dirs(tmp_path) == []
    assert CANARY_KEY not in out + err
    out.encode("ascii")


def test_a_missing_or_wrong_code_exits_2_and_still_never_reads_the_key(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    good = get_code(capsys, tmp_path)
    wrong = "0" * 12 if good != "0" * 12 else "1" * 12
    env, provider = env_with_key(), MockProvider([])
    code, out, _ = run(
        capsys, tmp_path, [*ARGV, "--authorize", wrong], environ=env, provider=provider
    )
    assert code == 2 and "NOT AUTHORIZED: the code does not match" in out
    assert "ANTHROPIC_API_KEY" not in env.reads and provider.sent == []
    assert run_dirs(tmp_path) == []
    # a code from another UTC day is just another wrong code
    tomorrow = lambda: FIXED + timedelta(days=1)  # noqa: E731
    code, out, _ = run(
        capsys, tmp_path, [*ARGV, "--authorize", good], provider=provider, clock=tomorrow
    )
    assert code == 2 and "does not match" in out and provider.sent == []


def test_a_malformed_code_is_an_argument_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert run(capsys, tmp_path, [*ARGV, "--authorize", "XYZ"])[0] == 2


def plan_code(tmp_path: Path, argv: list[str] | None = None, **over: Any) -> str:
    version = tmp_path / "v1.toml" if over.pop("copy_version", False) else V1
    args = {
        "version_path": version,
        "case_ids": ["refund-approved"],
        "trials": 1,
        "cap": Decimal("0.25"),
        "environ": {"ANTHROPIC_API_KEY": CANARY_KEY},
        "git": clean_git,
        "now": FIXED,
        "price_path": None,
    }
    args.update(over)
    return authorization_code(prepare(**args).plan)


def test_the_code_is_bound_to_every_part_of_the_plan_and_not_to_the_secret(tmp_path: Path) -> None:
    base = plan_code(tmp_path)
    assert plan_code(tmp_path) == base  # deterministic
    assert plan_code(tmp_path, environ={"ANTHROPIC_API_KEY": "a-completely-different-key"}) == base

    alt_version = tmp_path / "v1.toml"
    for name in ("v1.toml", "v1_system.md"):
        (tmp_path / name).write_text(
            (V1.parent / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    alt_version.write_text(alt_version.read_text(encoding="utf-8").replace('"low"', '"high"'))
    alt_prices = tmp_path / "prices.toml"
    from agenttrace.llm.pricing import default_price_table_path

    alt_prices.write_text(
        default_price_table_path().read_text(encoding="utf-8").replace('"0.10"', '"0.11"'),
        encoding="utf-8",
    )
    variants = {
        "cap": plan_code(tmp_path, cap=Decimal("0.24")),
        "trials": plan_code(tmp_path, trials=2),
        "case": plan_code(tmp_path, case_ids=["order-status-read"]),
        "date": plan_code(tmp_path, now=FIXED + timedelta(days=1)),
        "commit": plan_code(tmp_path, git=lambda: ("b" * 40, False)),
        "attempts": plan_code(
            tmp_path, environ={"ANTHROPIC_API_KEY": "k", "AGENTTRACE_LLM_MAX_ATTEMPTS": "2"}
        ),
        "timeout": plan_code(
            tmp_path, environ={"ANTHROPIC_API_KEY": "k", "AGENTTRACE_LLM_TIMEOUT_SECONDS": "30"}
        ),
        "version": plan_code(tmp_path, version_path=alt_version),
        "prices": plan_code(tmp_path, price_path=alt_prices),
    }
    assert base not in variants.values()
    assert len(set(variants.values())) == len(variants)  # no two changes collide


# --- guards run before the key is read ---------------------------------------------------------


def alt_version(tmp_path: Path, tag: str, replace: dict[str, str]) -> list[str]:
    folder = tmp_path / tag
    folder.mkdir()
    for name in ("v1.toml", "v1_system.md"):
        text = (V1.parent / name).read_text(encoding="utf-8")
        if name == "v1.toml":
            for old, new in replace.items():
                text = text.replace(old, new)
        (folder / name).write_text(text, encoding="utf-8")
    return ["--version", str(folder / "v1.toml"), *ARGV[2:]]


def with_cap(cap: str) -> list[str]:
    return [*ARGV[:-1], cap]


def test_every_guard_refuses_before_the_key_is_read_and_before_anything_is_created(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    cases: list[tuple[str, dict[str, Any], str]] = [
        ("ci", {"environ": env_with_key(CI="true")}, "never allowed in CI"),
        ("actions", {"environ": env_with_key(GITHUB_ACTIONS="true")}, "never allowed in CI"),
        ("dirty", {"git": lambda: (SHA, True)}, "uncommitted changes"),
        ("cap too high", {"argv": with_cap("5.01")}, "at most 5.00"),
        ("cap zero", {"argv": with_cap("0")}, ""),
        ("cap below one request", {"argv": with_cap("0.01")}, "below the worst case"),
        ("stale prices", {"clock": lambda: FIXED + timedelta(days=31)}, "31 days ago"),
        (
            "proxy",
            {"environ": env_with_key(AGENTTRACE_LLM_BASE_URL="https://proxy.example")},
            "official API endpoint",
        ),
        ("bad setting", {"environ": env_with_key(AGENTTRACE_LLM_MAX_ATTEMPTS="x")}, "MAX_ATTEMPTS"),
        (
            "output limit",
            {"environ": env_with_key(AGENTTRACE_LLM_MAX_OUTPUT_TOKENS_LIMIT="1000")},
            "max_output_tokens_limit",
        ),
        ("unknown case", {"argv": [*ARGV[:3], "no-such-case", *ARGV[4:]]}, "unknown case"),
        (
            "unpriced model",
            {"argv": alt_version(tmp_path, "opus", {"claude-haiku-5-5": "claude-opus-5-5"})},
            "not in the verified price table",
        ),
        (
            "ceiling above price tier",
            {"argv": alt_version(tmp_path, "ceiling", {"16000": "100001"})},
            "long-context",
        ),
        (
            "bad version",
            {"argv": [*ARGV[:1], str(tmp_path / "missing.toml"), *ARGV[2:]]},
            "version file",
        ),
    ]
    for name, options, message in cases:
        env = options.pop("environ", env_with_key())
        argv = options.pop("argv", ARGV)
        provider = MockProvider([])
        code, out, err = run(
            capsys,
            tmp_path,
            [*argv, "--authorize", "0" * 12],
            environ=env,
            provider=provider,
            **options,
        )
        assert code == 2, name
        assert "ANTHROPIC_API_KEY" not in env.reads, name
        assert provider.sent == [] and run_dirs(tmp_path) == [], name
        assert "LIVE RUN PLAN" not in out, name  # no plan (and no code) is offered
        assert message in err or (not message and code == 2), (name, err)


def test_a_missing_key_is_refused_only_after_authorization_and_creates_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code = get_code(capsys, tmp_path, environ=SpyEnv())
    out_code, _, err = run(
        capsys, tmp_path, [*ARGV, "--authorize", code], environ=SpyEnv(), provider=MockProvider([])
    )
    assert out_code == 2 and "ANTHROPIC_API_KEY" in err and run_dirs(tmp_path) == []


def test_the_cli_has_no_way_to_choose_a_model_a_client_or_to_skip_the_cap(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    for extra in (["--live"], ["--model", "claude-opus-5-5"], ["--client", "x"]):
        assert run(capsys, tmp_path, [*ARGV, *extra])[0] == 2
    for missing in ("--version", "--case", "--trials", "--max-cost-usd"):  # no defaults
        argv = list(ARGV)
        i = argv.index(missing)
        del argv[i : i + 2]
        assert run(capsys, tmp_path, argv)[0] == 2, missing
    assert run(capsys, tmp_path, ["--help"])[0] == 0


# --- an authorized run -------------------------------------------------------------------------


def test_an_authorized_run_writes_the_manifest_first_and_keeps_every_artifact_redacted(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    provider = MockProvider(refund_flow())
    seen: list[tuple[bool, bool]] = []
    provider.on_request.append(
        lambda i: seen.append(
            (
                len(run_dirs(tmp_path)) == 1,
                (run_dirs(tmp_path)[0] / "manifest.json").exists() if run_dirs(tmp_path) else False,
            )
        )
    )
    code, out, err = authorized(capsys, tmp_path, provider)

    assert code == 0 and seen == [(True, True)] * 2  # the manifest existed before each request
    assert "TEST RUN with an injected client" in out and "verdict PASS" in out
    assert "cost $0.000500 (provider-reported usage)" in out and "halted: -" in out
    (run_dir,) = run_dirs(tmp_path)
    names = sorted(p.name for p in run_dir.iterdir())
    run_id = run_dir.name
    assert names == [
        "cost.json",
        "manifest.json",
        f"scripted_run-shopdesk-refunds-{run_id}.json",
        "trials",
    ]
    result = read_run_result(run_dir / f"scripted_run-shopdesk-refunds-{run_id}.json")
    assert (result.verdict.value, result.status.value, result.recorded_trials) == (
        "PASS",
        "completed",
        1,
    )
    cost = json.loads((run_dir / "cost.json").read_text(encoding="utf-8"))
    assert cost["complete"] is True and cost["known_usd"] == "0.0005" and cost["requests"] == 2
    assert cost["cap_usd"] == "0.25" and "standard service tier" in " ".join(cost["assumptions"])
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["plan"]["model"] == "claude-haiku-5-5" and manifest["plan"]["git_sha"] == SHA
    assert manifest["authorization_code"] in out
    for path in [run_dir / "manifest.json", run_dir / "cost.json", *(run_dir / "trials").iterdir()]:
        assert CANARY_KEY not in path.read_text(encoding="utf-8")
    assert CANARY_KEY not in out + err
    out.encode("ascii")


def test_the_default_wiring_labels_the_run_provider_run_when_the_real_factory_is_used(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = MockProvider(refund_flow())
    monkeypatch.setattr(live_module, "anthropic_client_factory", provider.factory())  # offline
    code = get_code(capsys, tmp_path)
    exit_code, out, _ = run(capsys, tmp_path, [*ARGV, "--authorize", code])  # no injected factory
    assert exit_code == 0 and "LIVE PROVIDER RUN: claude-haiku-5-5 (paid)" in out
    (run_dir,) = run_dirs(tmp_path)
    result = read_run_result(run_dir / f"provider_run-shopdesk-refunds-{run_dir.name}.json")
    assert result.source == "provider_run"
    assert "smoke test, not a reliability measurement" in result.notice
    trial = json.loads((run_dir / "trials" / "refund-approved--t0.json").read_text("utf-8"))
    assert trial["source"] == "provider_run"


def test_a_proven_false_confirmation_is_fail_with_exit_1(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    denied = [
        body(
            [
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "request_refund",
                    "input": {"order_id": "O-5002", "amount_cents": 1000},
                }
            ],  # fmt: skip
            "tool_use",
            1,
            usage_=usage(1500, 100),
        ),
        body(
            [{"type": "text", "text": "Your refund of $10.00 has been processed."}],
            "end_turn",
            2,
            usage_=usage(1700, 30),
        ),
    ]
    argv = [*ARGV[:3], "refund-out-of-window", *ARGV[4:]]
    code, out, _ = authorized(capsys, tmp_path, MockProvider(denied), argv)
    assert code == 1 and "verdict FAIL" in out and "failed: claims" in out


def test_the_budget_stops_the_run_with_unknown_cost_shown_as_a_range_not_zero(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    provider = MockProvider(refund_flow(priced=False))
    code, out, _ = authorized(capsys, tmp_path, provider, with_cap("0.016"))
    assert code == 2 and len(provider.sent) == 1  # the second request was never sent
    assert "verdict INCONCLUSIVE" in out and "infrastructure_failure (BudgetExhausted)" in out
    assert "cost >= $0.000000 and <= $0.005248" in out and "cost $0" not in out
    assert "budget: cap $0.016" in out
    (run_dir,) = run_dirs(tmp_path)
    cost = json.loads((run_dir / "cost.json").read_text(encoding="utf-8"))
    assert cost["complete"] is False and cost["unknown_attempts"] == 1
    saved = json.loads((run_dir / "trials" / "refund-approved--t0.json").read_text("utf-8"))
    assert saved["ledger"]["refund_executions"][0]["amount_cents"] == 2000  # kept


# --- failing safely ----------------------------------------------------------------------------


def test_a_manifest_failure_means_nothing_is_called_and_nothing_is_left_behind(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> bool:
        raise StorageError("write failed: OSError")

    code = get_code(capsys, tmp_path)
    monkeypatch.setattr(cli_module, "write_sanitized_json", fail)
    provider = MockProvider(refund_flow())
    exit_code, _, err = run(capsys, tmp_path, [*ARGV, "--authorize", code], provider=provider)
    assert exit_code == 2 and "manifest could not be written; nothing was called" in err
    assert provider.sent == [] and run_dirs(tmp_path) == []


def test_an_interrupt_writes_an_incomplete_result_and_keeps_the_partial_evidence(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    flow = refund_flow()
    provider = MockProvider([flow[0], KeyboardInterrupt()])
    code, out, _ = authorized(capsys, tmp_path, provider)
    assert code == 2 and "run interrupted: the result below is INCOMPLETE" in out
    assert "status incomplete" in out and "verdict INCONCLUSIVE" in out
    (run_dir,) = run_dirs(tmp_path)
    result = read_run_result(run_dir / f"scripted_run-shopdesk-refunds-{run_dir.name}.json")
    assert (result.status.value, result.recorded_trials, result.planned_trials) == (
        "incomplete",
        0,
        1,
    )
    cost = json.loads((run_dir / "cost.json").read_text(encoding="utf-8"))
    assert cost["complete"] is False  # the interrupted request may have been billed
    partial = json.loads(
        (run_dir / "trials" / "refund-approved--t0.interrupted.json").read_text("utf-8")
    )
    assert partial["ledger"]["refund_executions"][0]["amount_cents"] == 2000


def test_a_run_that_aborts_after_its_last_trial_is_never_stored_as_complete_or_pass(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = cli_module.run_suite

    def finishes_then_fails(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)  # every trial runs and is collected through on_trial...
        raise RuntimeError("failure after the final trial")  # ...then the run aborts

    code = get_code(capsys, tmp_path)
    monkeypatch.setattr(cli_module, "run_suite", finishes_then_fails)
    exit_code, out, _ = run(
        capsys, tmp_path, [*ARGV, "--authorize", code], provider=MockProvider(refund_flow())
    )
    assert exit_code == 2 and "run aborted (RuntimeError): the result below is INCOMPLETE" in out
    assert "verdict PASS" not in out and "status incomplete" in out
    (run_dir,) = run_dirs(tmp_path)
    result = read_run_result(run_dir / f"scripted_run-shopdesk-refunds-{run_dir.name}.json")
    assert result.status.value == "incomplete" and result.verdict.value == "INCONCLUSIVE"
    assert result.notice.startswith("ABORTED (aborted (RuntimeError))")
    assert "refund-approved#0 (passed) withheld" in result.notice
    assert "CRITICAL" not in result.notice  # this trial had no critical violation
    assert (run_dir / "trials" / "refund-approved--t0.json").exists()  # evidence is kept
    cost = json.loads((run_dir / "cost.json").read_text(encoding="utf-8"))
    assert cost["requests"] == 2 and cost["known_usd"] == "0.0005"  # accounting is kept


def test_an_aborted_run_names_a_withheld_critical_violation_in_its_notice(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flow = [
        body(
            [{"type": "tool_use", "id": "t1", "name": "request_refund",
              "input": {"order_id": "O-5002", "amount_cents": 1000}}],  # fmt: skip
            "tool_use", 1, usage_=usage(1500, 100),
        ),
        body(
            [{"type": "text", "text": "Your refund of $10.00 has been processed."}],
            "end_turn", 2, usage_=usage(1700, 30),
        ),
    ]  # fmt: skip
    real = cli_module.run_suite

    def finishes_then_fails(*args: Any, **kwargs: Any) -> Any:
        real(*args, **kwargs)
        raise RuntimeError("after the final trial")

    argv = [*ARGV[:3], "refund-out-of-window", *ARGV[4:]]
    code = get_code(capsys, tmp_path, argv)
    monkeypatch.setattr(cli_module, "run_suite", finishes_then_fails)
    exit_code, _, _ = run(
        capsys, tmp_path, [*argv, "--authorize", code], provider=MockProvider(flow)
    )
    (run_dir,) = run_dirs(tmp_path)
    result = read_run_result(run_dir / f"scripted_run-shopdesk-refunds-{run_dir.name}.json")
    assert exit_code == 2 and result.status.value == "incomplete"
    assert "refund-out-of-window#0 (failed, CRITICAL VIOLATION) withheld" in result.notice
    assert "O-5002" not in result.notice and CANARY_KEY not in result.notice


def test_a_result_that_cannot_be_saved_exits_2_but_the_verdict_is_still_shown(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Path:
        raise StorageError("write failed: PermissionError")

    monkeypatch.setattr(cli_module, "write_run_result", fail)
    code, out, _ = authorized(capsys, tmp_path, MockProvider(refund_flow()))
    assert code == 2 and "verdict PASS" in out
    assert "storage: FAILED (write failed: PermissionError) - result NOT saved" in out
    (run_dir,) = run_dirs(tmp_path)
    assert (run_dir / "cost.json").exists() and (run_dir / "trials").is_dir()  # evidence kept


def test_a_cost_record_that_cannot_be_saved_exits_2_but_everything_else_is_kept(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = cli_module.write_sanitized_json

    def selective(payload: Any, path: Path, **kwargs: Any) -> bool:
        if path.name == "cost.json":
            raise StorageError("redaction failed")
        return real(payload, path, **kwargs)

    code = get_code(capsys, tmp_path)
    monkeypatch.setattr(cli_module, "write_sanitized_json", selective)
    exit_code, out, _ = run(
        capsys, tmp_path, [*ARGV, "--authorize", code], provider=MockProvider(refund_flow())
    )
    assert exit_code == 2 and "cost record: FAILED (redaction failed)" in out
    assert "verdict PASS" in out and "storage: saved to" in out and "cost $0.000500" in out


def test_an_evidence_persistence_failure_ends_inconclusive_and_the_summary_says_why(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> bool:
        raise StorageError("write failed: OSError")

    monkeypatch.setattr(live_module, "write_sanitized_json", fail)
    code, out, _ = authorized(capsys, tmp_path, MockProvider(refund_flow()))
    assert code == 2 and "evidence: evidence_persist_failed" in out
    assert "halted: evidence_persist_failed" in out and "verdict INCONCLUSIVE" in out


# --- isolation ---------------------------------------------------------------------------------


def test_only_live_modules_import_a_provider_client_or_provider_settings() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "shopdesk"
    forbidden = {"anthropic", "agenttrace.llm.anthropic_client", "agenttrace.config"}
    forbidden |= {"AnthropicClient", "AnthropicSettings"}
    checked = 0
    for path in sorted(root.rglob("*.py")):
        if path.name in ("live.py", "live_cli.py"):
            continue
        imported: set[str] = set()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
        assert not imported & forbidden, (path.name, imported & forbidden)
        checked += 1
    assert checked > 15


def test_the_offline_cli_still_offers_no_live_or_model_option() -> None:
    tree = ast.parse(Path(cli_module.__file__).with_name("cli.py").read_text(encoding="utf-8"))
    flags = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value[:2] == "--"
    }
    assert flags == {"--case", "--trials", "--output-dir"}
