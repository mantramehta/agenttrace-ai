"""M6.2: the approved public-demo dataset and every reason the seeder refuses evidence.

Offline: no database. The approved evidence is the real, sanitized, fictional ShopDesk data
committed under evidence/; tampering is done on copies in tmp_path. Nothing is read from runs/.
"""

import json
import shutil
from pathlib import Path

import pytest

from agenttrace.demo.allowlist import (
    REDACTION_MARKER,
    AllowedRun,
    Allowlist,
    AllowlistError,
    load_allowlist,
)
from agenttrace.demo.seed import SeedRefused, unredacted_signatures, validate_approved
from agenttrace.gate.evidence import tree_digest

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / "deploy" / "demo" / "evidence.toml"
BASELINE = "run-20261214t120914z-38028e82"
CANDIDATE = "run-20261217t025934z-a510c6f8"


def entry(**over: str) -> dict[str, str]:
    base = {
        "run_id": BASELINE,
        "path": f"evidence/baselines/shopdesk-rag/{BASELINE}",
        "tree_sha256": "a" * 64,
        "suite_id": "shopdesk-rag",
        "verdict": "PASS",
        "label": "synthetic test entry",
    }
    return base | over


def mirror(tmp_path: Path, runs: tuple[AllowedRun, ...] | None = None) -> Path:
    """A scratch repository root holding copies of the approved evidence directories."""
    for run in runs or load_allowlist(ALLOWLIST).runs:
        shutil.copytree(ROOT / run.path, tmp_path / run.path)
    return tmp_path


def trial_file(root: Path, run: AllowedRun) -> Path:
    return next((root / run.path / "trials").glob("*.json"))


def with_digest(run: AllowedRun, root: Path) -> AllowedRun:
    """What an attacker who also edits the allowlist would write."""
    return run.model_copy(update={"tree_sha256": tree_digest(root / run.path)[0]})


# --- the committed allowlist -----------------------------------------------------------------


def test_the_committed_allowlist_names_exactly_the_two_approved_runs() -> None:
    allowlist = load_allowlist(ALLOWLIST)
    assert [(r.run_id, r.suite_id, r.verdict) for r in allowlist.runs] == [
        (BASELINE, "shopdesk-rag", "PASS"),
        (CANDIDATE, "shopdesk-rag", "INCONCLUSIVE"),
    ]
    assert [r.tree_sha256 for r in allowlist.runs] == [
        "a33f79b5b99f944d54a1434740447e2e500fdeabb6739d986e0b6038a407ddc3",
        "ea0b0425bc3310f441914cab365343c9096b445ace79e7f7cd47e79bfb09868c",
    ]
    for run in allowlist.runs:
        assert run.path.startswith("evidence/") and "runs" not in run.path.split("/")


def test_every_approved_directory_matches_its_pinned_digest_and_validates() -> None:
    for run in load_allowlist(ALLOWLIST).runs:
        evidence = validate_approved(
            ROOT, run
        )  # digest, full validation, id/suite/verdict, signatures
        assert evidence.tree_sha256 == run.tree_sha256
        assert evidence.run.result.verdict.value == run.verdict


def test_the_inconclusive_candidate_keeps_its_recorded_outcomes() -> None:
    run = next(r for r in load_allowlist(ALLOWLIST).runs if r.run_id == CANDIDATE)
    result = validate_approved(ROOT, run).run.result
    (trial,) = result.trials
    assert (result.verdict.value, trial.outcome.value, result.critical_violations) == (
        "INCONCLUSIVE",
        "errored",
        0,
    )
    outcomes = {r.assertion_id: r.outcome.value for r in trial.evaluation.results}  # type: ignore[union-attr]
    assert outcomes.pop("groundedness") == "error"  # the judge's response was invalid
    assert set(outcomes.values()) == {"passed"} and len(outcomes) == 14  # every deterministic check
    assert sum(r.critical for r in trial.evaluation.results) == 3  # type: ignore[union-attr]


def test_the_fingerprint_and_manifest_change_with_any_entry() -> None:
    allowlist = load_allowlist(ALLOWLIST)
    manifest = allowlist.manifest()
    assert manifest["runs"] == {r.run_id: r.tree_sha256 for r in allowlist.runs}
    changed = Allowlist(
        schema_version=1,
        runs=(allowlist.runs[0].model_copy(update={"tree_sha256": "b" * 64}), allowlist.runs[1]),
    )
    assert changed.fingerprint() != allowlist.fingerprint()
    assert changed.manifest() != manifest


