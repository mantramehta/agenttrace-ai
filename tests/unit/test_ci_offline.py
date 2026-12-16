"""CI and the default test run cannot spend money: no secrets, no live command, no live tests."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_the_ci_workflow_has_no_secrets_no_key_and_no_live_command() -> None:
    workflows = sorted((ROOT / ".github" / "workflows").glob("*"))
    assert [w.name for w in workflows] == ["ci.yml"]  # a live workflow is a later milestone
    text = workflows[0].read_text(encoding="utf-8")
    for forbidden in ("secrets.", "ANTHROPIC", "live_cli", "-m live", "max-cost"):
        assert forbidden not in text, forbidden


def test_the_default_pytest_run_excludes_live_tests_and_none_exist_yet() -> None:
    config = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "-m 'not live and not postgres'" in config  # M3.1: real-database tests are opt-in too
    marked = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "tests").rglob("*.py")
        if p.name != Path(__file__).name
        and re.search(r"pytest\.mark\.live|mark\.live", p.read_text("utf-8"))
    ]
    assert marked == []  # M1.8 adds no paid pytest tests; the smoke goes through the CLI


def test_run_output_is_gitignored() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "runs/" in lines and ".env" in lines
