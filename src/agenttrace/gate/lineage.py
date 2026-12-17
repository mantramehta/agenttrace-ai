"""Read-only git queries and the candidate lineage rules of the PR gate (M5.3).

Commits are named explicitly: the PR's BASE sha and HEAD sha from the event payload. The merge
commit GitHub creates for a pull_request run (`GITHUB_SHA`, refs/pull/N/merge) is never used: it
did not exist when the candidate was evaluated, and it mixes base changes into the PR.

Lineage rules for a candidate whose manifest records evaluated commit G (all must hold):
  L1 G is a full commit id naming a commit present in the PR head checkout's history.
  L2 G is an ancestor of (or equal to) HEAD: the evaluated code is part of this PR's history.
     A rebase after evaluation breaks this; re-evaluate.
  L3 every file changed between G and HEAD lies inside this PR's candidate evidence directories.
     Code, prompts, docs or a merge of the base branch after G all fail this.
  L4 the candidate's directory did not already exist at G (evidence is added after evaluation).
  L5 the base branch has not changed an evidence-required path since the PR's merge base, so the
     merged result runs the evaluated agent code. Update the branch and re-evaluate otherwise.

These rules tie the evidence to the PR's history; they cannot prove the evidence was produced by a
real provider call at G (an internally consistent run directory can be fabricated).

Only `rev-parse`, `cat-file`, `merge-base` and `diff --name-only` are run, with external diff
drivers and textconv disabled, no pager, no prompts. Nothing is fetched or written.
"""

import os
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from agenttrace.gate.pr_config import matches_any

COMMIT = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}


class GitError(RuntimeError):
    """A git query failed unexpectedly. The message is fixed text (no git output)."""


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), "-c", "core.quotePath=false", *args],
            capture_output=True,
            timeout=120,
            env={**os.environ, **_ENV},
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        raise GitError(f"git {args[0]} could not be run") from None
    if check and done.returncode != 0:
        raise GitError(f"git {args[0]} failed")
    return done


def head(repo: Path) -> str:
    return _git(repo, "rev-parse", "--verify", "HEAD^{commit}").stdout.decode().strip()


def is_commit(repo: Path, sha: str) -> bool:
    if not COMMIT.fullmatch(sha):
        return False
    done = _git(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}", check=False)
    return done.returncode == 0 and done.stdout.decode().strip() == sha


def is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    done = _git(repo, "merge-base", "--is-ancestor", ancestor, descendant, check=False)
    if done.returncode not in (0, 1):
        raise GitError("git merge-base failed")
    return done.returncode == 0


def merge_base(repo: Path, a: str, b: str) -> str:
    return _git(repo, "merge-base", a, b).stdout.decode().strip()


def changed_paths(repo: Path, a: str, b: str) -> tuple[str, ...]:
    """Every path that differs between commits a and b (renames count as delete + add)."""
    out = _git(
        repo,
        "diff",
        "--name-only",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        a,
        b,
        "--",
    ).stdout
    return tuple(sorted(p.decode("utf-8", "surrogateescape") for p in out.split(b"\0") if p))


def exists_at(repo: Path, sha: str, path: str) -> bool:
    return _git(repo, "cat-file", "-e", f"{sha}:{path}", check=False).returncode == 0


def lineage_problems(
    repo: Path,
    *,
    evaluated: str,
    head_sha: str,
    base_sha: str,
    candidate_dir: str,
    allowed_dirs: Sequence[str],
    evidence_required: Sequence[str] | None = None,
) -> list[tuple[str, str, tuple[str, ...]]]:
    """(code, fixed detail, offending paths) for every failed rule; empty when all hold.

    `evidence_required`: the pointer's evidence-required path entries, for L5 (None skips L5).
    """
    if not is_commit(repo, evaluated):
        return [
            (
                "CANDIDATE_COMMIT_UNKNOWN",
                "the candidate's recorded commit is not a full commit id present in the PR's "
                "history (was the branch rebased, or the evidence produced elsewhere?)",
                (),
            )
        ]
    if not is_ancestor(repo, evaluated, head_sha):
        return [
            (
                "CANDIDATE_COMMIT_NOT_IN_PR_HISTORY",
                "the candidate's recorded commit is not an ancestor of the PR head "
                "(rebased or force-pushed after evaluation?)",
                (),
            )
        ]
    problems: list[tuple[str, str, tuple[str, ...]]] = []
    prefixes = tuple(d.rstrip("/") + "/" for d in allowed_dirs)
    outside = tuple(
        p for p in changed_paths(repo, evaluated, head_sha) if not p.startswith(prefixes)
    )
    if outside:
        problems.append(
            (
                "CHANGES_AFTER_EVALUATED_COMMIT",
                "files outside the candidate evidence changed after the evaluated "
                "commit (including merges of the base branch); re-evaluate",
                outside,
            )
        )
    if exists_at(repo, evaluated, candidate_dir):
        problems.append(
            (
                "CANDIDATE_PREDATES_EVALUATED_COMMIT",
                "the candidate directory already existed at its evaluated commit",
                (),
            )
        )
    if evidence_required is not None:
        base_moved = tuple(
            p
            for p in changed_paths(repo, merge_base(repo, base_sha, head_sha), base_sha)
            if matches_any(p, evidence_required)
        )
        if base_moved:
            problems.append(
                (
                    "BASE_CHANGED_GATED_PATHS",
                    "the base branch changed evidence-required paths since this PR "
                    "branched; update the branch and re-evaluate",
                    base_moved,
                )
            )
    return problems
