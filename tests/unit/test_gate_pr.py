"""M5.3: the PR regression gate over real local git histories and synthetic run directories.
No network (conftest guard), no database, no API key, no provider call."""

import ast
import io
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from gate_fixtures import CAND_RUN, base_spec
from pr_repo import (
    BASELINE_DIR,
    VERSION_FILE,
    Pr,
    add_candidate,
    base_commit,
    identities,
    pointer,
    standard_pr,
)
from pydantic import ValidationError

import shopdesk.versions.identity as identity_module
from agenttrace.gate import lineage
from agenttrace.gate import pr as pr_gate
from agenttrace.gate.evidence import tree_digest
from agenttrace.gate.pr import PrStatus, annotation, main, summary_markdown
from agenttrace.gate.pr_config import (
    PrConfigError,
    UnsafePath,
    check_tree,
    load_config,
    matches_any,
)
from agenttrace.gate.report import Decision, GateReport
from shopdesk.versions import load_version


def codes(status: PrStatus, level: str = "error") -> set[str]:
    return {r.code for r in status.reasons if r.level == level}


def symlink_or_skip(link: Path, target: Path, *, directory: bool = False) -> None:
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError):
        pytest.skip("this platform does not allow creating symlinks")


# --- evaluated PRs and exit codes ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("behaviour", "decision", "exit_code"),
    [
        ("pass", Decision.PASS, 0),
        ("det_fail", Decision.REGRESSION, 1),
        ("inconclusive", Decision.INCONCLUSIVE, 2),
    ],
)
def test_an_evaluated_pr_returns_the_gate_decision(
    tmp_path: Path, behaviour: str, decision: Decision, exit_code: int
) -> None:
    pr = standard_pr(tmp_path, behaviour={"case-a--t0": behaviour})
    status, reports = pr.run()
    assert (status.state, status.exit_code, status.result) == (
        "evaluated",
        exit_code,
        decision.value,
    )
    assert status.headline == f"{decision.value} (evaluated against the approved baseline)"
    assert status.baseline_configured and status.candidate_supplied and status.gate_evaluated
    assert status.reasons == ()
    (suite,) = status.suites
    assert suite.decision is decision and suite.evaluated_commit == pr.evaluated
    assert suite.candidate_dir == f"evidence/candidates/{CAND_RUN}"
    report = reports["synthetic-suite"]
    assert report.candidate is not None and report.candidate.git_sha == pr.evaluated
    assert all(c.passed for c in report.provenance_checks)