# --- the allowlist format refuses unsafe entries ---------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"path": f"runs/live/{BASELINE}"},  # the private directory
        {"path": f"evidence/runs/live/{BASELINE}"},
        {"path": f"/abs/evidence/{BASELINE}"},
        {"path": f"evidence/../{BASELINE}"},
        {"path": f"evidence\\baselines\\{BASELINE}"},
        {"path": f"elsewhere/{BASELINE}"},  # not under evidence/
        {
            "path": "evidence/baselines/shopdesk-rag/run-20261214t120914z-00000000"
        },  # not this run id
        {"run_id": "not-a-run-id"},
        {"tree_sha256": "XYZ"},
        {"verdict": "PASSED"},
        {"suite_id": "Bad Suite"},
        {"label": ""},
    ],
)
def test_unsafe_or_malformed_entries_are_refused(bad: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        AllowedRun.model_validate(entry(**bad))


def test_duplicates_and_unknown_keys_are_refused() -> None:
    one = AllowedRun.model_validate(entry())
    with pytest.raises(ValueError):
        Allowlist(schema_version=1, runs=(one, one))
    with pytest.raises(ValueError):
        AllowedRun.model_validate({**entry(), "extra": "x"})
    with pytest.raises(ValueError):
        Allowlist(schema_version=1, runs=())


def test_a_missing_or_garbled_allowlist_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(AllowlistError):
        load_allowlist(tmp_path / "missing.toml")
    (tmp_path / "bad.toml").write_text("schema_version = [", encoding="utf-8")
    with pytest.raises(AllowlistError):
        load_allowlist(tmp_path / "bad.toml")
    (tmp_path / "empty.toml").write_text("schema_version = 1\n", encoding="utf-8")
    with pytest.raises(AllowlistError):
        load_allowlist(tmp_path / "empty.toml")


# --- the seeder refuses modified, missing, unapproved or unsafe evidence ---------------------


def test_modified_evidence_is_rejected_by_its_digest(tmp_path: Path) -> None:
    allowlist = load_allowlist(ALLOWLIST)
    root = mirror(tmp_path)
    trial = trial_file(root, allowlist.runs[0])
    trial.write_text(trial.read_text(encoding="utf-8") + " ", encoding="utf-8")
    with pytest.raises(SeedRefused, match="approved digest"):
        validate_approved(root, allowlist.runs[0])
    validate_approved(root, allowlist.runs[1])  # the other copy is untouched


def test_an_extra_or_missing_file_is_rejected(tmp_path: Path) -> None:
    allowlist = load_allowlist(ALLOWLIST)
    root = mirror(tmp_path)
    (root / allowlist.runs[0].path / "notes.txt").write_text("extra", encoding="utf-8")
    with pytest.raises(SeedRefused):
        validate_approved(root, allowlist.runs[0])
    (root / allowlist.runs[1].path / "cost.json").unlink()
    with pytest.raises(SeedRefused):
        validate_approved(root, allowlist.runs[1])


def test_a_missing_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(SeedRefused, match="missing, unsafe or outside"):
        validate_approved(tmp_path, load_allowlist(ALLOWLIST).runs[0])


def test_unsanitized_evidence_cannot_be_seeded_even_if_its_digest_is_approved(
    tmp_path: Path,
) -> None:
    """An attacker who edits the evidence AND the allowlist still cannot get a real signature in."""
    allowlist = load_allowlist(ALLOWLIST)
    root = mirror(tmp_path)
    trial = trial_file(root, allowlist.runs[0])
    text = trial.read_text(encoding="utf-8")
    assert text.count(REDACTION_MARKER) == 9
    trial.write_text(
        text.replace(REDACTION_MARKER, "CAQS-opaque-provider-signature", 1), encoding="utf-8"
    )
    forged = with_digest(allowlist.runs[0], root)  # the digest now matches the tampered bytes
    assert unredacted_signatures(root / forged.path) == 1
    with pytest.raises(SeedRefused, match="unredacted provider signature"):
        validate_approved(root, forged)


def test_a_run_that_differs_from_its_allowlist_entry_is_rejected() -> None:
    allowlist = load_allowlist(ALLOWLIST)
    for update in ({"verdict": "FAIL"}, {"suite_id": "shopdesk-refunds"}):
        with pytest.raises(SeedRefused, match="differs from its allowlist entry"):
            validate_approved(ROOT, allowlist.runs[0].model_copy(update=update))


def test_the_private_runs_directory_and_symlinks_are_never_read(tmp_path: Path) -> None:
    allowlist = load_allowlist(ALLOWLIST)
    # The format itself refuses runs/ (see above); even a hand-built entry cannot reach it.
    forged = allowlist.runs[0].model_copy(update={"path": f"runs/live/{BASELINE}"})
    with pytest.raises(SeedRefused):
        validate_approved(ROOT, forged)
    link_root = mirror(tmp_path)
    target = tmp_path / "elsewhere"
    shutil.move(str(link_root / "evidence"), str(target))
    try:
        (link_root / "evidence").symlink_to(target, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this platform does not allow creating symlinks")
    with pytest.raises(SeedRefused):
        validate_approved(link_root, allowlist.runs[0])


def test_the_signature_scan_counts_only_non_marker_signatures(tmp_path: Path) -> None:
    (tmp_path / "a.json").write_text(
        json.dumps(
            {"x": [{"signature": REDACTION_MARKER + " sha256 ab"}, {"signature": "CAQS123"}]}
        ),
        encoding="utf-8",
    )
    assert unredacted_signatures(tmp_path) == 1
