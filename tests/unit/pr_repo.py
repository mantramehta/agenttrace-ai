"""Local git repositories that play out a pull request for the PR-gate tests (M5.3).

TEST DATA ONLY, in pytest's tmp_path. The run directories inside are the synthetic gate fixtures
(`gate_fixtures`): no model or scripted client produced them. Fixture git commands run with no
system or global git configuration (no autocrlf, no signing, no hooks from the user's setup), so
checked-out bytes equal written bytes and every digest is reproducible.

A standard PR:
  main:  B   base commit: agent code, the approved baseline evidence and the pointer
  pr:    B - G (agent code change: the evaluated commit) - H (candidate evidence, recording G)
The trusted checkout is a detached worktree at the base commit; the candidate checkout is the
repository itself at the head commit.
"""

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from gate_fixtures import BASE_RUN, CAND_CONFIG, RunSpec, base_spec, build, cand_spec

from agenttrace.gate.evidence import tree_digest
from agenttrace.gate.pr import PrStatus, run_pr_gate
from agenttrace.gate.report import GateReport

SUITE = "synthetic-suite"
VERSION_FILE = "src/shopdesk/versions/vcand.toml"
BASELINE_DIR = f"evidence/baselines/{SUITE}/{BASE_RUN}"
GIT_ENV = {
    "GIT_AUTHOR_NAME": "Synthetic Author",
    "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
    "GIT_COMMITTER_NAME": "Synthetic Author",
    "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
}


class GitRepo:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **GIT_ENV},
            check=True,
        )
        return done.stdout.strip()

    def write(self, rel: str, text: str) -> None:
        path = self.path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "--no-verify", "-m", message)
        return self.git("rev-parse", "HEAD")

    def worktree(self, path: Path, sha: str) -> Path:
        self.git("worktree", "add", "-q", "--detach", str(path), sha)
        return path


def pointer(digest: str | None, *, judge_failures: str = "review") -> str:
    text = 'schema_version = 1\n\n[gate]\nevidence_required_paths = ["src/shopdesk/"]\n'
    if digest is not None:
        text += (
            f"\n[suites.{SUITE}]\n"
            f'version_file = "{VERSION_FILE}"\n'
            f'baseline_dir = "{BASELINE_DIR}"\n'
            f'baseline_tree_sha256 = "{digest}"\n'
            f'judge_failures = "{judge_failures}"\n'
        )
    return text


def identities(path: Path, sha: str = CAND_CONFIG, *, broken: bool = False) -> Path:
    data: dict[str, object] = {"identity_version": 1, "identities": {}, "errors": {}}
    if broken:
        data["errors"] = {VERSION_FILE: "version file could not be read"}
    else:
        data["identities"] = {VERSION_FILE: {"version": "vcand", "config_sha256": sha}}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@dataclass
class Pr:
    root: Path
    repo: GitRepo
    base: str
    head: str
    evaluated: str | None
    trusted: Path
    identities: Path

    def run(self, **override: object) -> tuple[PrStatus, dict[str, GateReport]]:
        args: dict[str, object] = {
            "trusted": self.trusted,
            "candidate": self.repo.path,
            "base_sha": self.base,
            "head_sha": self.head,
            "identities_file": self.identities,
        }
        return run_pr_gate(**(args | override))  # type: ignore[arg-type]

    def retrust(self, sha: str, name: str = "trusted2") -> None:
        """A new trusted worktree at `sha` (for example after the base branch moved)."""
        self.base = sha
        self.trusted = self.repo.worktree(self.root / name, sha)


def base_commit(root: Path, *, configured: bool = True, base: RunSpec | None = None) -> GitRepo:
    repo = GitRepo(root / "repo")
    repo.write("src/shopdesk/agent.py", "synthetic agent, version 1\n")
    repo.write("docs/notes.md", "synthetic notes\n")
    run = build(repo.path / "evidence" / "baselines" / SUITE, base or base_spec())
    repo.write(".agenttrace/baselines.toml", pointer(tree_digest(run)[0] if configured else None))
    repo.commit("base: agent, approved baseline, pointer")
    return repo


def add_candidate(repo: GitRepo, evaluated: str, **spec: object) -> Path:
    return build(repo.path / "evidence" / "candidates", cand_spec(git_sha=evaluated, **spec))


def standard_pr(
    root: Path,
    *,
    configured: bool = True,
    base: RunSpec | None = None,
    evidence: bool = True,
    code_change: bool = True,
    **cand: object,
) -> Pr:
    repo = base_commit(root, configured=configured, base=base)
    base_sha = repo.git("rev-parse", "HEAD")
    repo.git("checkout", "-q", "-b", "pr")
    evaluated = None
    head = base_sha
    if code_change:
        repo.write("src/shopdesk/agent.py", "synthetic agent, version 2\n")
        evaluated = head = repo.commit("pr: change the agent")
    if evidence:
        add_candidate(repo, evaluated or base_sha, **cand)
        head = repo.commit("pr: add candidate evidence")
    trusted = repo.worktree(root / "trusted", base_sha)
    return Pr(root, repo, base_sha, head, evaluated, trusted, identities(root / "ids.json"))
