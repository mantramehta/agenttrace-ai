"""M5.3: the PR regression gate workflow, CODEOWNERS and the bootstrap pointer.

`workflow_problems` is a policy check of the workflow text (there is no YAML parser in the
dependencies, and none is added for this). It is shown to accept the real workflow and to reject
each unsafe variant below.
"""

import re
import shutil
from pathlib import Path

import pytest
from gate_fixtures import build, cand_spec

from agenttrace.gate.evidence import load_evidence
from agenttrace.gate.pr_config import BASELINES_DIR, CANDIDATES_DIR, check_tree, load_config
from agenttrace.runner.models import TrialOutcome

ROOT = Path(__file__).resolve().parents[2]
RUN_ID = re.compile(r"^run-\d{8}t\d{6}z-[0-9a-f]{8}$")
WORKFLOW = ROOT / ".github" / "workflows" / "agent-gate.yml"
PINNED = re.compile(r"^\s+(?:- )?uses: [\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")


def _steps(text: str) -> list[str]:
    return re.split(r"\n(?=      - )", text.split("\n    steps:\n", 1)[1])


def _step(text: str, name_part: str) -> str:
    (step,) = [s for s in _steps(text) if name_part in s.split("\n", 1)[0]]
    return step


def workflow_problems(text: str) -> list[str]:
    problems: list[str] = []
    code = "\n".join(
        line.split(" #", 1)[0] for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    trigger = code.split("\non:\n", 1)[1].split("\n\n", 1)[0] if "\non:\n" in code else ""
    if trigger.strip() != "pull_request:":
        problems.append("trigger must be exactly pull_request")
    for word in ("pull_request_target", "workflow_run", "issue_comment"):
        if word in code:
            problems.append(f"{word} is not allowed")
    if "\npermissions:\n  contents: read\n" not in code:
        problems.append("top-level permissions must be contents: read")
    if re.search(r"^\s+(permissions|[a-z-]+): write\s*$", code, flags=re.MULTILINE):
        problems.append("no write permission")
    for word in (
        "secrets.",
        "secrets:",
        "ANTHROPIC",
        "VOYAGE",
        "live_cli",
        "-m live",
        "GITHUB_TOKEN",
        "github.sha",
        "GITHUB_SHA",
        "allow-unsafe-pr-checkout",
    ):
        if word in code:
            problems.append(f"forbidden: {word}")
    for line in text.splitlines():
        if "uses:" in line and not PINNED.match(line):
            problems.append(f"action not pinned to a commit with a version comment: {line.strip()}")
    checkouts = [s for s in _steps(code) if "actions/checkout@" in s]
    if len(checkouts) != 2 or any("persist-credentials: false" not in s for s in checkouts):
        problems.append("two checkouts, each with persist-credentials: false")
    else:
        base, head = checkouts
        if (
            "ref: ${{ github.event.pull_request.base.sha }}" not in base
            or "path: trusted" not in base
        ):
            problems.append("the trusted checkout must be the PR base sha in trusted/")
        if (
            "ref: ${{ github.event.pull_request.head.sha }}" not in head
            or "path: candidate" not in head
            or "fetch-depth: 0" not in head
        ):
            problems.append("the candidate checkout must be the PR head sha, full history")
    for step in _steps(code):
        run = step.split("run:", 1)[1] if "run:" in step else ""
        if "${{" in run:
            problems.append("no ${{ }} expressions inside run scripts (injection)")
        if "continue-on-error" in step:
            problems.append("no continue-on-error")
    gate = [s for s in _steps(code) if "python -m agenttrace.gate.pr" in s]
    if len(gate) != 1:
        problems.append("exactly one gate step")
    else:
        g = gate[0]
        if "working-directory: trusted" not in g or "--candidate ../candidate" not in g:
            problems.append("the gate runs the trusted (base) code against ../candidate")
        if '--head-sha "$HEAD_SHA"' not in g or '--base-sha "$BASE_SHA"' not in g:
            problems.append("the gate gets the PR base and head shas")
        if "|| true" in g or "if: always()" in g:
            problems.append("the gate's exit status must fail the job")
    if "HEAD_SHA: ${{ github.event.pull_request.head.sha }}" not in code:
        problems.append("HEAD_SHA must be the PR head sha")
    uploads = [s for s in _steps(code) if "actions/upload-artifact@" in s]
    if len(uploads) != 1:
        problems.append("exactly one artifact upload")
    else:
        u = uploads[0]
        retention = re.search(r"retention-days: (\d+)", u)
        if retention is None or int(retention.group(1)) > 14:
            problems.append("artifact retention at most 14 days")
        if "if: always()" not in u:
            problems.append("reports are uploaded whatever the decision")
        if "path: ${{ runner.temp }}/agent-gate/" not in u:
            problems.append("only the gate report directory is uploaded")
    summaries = [s for s in _steps(code) if "GITHUB_STEP_SUMMARY" in s and "cat " in s]
    if len(summaries) != 1 or "if: always()" not in summaries[0]:
        problems.append("the step summary is written whatever the decision")
    for name in re.findall(r"^\s+(?:- )?name: (.+)$", code, flags=re.MULTILINE):
        if ": " in name and not name.startswith(("'", '"')):
            problems.append("an unquoted ': ' in a name breaks the YAML")
    if "working-directory: candidate" in code or re.search(r"\bcd\s+[./]*candidate", code):
        problems.append("no step may run in the PR checkout (PR code must never execute)")
    ids = [s for s in _steps(code) if "shopdesk.versions.identity" in s]
    if (
        len(ids) != 1
        or "working-directory: trusted" not in ids[0]
        or "--root ../candidate" not in ids[0]
    ):
        problems.append("version identities are computed by trusted code reading ../candidate")
    if "trusted/src/shopdesk/versions/identity.py" not in code:
        problems.append("the availability check must require the trusted identity helper")
    if "enable-cache: false" not in code:
        problems.append("no shared uv cache")
    return problems


def test_the_real_workflow_passes_the_policy() -> None:
    assert workflow_problems(WORKFLOW.read_text(encoding="utf-8")) == []


MUTATIONS = [
    (
        "        working-directory: trusted\n        run: |\n"
        "          if ! uv run --no-sync python -m shopdesk.versions.identity",
        "        working-directory: candidate\n        run: |\n"
        "          if ! uv run --no-sync python -m shopdesk.versions.identity",
    ),
    (
        "if ! uv run --no-sync python -m shopdesk.versions.identity --root ../candidate",
        "if ! cd ../candidate && uv sync --locked && uv run python -m "
        "shopdesk.versions.identity --root .",
    ),
    (" && [ -f trusted/src/shopdesk/versions/identity.py ]", ""),
    ("on:\n  pull_request:\n", "on:\n  pull_request_target:\n"),
    ("on:\n  pull_request:\n", "on:\n  pull_request:\n  push:\n"),
    ("  contents: read\n", "  contents: write\n"),
    (
        "      HEAD_SHA: ${{ github.event.pull_request.head.sha }}\n",
        "      HEAD_SHA: ${{ github.sha }}\n",
    ),
    (
        "          ref: ${{ github.event.pull_request.head.sha }}\n",
        "          ref: ${{ github.sha }}\n",
    ),
    (
        "          ref: ${{ github.event.pull_request.base.sha }}\n",
        "          ref: ${{ github.event.pull_request.head.sha }}\n",
    ),
    ("          fetch-depth: 0\n", ""),
    ("          persist-credentials: false\n", "          persist-credentials: true\n"),
    ("@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1", "@v7"),
    ("          retention-days: 14\n", "          retention-days: 90\n"),
    (
        "    timeout-minutes: 20\n",
        "    timeout-minutes: 20\n    env2:\n      K: ${{ secrets.ANTHROPIC_API_KEY }}\n",
    ),
    (
        '          --out-dir "$RUNNER_TEMP/agent-gate"',
        '          --out-dir "$RUNNER_TEMP/agent-gate" || true',
    ),
    ("          enable-cache: false\n", "          enable-cache: true\n"),
    ("- name: Install uv (no shared cache, so", "- name: Install uv (no shared cache: so"),
    (
        '          --head-sha "$HEAD_SHA"',
        '          --head-sha "${{ github.event.pull_request.head.sha }}"',
    ),
    (
        "        working-directory: trusted\n        run: >-",
        "        working-directory: candidate\n        run: >-",
    ),
]


@pytest.mark.parametrize(("old", "new"), MUTATIONS)
def test_each_unsafe_variant_is_rejected(old: str, new: str) -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    assert text.count(old) >= 1, old
    assert workflow_problems(text.replace(old, new, 1)) != []


def test_dropping_always_from_the_upload_or_summary_is_rejected() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    for name in ("Upload the gate reports", "Write the step summary"):
        step = _step(text, name)
        assert workflow_problems(text.replace(step, step.replace("always() && ", ""))) != []


def test_ci_yml_jobs_are_untouched_by_the_gate() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert re.findall(r"^  ([a-z]+):\n    runs-on:", ci, flags=re.MULTILINE) == [
        "checks",
        "postgres",
        "container",  # M6.2: build-only check of the public demo image
        "frontend",
    ]
    assert "agenttrace.gate" not in ci


def test_the_committed_pointer_names_exactly_the_approved_smoke_baseline() -> None:
    config = load_config(ROOT)
    assert config is not None and list(config.suites) == ["shopdesk-rag"]
    suite = config.suites["shopdesk-rag"]
    assert suite.version_file == "src/shopdesk/versions/v3.toml"
    assert suite.baseline_dir.endswith("/run-20261214t120914z-38028e82")
    assert suite.judge_failures == "review"
    assert "src/shopdesk/" in config.gate.evidence_required_paths
    pointer = (ROOT / ".agenttrace" / "baselines.toml").read_text(encoding="utf-8")
    assert "SMOKE-ONLY" in pointer


def check_approved_baseline(root: Path) -> None:
    """Every protection of the approved smoke baseline, for the checkout at `root`.

    Candidate evidence under `evidence/candidates/` is allowed (that is how the gate is used), but
    it must be run-id directories, and baselines and candidates must stay separate.
    """
    config = load_config(root)
    assert config is not None
    suite = config.suites["shopdesk-rag"]
    run_dir = check_tree(root, suite.baseline_dir, directory=True)  # no symlinks, inside the repo
    evidence = load_evidence(run_dir)  # the full cross-file validation
    assert evidence.tree_sha256 == suite.baseline_tree_sha256
    result = evidence.run.result
    assert result.run_id == run_dir.name and result.suite_id == "shopdesk-rag"
    assert result.status.value == "completed" and result.verdict.value == "PASS"
    assert result.counts[TrialOutcome.ERRORED] == 0 and result.critical_violations == 0
    assert (result.trials_per_case, len(result.case_ids)) == (1, 1)  # smoke-level: say so
    assert {p.name for p in (root / BASELINES_DIR).iterdir()} == {"shopdesk-rag"}
    assert {p.name for p in (root / BASELINES_DIR / "shopdesk-rag").iterdir()} == {
        "README.md",
        run_dir.name,
    }
    readme = (root / BASELINES_DIR / "shopdesk-rag" / "README.md").read_text(encoding="utf-8")
    assert "SMOKE-ONLY" in readme and "do **not** authenticate a provider execution" in readme
    assert "not byte-identical" in readme and suite.baseline_tree_sha256 in readme
    # The published copy holds no opaque provider signature, only the documented markers.
    record = (run_dir / "trials" / "policy-window-then-refund--t0.json").read_text("utf-8")
    assert record.count("REDACTED-FOR-PUBLICATION: opaque provider thinking-block signature") == 9
    assert "CAQS" not in record
    # Candidates are permitted, but only as run directories, and never inside the baselines tree.
    candidates = root / CANDIDATES_DIR
    assert not candidates.is_symlink() and not (root / BASELINES_DIR).resolve().is_relative_to(
        candidates.resolve()
    )
    assert not candidates.resolve().is_relative_to((root / BASELINES_DIR).resolve())
    if candidates.exists():
        for entry in candidates.iterdir():
            assert entry.is_dir() and not entry.is_symlink(), entry.name
            assert RUN_ID.fullmatch(entry.name), entry.name
            assert entry.name != run_dir.name  # a candidate is never the approved baseline


def test_the_approved_baseline_is_intact_approvable_and_labelled_smoke_only() -> None:
    """Editing the committed baseline, or adding another one without approval, fails CI here."""
    check_approved_baseline(ROOT)


def test_a_candidate_directory_does_not_break_the_baseline_protections(tmp_path: Path) -> None:
    """Regression: a correctly structured candidate (what every gate PR adds) must keep the
    ordinary offline suite green. The first version of the test above forbade it, so the M5.5
    candidate PR failed `checks` although the gate itself behaved correctly."""
    copy = tmp_path / "repo"
    shutil.copytree(ROOT / ".agenttrace", copy / ".agenttrace")
    shutil.copytree(ROOT / BASELINES_DIR, copy / BASELINES_DIR)
    check_approved_baseline(copy)  # without a candidate
    candidate = build(copy / CANDIDATES_DIR, cand_spec(rag=True))  # synthetic, structurally valid
    assert candidate.parent == copy / CANDIDATES_DIR
    check_approved_baseline(copy)  # with one: still fine
    # The protections still bite: a stray file, a misnamed directory or an altered baseline fail.
    (copy / CANDIDATES_DIR / "notes.txt").write_text("stray", encoding="utf-8")
    with pytest.raises(AssertionError):
        check_approved_baseline(copy)
    (copy / CANDIDATES_DIR / "notes.txt").unlink()
    (copy / CANDIDATES_DIR / "not-a-run-id").mkdir()
    with pytest.raises(AssertionError):
        check_approved_baseline(copy)
    (copy / CANDIDATES_DIR / "not-a-run-id").rmdir()
    check_approved_baseline(copy)
    trial = next((copy / BASELINES_DIR).rglob("policy-window-then-refund--t0.json"))
    trial.write_text(trial.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(AssertionError):
        check_approved_baseline(copy)


def test_codeowners_routes_every_trust_decision_and_says_it_enforces_nothing() -> None:
    text = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
    owned = {line.split()[0] for line in text.splitlines() if line and not line.startswith("#")}
    assert {
        "/.github/",
        "/.agenttrace/",
        "/evidence/",
        "/src/agenttrace/gate/",
        "/src/agenttrace/evaluation/",
        "/src/shopdesk/evaluation/",
        "/src/shopdesk/versions/",
    } <= owned
    assert "enforces nothing" in text


def test_the_external_example_keeps_the_trust_model_and_is_not_active() -> None:
    path = ROOT / "docs" / "examples" / "agent-gate.external.yml"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# EXAMPLE ONLY")
    assert not (ROOT / ".github" / "workflows" / path.name).exists()
    code = "\n".join(
        line.split(" #", 1)[0] for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    assert code.split("\non:\n", 1)[1].split("\n\n", 1)[0].strip() == "pull_request:"
    assert "\npermissions:\n  contents: read\n" in code
    for word in (
        "pull_request_target",
        "secrets",
        "ANTHROPIC",
        "VOYAGE",
        "github.sha",
        "working-directory: candidate",
        "continue-on-error",
        "|| true",
    ):
        assert word not in code, word
    for line in text.splitlines():
        if "uses:" in line:
            assert PINNED.match(line), line
    steps = _steps(code)
    assert sum("persist-credentials: false" in s for s in steps) == 2
    assert all("${{" not in s.split("run:", 1)[1] for s in steps if "run:" in s)
    for name in ("Write the step summary", "Upload the gate reports"):
        assert "if: always()" in _step(code, name)
    assert "retention-days: 14" in _step(code, "Upload the gate reports")
    identity = _step(code, "configuration identities")
    assert "working-directory: trusted" in identity and "--root ../candidate" in identity
    assert "AGENTTRACE_REF: <40-hex AgentTrace commit>" in code  # the gate code is pinned


def test_the_guide_separates_smoke_from_comprehensive_and_never_claims_authenticity() -> None:
    guide = (ROOT / "docs" / "ci-gate.md").read_text(encoding="utf-8")
    assert "Smoke-level evaluation is not comprehensive regression testing" in guide
    example = (ROOT / "docs" / "examples" / "agent-gate.external.yml").read_text(encoding="utf-8")
    assert "not comprehensive regression testing" in example.replace("\n# ", " ")
    assert "consistency, not authenticity" in guide and "not proof of execution" in guide
    for claim in ("authenticates", "cryptographically verified", "proves the provider"):
        assert claim not in guide.lower()