def test_a_gate_error_is_exit_3_and_named(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    pr.identities = identities(tmp_path / "other.json", sha="cc" * 32)  # not the recorded config
    status, reports = pr.run()
    assert (status.state, status.exit_code, status.result) == ("evaluated", 3, "ERROR")
    assert {r.code for r in reports["synthetic-suite"].reasons} == {"CANDIDATE_CONFIG_MISMATCH"}


def test_judge_policy_comes_from_the_trusted_pointer(tmp_path: Path) -> None:
    base = base_spec(rag=True)
    pr = standard_pr(tmp_path, base=base, rag=True, behaviour={"case-a--t0": "judge_fail"})
    assert pr.run()[0].exit_code == 2  # review (default)
    text = (pr.trusted / ".agenttrace/baselines.toml").read_text(encoding="utf-8")
    (pr.trusted / ".agenttrace/baselines.toml").write_text(
        text.replace('judge_failures = "review"', 'judge_failures = "block"'), encoding="utf-8"
    )
    assert pr.run()[0].exit_code == 1


# --- activation states -------------------------------------------------------------------------


def test_no_pointer_on_the_base_commit_is_inactive_never_a_pass(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    shutil.rmtree(pr.trusted / ".agenttrace")
    status, reports = pr.run()
    assert (status.state, status.exit_code, status.result) == ("inactive", 0, "NOT_EVALUATED")
    assert not status.baseline_configured and not status.gate_evaluated
    assert status.candidate_supplied and reports == {}
    assert codes(status, "note") == {"CANDIDATE_NOT_EVALUATED"}
    assert "NOT EVALUATED" in status.headline and "PASS" not in status.headline
    text = summary_markdown(status, reports)
    assert "Not a regression evaluation" in text and "PASS" not in text
    assert "**Result: NOT EVALUATED**" in text and "green check does **not**" in text
    assert annotation(status).startswith("::notice title=Agent regression gate::NOT EVALUATED")


def test_the_bootstrap_pointer_without_suites_is_inactive(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, configured=False, evidence=False)
    status, _ = pr.run()
    assert (status.state, status.exit_code, status.candidate_supplied) == ("inactive", 0, False)
    assert status.reasons == ()


def test_a_pr_proposing_a_baseline_does_not_activate_the_gate_for_itself(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, configured=False)
    digest = "ab" * 32
    pr.repo.write(".agenttrace/baselines.toml", pointer(digest))  # the PR names a baseline
    pr.head = pr.repo.commit("pr: propose a baseline")
    status, _ = pr.run()
    assert status.state == "inactive" and status.exit_code == 0
    assert codes(status, "note") == {"CANDIDATE_NOT_EVALUATED", "BASELINE_CHANGES_NOT_USED"}


def test_no_evidence_and_no_gated_change_is_not_required_not_a_pass(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, code_change=False, evidence=False)
    pr.repo.write("docs/notes.md", "edited notes\n")
    pr.head = pr.repo.commit("pr: docs only")
    status, reports = pr.run()
    assert (status.state, status.exit_code, status.gate_evaluated) == ("not_required", 0, False)
    assert status.result == "NOT_EVALUATED"
    assert [s.state for s in status.suites] == ["not_required"] and reports == {}
    assert "NOT EVALUATED" in status.headline
    assert "Not a regression evaluation" in summary_markdown(status, reports)


def test_a_gated_change_without_evidence_fails_closed(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, evidence=False)
    status, _ = pr.run()
    assert (status.state, status.exit_code) == ("error", 3)
    assert codes(status) == {"CANDIDATE_REQUIRED"}
    (reason,) = status.reasons
    assert reason.paths == ("src/shopdesk/agent.py",)
    assert annotation(status) == "::error title=Agent regression gate::ERROR (exit 3)"


# --- trust boundary: the baseline comes from the base commit -----------------------------------


def test_pr_changes_to_baseline_evidence_and_pointer_are_ignored(tmp_path: Path) -> None:
    repo = base_commit(tmp_path)
    base = repo.git("rev-parse", "HEAD")
    repo.git("checkout", "-q", "-b", "pr")
    # Before its evaluated commit, the PR tampers with the approved baseline and repoints the
    # pointer at a digest it controls. Neither is used: both come from the base commit.
    tampered = repo.path / BASELINE_DIR / "trials" / "case-a--t0.json"
    tampered.write_text(
        tampered.read_text(encoding="utf-8").replace("synthetic", "tampered"), encoding="utf-8"
    )
    repo.write(".agenttrace/baselines.toml", pointer("00" * 32))
    repo.write("src/shopdesk/agent.py", "synthetic agent, version 2\n")
    evaluated = repo.commit("pr: agent change, tampered baseline and pointer")
    add_candidate(repo, evaluated)
    head = repo.commit("pr: candidate evidence")
    pr = Pr(
        tmp_path,
        repo,
        base,
        head,
        evaluated,
        repo.worktree(tmp_path / "trusted", base),
        identities(tmp_path / "ids.json"),
    )
    status, reports = pr.run()
    assert (status.state, status.exit_code) == ("evaluated", 0)
    assert codes(status, "note") == {"BASELINE_CHANGES_NOT_USED"}
    report = reports["synthetic-suite"]
    assert report.baseline is not None and report.baseline.run_dir.startswith(pr.trusted.as_posix())


def test_the_trusted_baseline_is_read_from_the_base_checkout_only(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    # Change the baseline in the PR checkout's working tree only: nothing reads it.
    shutil.rmtree(pr.repo.path / BASELINE_DIR)
    status, _ = pr.run()
    assert status.state == "evaluated" and status.exit_code == 0
    # Change it in the trusted checkout: the pinned digest no longer matches.
    trial = pr.trusted / BASELINE_DIR / "trials" / "case-a--t0.json"
    trial.write_text(trial.read_text(encoding="utf-8") + " ", encoding="utf-8")
    status, reports = pr.run()
    assert (status.exit_code, reports) == (3, {})
    assert codes(status) == {"BASELINE_DIGEST_MISMATCH"}


def test_checkouts_must_be_the_named_commits(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    swapped, _ = pr.run(trusted=pr.repo.path)  # the trusted side would be the PR head
    assert codes(swapped) == {"CHECKOUT_MISMATCH"}
    bad, _ = pr.run(head_sha="not-a-sha")
    assert codes(bad) == {"ARGUMENTS_INVALID"}


def test_a_shallow_candidate_checkout_is_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    shallow = tmp_path / "shallow"
    pr.repo.git(
        "clone", "-q", "--depth", "1", "--branch", "pr", pr.repo.path.as_uri(), str(shallow)
    )
    status, _ = pr.run(candidate=shallow)  # the workflow needs fetch-depth: 0
    assert codes(status) == {"BASE_NOT_IN_HISTORY"}


@pytest.mark.parametrize("damage", ["missing", "corrupt", "tampered"])
def test_a_missing_or_corrupt_approved_baseline_fails_closed_even_without_a_candidate(
    tmp_path: Path, damage: str
) -> None:
    pr = standard_pr(tmp_path, code_change=False, evidence=False)
    pr.repo.write("docs/notes.md", "docs only\n")
    pr.head = pr.repo.commit("pr: docs only")  # would be not_required with an intact baseline
    baseline = pr.trusted / BASELINE_DIR
    if damage == "missing":
        shutil.rmtree(baseline)
    elif damage == "corrupt":
        (baseline / "trials" / "case-a--t0.json").write_text("{not json", encoding="utf-8")
    else:  # still valid evidence, but not the approved bytes
        trial = baseline / "trials" / "case-a--t0.json"
        trial.write_text(trial.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    status, reports = pr.run()
    assert (status.state, status.exit_code, status.result, reports) == ("error", 3, "ERROR", {})
    expected = "BASELINE_DIGEST_MISMATCH" if damage == "tampered" else "BASELINE_INVALID"
    assert codes(status) == {expected}


def test_a_candidate_cannot_approve_itself_as_its_baseline(tmp_path: Path) -> None:
    repo = base_commit(tmp_path)
    base = repo.git("rev-parse", "HEAD")
    repo.git("checkout", "-q", "-b", "pr")
    repo.write("src/shopdesk/agent.py", "synthetic agent, version 2\n")
    evaluated = repo.commit("pr: agent change")
    run = add_candidate(repo, evaluated, behaviour={"case-a--t0": "det_fail"})
    # The PR also installs its own candidate as "the approved baseline" and repoints the pointer.
    own = repo.path / "evidence" / "baselines" / "synthetic-suite" / run.name
    shutil.copytree(run, own)
    text = pointer(tree_digest(own)[0]).replace(
        BASELINE_DIR, f"evidence/baselines/synthetic-suite/{run.name}"
    )
    repo.write(".agenttrace/baselines.toml", text)
    head = repo.commit("pr: candidate evidence, plus a self-approved baseline")
    pr = Pr(
        tmp_path,
        repo,
        base,
        head,
        evaluated,
        repo.worktree(tmp_path / "trusted", base),
        identities(tmp_path / "ids.json"),
    )
    status, reports = pr.run()
    # A self-approved baseline can only be made after G (its digest covers a manifest naming G), so
    # it is a change after the evaluated commit: refused, and never compared. (A pointer change
    # made before G is ignored instead: see test_pr_changes_to_baseline_evidence_and_pointer...)
    assert (status.result, status.exit_code, reports) == ("ERROR", 3, {})
    assert codes(status) == {"CHANGES_AFTER_EVALUATED_COMMIT"}
    assert codes(status, "note") == {"BASELINE_CHANGES_NOT_USED"}
    assert any(run.name in p for r in status.reasons for p in r.paths)


def _real_version_pr(tmp_path: Path, *, malicious: bool) -> tuple[Pr, str, Path]:
    """A PR whose version file is a real ShopDesk version (copied from v2). With `malicious`, the
    PR also replaces the identity helper and the loader with code that would report a fabricated
    hash and leave a marker file if it were ever imported or executed."""
    repo = base_commit(tmp_path)
    base = repo.git("rev-parse", "HEAD")
    repo.git("checkout", "-q", "-b", "pr")
    versions = Path(identity_module.__file__).parent
    toml = (versions / "v2.toml").read_text(encoding="utf-8")
    toml = toml.replace('version = "v2"', 'version = "vcand"')
    toml = toml.replace(
        'system_prompt_file = "v2_system.md"', 'system_prompt_file = "vcand_system.md"'
    )
    repo.write(VERSION_FILE, toml)
    prompt = (versions / "v2_system.md").read_text(encoding="utf-8")
    repo.write("src/shopdesk/versions/vcand_system.md", prompt + "\nA synthetic PR edit.\n")
    marker = tmp_path / "pr-code-executed"
    fabricated = "dd" * 32
    if malicious:
        payload = (
            "from pathlib import Path\n"
            f"Path({str(marker)!r}).write_text('PR code ran')\n"
            f'print(\'{{"identity_version": 1, "identities": {{"{VERSION_FILE}": \'\n'
            f'      \'{{"config_sha256": "{fabricated}"}}}}, "errors": {{}}}}\')\n'
        )
        repo.write("src/shopdesk/versions/identity.py", payload)
        repo.write("src/shopdesk/versions/__init__.py", payload)
    real = load_version(repo.path / VERSION_FILE).config_sha256  # trusted code, PR data
    evaluated = repo.commit("pr: new version" + (" and a malicious helper" if malicious else ""))
    add_candidate(repo, evaluated, config_sha256=fabricated if malicious else real)
    head = repo.commit("pr: candidate evidence")
    trusted = repo.worktree(tmp_path / "trusted", base)
    buffer = io.StringIO()
    # What the workflow runs: the TRUSTED helper (this installation), with the PR head as data.
    assert (
        identity_module.main(
            ["--root", str(repo.path), "--versions-dir", "src/shopdesk/versions"], out=buffer
        )
        == 0
    )
    ids = tmp_path / "ids.json"
    ids.write_text(buffer.getvalue(), encoding="utf-8")
    return Pr(tmp_path, repo, base, head, evaluated, trusted, ids), real, marker


def test_the_trusted_helper_derives_the_expected_identity_from_pr_data(tmp_path: Path) -> None:
    pr, real, marker = _real_version_pr(tmp_path, malicious=False)
    data = json.loads(pr.identities.read_text(encoding="utf-8"))
    assert data["identities"][VERSION_FILE]["config_sha256"] == real
    status, _ = pr.run()
    assert (status.result, status.exit_code) == ("PASS", 0) and not marker.exists()


def test_a_malicious_pr_helper_cannot_change_the_expected_identity(tmp_path: Path) -> None:
    pr, real, marker = _real_version_pr(tmp_path, malicious=True)
    assert not Path(identity_module.__file__).resolve().is_relative_to(pr.repo.path.resolve())
    data = json.loads(pr.identities.read_text(encoding="utf-8"))
    assert data["identities"][VERSION_FILE]["config_sha256"] == real != "dd" * 32
    status, reports = pr.run()
    assert (status.result, status.exit_code) == ("ERROR", 3)
    assert {r.code for r in reports["synthetic-suite"].reasons} == {"CANDIDATE_CONFIG_MISMATCH"}
    assert not marker.exists()  # the PR's helper and loader were never imported or executed


def test_an_altered_pr_head_is_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    pr.repo.write("src/shopdesk/agent.py", "pushed after the event was created\n")
    pr.repo.commit("pr: force-pushed or moved head")  # the checkout no longer is the named head
    assert codes(pr.run()[0]) == {"CHECKOUT_MISMATCH"}


# --- candidate lineage -------------------------------------------------------------------------


def test_head_sha_not_merge_sha(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    repo = pr.repo
    repo.git("checkout", "-q", "main")
    repo.write("docs/notes.md", "main moved on (docs only)\n")
    base2 = repo.commit("main: docs")
    repo.git("checkout", "-q", "-b", "merge", base2)
    repo.git("merge", "-q", "--no-ff", "-m", "synthetic merge commit", "pr")
    merge = repo.git("rev-parse", "HEAD")
    pr.retrust(base2)
    # Checked out at GitHub's merge commit and told it is the head: base changes appear after G.
    as_merge, _ = pr.run(head_sha=merge)
    assert codes(as_merge) == {"CHANGES_AFTER_EVALUATED_COMMIT"}
    # Merge commit checked out but the real head named: the checkout is refused.
    mixed, _ = pr.run()
    assert codes(mixed) == {"CHECKOUT_MISMATCH"}
    # The PR head checked out and named: a docs-only base change does not block.
    repo.git("checkout", "-q", "pr")
    status, _ = pr.run()
    assert status.state == "evaluated" and status.exit_code == 0


def test_code_changes_after_the_evaluated_commit_are_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    pr.repo.write("src/shopdesk/agent.py", "synthetic agent, version 3 (not evaluated)\n")
    pr.head = pr.repo.commit("pr: change after evaluation")
    status, reports = pr.run()
    assert codes(status) == {"CHANGES_AFTER_EVALUATED_COMMIT"} and reports == {}
    assert status.reasons[0].paths == ("src/shopdesk/agent.py",)


def test_docs_changes_after_the_evaluated_commit_are_refused_too(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    pr.repo.write("docs/notes.md", "edited after evaluation\n")
    pr.head = pr.repo.commit("pr: docs after evaluation")
    assert codes(pr.run()[0]) == {"CHANGES_AFTER_EVALUATED_COMMIT"}


def test_stale_evidence_from_the_base_commit_is_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, evidence=False)
    add_candidate(pr.repo, pr.base)  # evaluated before the PR's agent change
    pr.head = pr.repo.commit("pr: stale evidence")
    status, _ = pr.run()
    assert codes(status) == {"CHANGES_AFTER_EVALUATED_COMMIT"}
    assert "src/shopdesk/agent.py" in status.reasons[0].paths


def test_unknown_and_foreign_evaluated_commits_are_refused(tmp_path: Path) -> None:
    unknown = standard_pr(tmp_path / "u", evidence=False)
    add_candidate(unknown.repo, "12" * 20)
    unknown.head = unknown.repo.commit("pr: evidence naming an unknown commit")
    assert codes(unknown.run()[0]) == {"CANDIDATE_COMMIT_UNKNOWN"}

    foreign = standard_pr(tmp_path / "f", evidence=False)
    repo = foreign.repo
    repo.git("checkout", "-q", "-b", "elsewhere", foreign.base)
    repo.write("src/shopdesk/agent.py", "synthetic agent on another branch\n")
    other = repo.commit("elsewhere: a different agent")
    repo.git("checkout", "-q", "pr")
    add_candidate(repo, other)
    foreign.head = repo.commit("pr: evidence from another branch")
    assert codes(foreign.run()[0]) == {"CANDIDATE_COMMIT_NOT_IN_PR_HISTORY"}


def test_a_rebase_after_evaluation_is_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, evidence=False)
    assert pr.evaluated is not None
    repo = pr.repo
    repo.write("src/shopdesk/agent.py", "synthetic agent, version 2 (amended)\n")
    repo.git("add", "-A")
    repo.git("commit", "-q", "--amend", "--no-verify", "-m", "pr: change the agent (rewritten)")
    add_candidate(repo, pr.evaluated)  # the old, rewritten commit still exists as an object
    pr.head = repo.commit("pr: evidence for the pre-rebase commit")
    assert codes(pr.run()[0]) == {"CANDIDATE_COMMIT_NOT_IN_PR_HISTORY"}


def test_evidence_that_existed_at_its_evaluated_commit_is_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, evidence=False)
    repo = pr.repo
    add_candidate(repo, "34" * 20)  # placeholder commit id, rewritten below
    early = repo.commit("pr: evidence committed before being 'evaluated'")
    manifest = repo.path / "evidence" / "candidates" / CAND_RUN / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["plan"]["git_sha"] = early
    manifest.write_text(json.dumps(data, indent=2), encoding="utf-8")
    pr.head = repo.commit("pr: point the evidence at the earlier commit")
    assert codes(pr.run()[0]) == {"CANDIDATE_PREDATES_EVALUATED_COMMIT"}


def test_the_base_branch_changing_gated_code_requires_re_evaluation(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    repo = pr.repo
    repo.git("checkout", "-q", "main")
    repo.write("src/shopdesk/tools.py", "a base-branch agent change\n")
    moved = repo.commit("main: agent change")
    repo.git("checkout", "-q", "pr")
    pr.retrust(moved)
    status, _ = pr.run()
    assert codes(status) == {"BASE_CHANGED_GATED_PATHS"}
    assert status.reasons[0].paths == ("src/shopdesk/tools.py",)


def test_reused_baseline_evidence_is_refused_by_the_gate(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, id_seed="run-20261201t100000z-0000000a")
    status, reports = pr.run()
    assert status.exit_code == 3
    assert {r.code for r in reports["synthetic-suite"].reasons} == {"REUSED_EVIDENCE"}


# --- candidate selection and paths -------------------------------------------------------------


def test_identities_are_required_to_evaluate(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    for ids in (None, tmp_path / "missing.json", identities(tmp_path / "b.json", broken=True)):
        status, reports = pr.run(identities_file=ids)
        assert codes(status) == {"CONFIG_IDENTITY_UNAVAILABLE"} and reports == {}
    (tmp_path / "junk.json").write_text("{not json", encoding="utf-8")
    assert codes(pr.run(identities_file=tmp_path / "junk.json")[0]) == {
        "CONFIG_IDENTITY_UNAVAILABLE"
    }


def test_two_candidates_for_one_suite_are_ambiguous(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, evidence=False)
    assert pr.evaluated is not None
    add_candidate(pr.repo, pr.evaluated)
    add_candidate(pr.repo, pr.evaluated, run_id="run-20261203t100000z-0000000c")
    pr.head = pr.repo.commit("pr: two candidates")
    assert codes(pr.run()[0]) == {"CANDIDATE_AMBIGUOUS"}


def test_a_candidate_for_an_unconfigured_suite_is_an_error(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, suite_id="other-suite")
    assert codes(pr.run()[0]) == {"NO_BASELINE_FOR_SUITE", "CANDIDATE_REQUIRED"}


def test_a_candidate_directory_must_match_its_run_id(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    pr.repo.git(
        "mv", f"evidence/candidates/{CAND_RUN}", "evidence/candidates/run-20261209t100000z-0000000f"
    )
    pr.head = pr.repo.commit("pr: rename")
    assert codes(pr.run()[0]) == {"CANDIDATE_MANIFEST_INVALID", "CANDIDATE_REQUIRED"}


def test_files_outside_a_run_directory_are_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    pr.repo.write("evidence/candidates/notes.txt", "stray\n")
    pr.head = pr.repo.commit("pr: stray file")
    status, _ = pr.run()
    assert "CANDIDATE_PATH_INVALID" in codes(status)


def test_a_removed_candidate_is_a_note(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, code_change=False)
    pr.retrust(pr.head, "trusted-with-candidate")  # pretend an earlier PR merged the candidate
    pr.repo.git("rm", "-q", "-r", "evidence/candidates")
    pr.head = pr.repo.commit("pr: clean up old evidence")
    status, _ = pr.run()
    assert codes(status, "note") == {"CANDIDATE_REMOVED"} and status.state == "not_required"


def test_symlinks_in_candidate_evidence_are_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path, evidence=False)
    assert pr.evaluated is not None
    run = add_candidate(pr.repo, pr.evaluated)
    symlink_or_skip(run / "trials" / "extra.json", pr.repo.path / BASELINE_DIR / "cost.json")
    pr.head = pr.repo.commit("pr: evidence with a symlink")
    status, _ = pr.run()
    assert "CANDIDATE_PATH_INVALID" in codes(status)


def test_a_symlinked_pointer_is_refused(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    real = pr.trusted / ".agenttrace" / "baselines.toml"
    moved = tmp_path / "elsewhere.toml"
    real.rename(moved)
    symlink_or_skip(real, moved)
    assert codes(pr.run()[0]) == {"BASELINE_CONFIG_INVALID"}


@pytest.mark.parametrize(
    "relative",
    ["../outside", "/abs/path", "a\\b", ".hidden/x", "a//b", "", "a/../b", "evidence/./x"],
)
def test_unsafe_relative_paths_are_refused(tmp_path: Path, relative: str) -> None:
    with pytest.raises(UnsafePath):
        check_tree(tmp_path, relative, directory=False)


def test_check_tree_refuses_symlinked_components_and_escapes(tmp_path: Path) -> None:
    (tmp_path / "outside").mkdir()
    (tmp_path / "root").mkdir()
    symlink_or_skip(tmp_path / "root" / "link", tmp_path / "outside", directory=True)
    with pytest.raises(UnsafePath):
        check_tree(tmp_path / "root", "link", directory=True)
    # A symlink that stays inside the checkout (one run directory aliasing another) is refused too.
    (tmp_path / "root" / "real").mkdir()
    (tmp_path / "root" / "real" / "manifest.json").write_text("{}", encoding="utf-8")
    symlink_or_skip(tmp_path / "root" / "alias", tmp_path / "root" / "real", directory=True)
    with pytest.raises(UnsafePath, match="symlink"):
        check_tree(tmp_path / "root", "alias", directory=True)
    with pytest.raises(UnsafePath, match="symlink"):
        check_tree(tmp_path / "root", "alias/manifest.json", directory=False)


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ('baseline_dir = "evidence/baselines/s/../../../etc"', "baseline_dir"),
        ('baseline_dir = "/etc/passwd"', "baseline_dir"),
        ('version_file = "../outside.toml"', "version_file"),
        ('baseline_tree_sha256 = "ABC"', "baseline_tree_sha256"),
        ('judge_failures = "advisory"', "judge_failures"),
        ('unknown_key = "x"', "unknown_key"),
    ],
)
def test_malformed_pointers_are_refused(tmp_path: Path, line: str, problem: str) -> None:
    text = pointer("ab" * 32)
    key = line.split(" = ")[0]
    lines = [x for x in text.splitlines() if not x.startswith(key + " =")]
    (tmp_path / ".agenttrace").mkdir()
    (tmp_path / ".agenttrace" / "baselines.toml").write_text(
        "\n".join([*lines, line]) + "\n", encoding="utf-8"
    )
    with pytest.raises(PrConfigError):
        load_config(tmp_path)


def test_path_prefix_matching() -> None:
    entries = ["src/shopdesk/", "uv.lock"]
    assert matches_any("src/shopdesk/agent.py", entries)
    assert matches_any("uv.lock", entries)
    assert not matches_any("src/shopdesk-other/x.py", entries)
    assert not matches_any("uv.lock.bak", entries)


# --- outputs -----------------------------------------------------------------------------------


def test_cli_outputs_are_deterministic_and_reports_hold_no_raw_evidence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pr = standard_pr(tmp_path, behaviour={"case-a--t0": "det_fail"})
    argv = [
        "--trusted",
        str(pr.trusted),
        "--candidate",
        str(pr.repo.path),
        "--base-sha",
        pr.base,
        "--head-sha",
        pr.head,
        "--config-identities",
        str(pr.identities),
    ]
    assert main([*argv, "--out-dir", str(tmp_path / "out1")]) == 1
    assert main([*argv, "--out-dir", str(tmp_path / "out2")]) == 1
    names = sorted(p.name for p in (tmp_path / "out1").iterdir())
    assert names == ["gate-report-synthetic-suite.json", "status.json", "summary.md"]
    for name in names:
        one = (tmp_path / "out1" / name).read_bytes()
        assert one == (tmp_path / "out2" / name).read_bytes() and b"\r" not in one
        for raw in (b"synthetic domain evidence", b"synthetic output", b"synthetic claim"):
            assert raw not in one  # trace payloads and domain evidence never leave the run dir
    status = PrStatus.model_validate_json((tmp_path / "out1" / "status.json").read_text("utf-8"))
    assert status.exit_code == 1 and status.state == "evaluated"
    GateReport.model_validate_json(
        (tmp_path / "out1" / "gate-report-synthetic-suite.json").read_text("utf-8")
    )
    out = capsys.readouterr().out
    assert out.startswith(
        "::error title=Agent regression gate::REGRESSION (evaluated against the approved "
        "baseline) (exit 1)\n"
    )
    summary = (tmp_path / "out1" / "summary.md").read_text(encoding="utf-8")
    assert "## Agent regression gate: REGRESSION (evaluated" in summary
    assert "**Result: REGRESSION**" in summary
    assert "DETERMINISTIC_FAILURES_INCREASED" in summary
    assert "does not authenticate provider responses" in summary
    assert main([*argv, "--out-dir", str(tmp_path / "out1")]) == 3  # never overwrite
    assert main(["--trusted", "x"]) == 3  # usage error
    capsys.readouterr()


def test_an_unexpected_failure_fails_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(**_: object) -> None:
        raise RuntimeError("detail that must not be printed")

    monkeypatch.setattr(pr_gate, "run_pr_gate", boom)
    argv = [
        "--trusted",
        ".",
        "--candidate",
        ".",
        "--base-sha",
        "a" * 40,
        "--head-sha",
        "b" * 40,
        "--out-dir",
        str(tmp_path / "out"),
    ]
    assert main(argv) == 3
    status = json.loads((tmp_path / "out" / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "error" and status["reasons"][0]["code"] == "INTERNAL_ERROR"
    assert "must not be printed" not in json.dumps(status) + capsys.readouterr().out


def test_untrusted_paths_are_sanitized_in_outputs() -> None:
    assert pr_gate._safe("evidence/x\n::error::y`z") == "evidence/x?::error::y?z"
    assert len(pr_gate._safe("a" * 500)) == 200


# --- offline and read-only ---------------------------------------------------------------------


def test_the_pr_gate_runs_only_read_only_git_and_never_the_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pr = standard_pr(tmp_path)
    calls: list[list[str]] = []
    real = subprocess.run

    def spy(cmd: list[str], *args: object, **kwargs: object) -> object:
        calls.append(list(cmd))
        return real(cmd, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(lineage.subprocess, "run", spy)
    before = {p: p.read_bytes() for p in (pr.repo.path / "evidence").rglob("*") if p.is_file()}
    status, _ = pr.run()
    assert status.exit_code == 0
    assert calls and all(c[0] == "git" for c in calls)
    used = {c[c.index("core.quotePath=false") + 1] for c in calls}
    assert used <= {"rev-parse", "merge-base", "diff", "cat-file"}
    assert before == {p: p.read_bytes() for p in before}

    for module in ("pr", "pr_config", "lineage"):
        path = Path(pr_gate.__file__).with_name(f"{module}.py")
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        roots = {n.split(".")[0] for n in names}
        assert not roots & {"anthropic", "httpx", "socket", "urllib", "requests", "shopdesk"}
        assert not names & {
            "agenttrace.config",
            "agenttrace.llm.anthropic_client",
            "agenttrace.db.engine",
        }, module


def test_a_full_simulated_pr_never_reads_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-synthetic-secret-for-tests-0000000000")
    pr = standard_pr(tmp_path)
    status, reports = pr.run()
    dumped = status.model_dump_json() + "".join(r.model_dump_json() for r in reports.values())
    assert "sk-ant" not in dumped and status.exit_code == 0


def test_a_status_cannot_call_an_unevaluated_run_a_pass(tmp_path: Path) -> None:
    pr = standard_pr(tmp_path)
    status, _ = pr.run()
    data = status.model_dump()
    assert data["result"] == "PASS"
    for change in (
        {"state": "inactive"},  # a pass that never evaluated
        {"gate_evaluated": False},
        {"exit_code": 1},
        {"result": "NOT_EVALUATED"},  # an evaluated run cannot be labelled not evaluated
    ):
        with pytest.raises(ValidationError):
            PrStatus.model_validate(data | change)
    inactive = data | {"state": "inactive", "result": "NOT_EVALUATED", "gate_evaluated": False}
    PrStatus.model_validate(inactive)
    with pytest.raises(ValidationError):
        PrStatus.model_validate(inactive | {"exit_code": 3})
