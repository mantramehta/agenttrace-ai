"""The PR regression gate (M5.3): GitHub Actions glue around the unchanged M5.2 gate.

    uv run python -m agenttrace.gate.pr --trusted <base checkout> --candidate <PR head checkout> \\
        --base-sha <PR base sha> --head-sha <PR head sha> \\
        [--config-identities <json from `python -m shopdesk.versions.identity`>] --out-dir <new dir>

Trust boundary. `--trusted` is a checkout of the PR's BASE commit: this code, the baseline pointer
(`.agenttrace/baselines.toml`) and the approved baseline evidence all come from there. `--candidate`
is a checkout of the PR's HEAD commit (never GitHub's merge commit) with full history, read as DATA
only: candidate evidence, version files (hashed by the base commit's helper) and git history. No PR
code is imported or executed. The two are never mixed: a PR's changes to
the pointer or to baseline evidence are reported and ignored until reviewed and merged.

States (the status says which; only `evaluated` means the gate ran on evidence):
  inactive      no pointer, or no approved suite, on the base commit (bootstrap). Not evaluated.
  not_required  a baseline is configured, no candidate was supplied and the PR changes no
                evidence-required path. Not evaluated.
  evaluated     the M5.2 gate ran for every suite that has a candidate.
  error         anything that prevents a trustworthy evaluation, including required evidence that is
                missing, an unsafe path, a lineage failure, a missing configuration identity, or
                an approved baseline that is missing, invalid or not its pinned digest (checked on
                every run once a suite is configured, evaluated or not).

`status.json`'s `result` is PASS only for an evaluated pass and NOT_EVALUATED for inactive and
not_required; a validator refuses any other combination.

Exit codes: inactive and not_required exit 0 but are reported as NOT EVALUATED, never as a pass.
evaluated returns the gate's code (the most severe suite: ERROR 3 > REGRESSION 1 > INCONCLUSIVE 2
> PASS 0). error exits 3.

Outputs in `--out-dir` (which must not exist yet): `status.json`, `summary.md` (for the GitHub
step summary) and `gate-report-<suite>.json` per evaluated suite. They hold ids, hashes, counts,
paths and fixed text only: no prompts, traces, answers or evidence values. Offline: git reads and
local files only; no network, database or secret.
"""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, TextIO

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from agenttrace.gate import lineage
from agenttrace.gate.evidence import load_evidence
from agenttrace.gate.policy import run_gate
from agenttrace.gate.pr_config import (
    BASELINES_DIR,
    CANDIDATE_FILE,
    CANDIDATES_DIR,
    SUITE_ID,
    GateConfig,
    PrConfigError,
    SuiteBaseline,
    UnsafePath,
    check_tree,
    load_config,
    matches_any,
)
from agenttrace.gate.report import (
    EXIT_CODES,
    Decision,
    Expectations,
    GateReport,
    Policy,
    to_json,
)
from agenttrace.persistence import ImportRejected

STATUS_VERSION = 1
MAX_PATHS = 20
MAX_MANIFEST_BYTES = 1_000_000
REQUIRED_CHECK_NOTE = (
    "a repository setting, not visible to this workflow; until it is configured, this check does "
    "not block merging"
)
LIMITATIONS = (
    "The gate checks consistency, the pinned baseline, the candidate's recorded identities and its "
    "git lineage. It does not authenticate provider responses and cannot prove that the agent "
    "really ran, or ran at the recorded commit: offline evidence can be fabricated.",
    "The expected configuration identity is computed by the base commit's code from this PR's "
    "version files (data only). A PR that changes how identities are computed cannot be gated by "
    "its own evidence and fails closed until that change is merged and a baseline re-approved.",
    "During bootstrap (no approved baseline) and when no evidence is required, this job succeeds "
    "without evaluating anything: a green check alone is not a regression evaluation.",
    "The workflow definition used for a pull_request run comes from the PR itself; only review "
    "(and required code-owner review, when configured) protects it.",
)
_RANK = {0: 0, 2: 1, 1: 2, 3: 3}  # PASS < INCONCLUSIVE < REGRESSION < ERROR

State = Literal["inactive", "not_required", "evaluated", "error"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PrReason(_Frozen):
    level: Literal["error", "note"]
    code: str
    detail: str
    suite_id: str | None = None
    paths: tuple[str, ...] = ()  # sanitized, at most MAX_PATHS
    paths_total: int = 0


class SuiteStatus(_Frozen):
    suite_id: str
    state: Literal["not_required", "evaluated", "error"]
    version_file: str
    baseline_dir: str
    candidate_dir: str | None
    evaluated_commit: str | None
    decision: Decision | None
    exit_code: int
    report_file: str | None


Result = Literal["PASS", "REGRESSION", "INCONCLUSIVE", "ERROR", "NOT_EVALUATED"]


class PrStatus(_Frozen):
    status_version: Literal[1] = STATUS_VERSION
    state: State
    result: Result  # PASS only for an evaluated pass; NOT_EVALUATED is never a pass
    headline: str
    exit_code: int
    base_sha: str
    head_sha: str
    workflow_installed: bool = True
    baseline_configured: bool
    candidate_supplied: bool
    gate_evaluated: bool
    required_check: str = REQUIRED_CHECK_NOTE
    candidate_dirs: tuple[str, ...]
    reasons: tuple[PrReason, ...]
    suites: tuple[SuiteStatus, ...]
    limitations: tuple[str, ...] = LIMITATIONS

    @model_validator(mode="after")
    def _consistent(self) -> "PrStatus":
        if self.result == "NOT_EVALUATED":
            ok = self.state in ("inactive", "not_required") and not self.gate_evaluated
            ok = ok and self.exit_code == 0
        elif self.result == "PASS":
            ok = self.state == "evaluated" and self.gate_evaluated and self.exit_code == 0
        else:
            ok = self.exit_code == EXIT_CODES[Decision(self.result)] and self.state in (
                "evaluated",
                "error",
            )
        if not ok:
            raise ValueError("result, state, evaluation and exit code disagree")
        return self


class _Identities(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")
    identity_version: Literal[1]
    identities: dict[str, dict[str, str]]
    errors: dict[str, str] = {}


def _safe(path: str) -> str:
    """A path for reports and summaries: printable characters only, bounded length."""
    text = "".join(c if c.isprintable() and c != "`" else "?" for c in path)
    return text if len(text) <= 200 else text[:197] + "..."


class _Collector:
    def __init__(self) -> None:
        self.reasons: list[PrReason] = []

    def add(
        self,
        level: Literal["error", "note"],
        code: str,
        detail: str,
        suite_id: str | None = None,
        paths: Sequence[str] = (),
    ) -> None:
        self.reasons.append(
            PrReason(
                level=level,
                code=code,
                detail=detail,
                suite_id=suite_id,
                paths=tuple(_safe(p) for p in list(paths)[:MAX_PATHS]),
                paths_total=len(paths),
            )
        )

    def errors(self, suite_id: str | None = None) -> bool:
        return any(r.level == "error" and r.suite_id == suite_id for r in self.reasons)


def _manifest_identity(run_dir: Path) -> tuple[str, str, str] | None:
    """(run_id, suite_id, recorded git sha) from an UNTRUSTED manifest, or None if unusable.
    These values only select a suite and name a commit to verify; the gate re-validates all."""
    path = run_dir / "manifest.json"
    try:
        if path.is_symlink() or path.stat().st_size > MAX_MANIFEST_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        run_id, plan = data["run_id"], data["plan"]
        suite_id, git_sha = plan["suite_id"], plan["git_sha"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(isinstance(v, str) for v in (run_id, suite_id, git_sha)):
        return None
    if not SUITE_ID.fullmatch(suite_id):
        return None
    return run_id, suite_id, git_sha


def _load_identities(path: Path | None) -> _Identities | None:
    if path is None or not path.is_file() or path.is_symlink():
        return None
    try:
        return _Identities.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError):
        return None


def run_pr_gate(
    *,
    trusted: Path,
    candidate: Path,
    base_sha: str,
    head_sha: str,
    identities_file: Path | None,
) -> tuple[PrStatus, dict[str, GateReport]]:
    out = _Collector()
    config: GateConfig | None = None
    candidate_dirs: list[str] = []
    suites: list[SuiteStatus] = []
    reports: dict[str, GateReport] = {}

    def finish() -> tuple[PrStatus, dict[str, GateReport]]:
        return _status(out, config, base_sha, head_sha, candidate_dirs, suites), reports

    if not (lineage.COMMIT.fullmatch(base_sha) and lineage.COMMIT.fullmatch(head_sha)):
        out.add("error", "ARGUMENTS_INVALID", "base and head must be full commit ids")
        return finish()
    try:
        if lineage.head(candidate) != head_sha:
            out.add(
                "error",
                "CHECKOUT_MISMATCH",
                "the candidate checkout is not the PR head commit (never use the merge commit)",
            )
        if lineage.head(trusted) != base_sha:
            out.add("error", "CHECKOUT_MISMATCH", "the trusted checkout is not the PR base commit")
        if not lineage.is_commit(candidate, base_sha):
            out.add(
                "error",
                "BASE_NOT_IN_HISTORY",
                "the PR base commit is not in the candidate checkout (fetch full history)",
            )
    except lineage.GitError as exc:
        out.add("error", "GIT_ERROR", str(exc))
    if out.errors():
        return finish()

    try:
        config = load_config(trusted)
    except PrConfigError as exc:
        out.add("error", "BASELINE_CONFIG_INVALID", str(exc))
        return finish()

    try:
        changed = lineage.changed_paths(
            candidate, lineage.merge_base(candidate, base_sha, head_sha), head_sha
        )
    except lineage.GitError as exc:
        out.add("error", "GIT_ERROR", str(exc))
        return finish()
    found: set[str] = set()
    invalid: list[str] = []
    for path in changed:
        if path.startswith(CANDIDATES_DIR + "/"):
            match = CANDIDATE_FILE.fullmatch(path)
            if match is None:
                invalid.append(path)
            else:
                found.add(f"{CANDIDATES_DIR}/{match['run']}")
    active = config is not None and bool(config.suites)
    if invalid:  # an inactive gate reports this but never fails the PR for it
        out.add(
            "error" if active else "note",
            "CANDIDATE_PATH_INVALID",
            f"files under {CANDIDATES_DIR}/ must be inside a run-id directory",
            paths=invalid,
        )
    for d in sorted(found):
        if (candidate / d).exists() or (candidate / d).is_symlink():
            candidate_dirs.append(d)
        else:
            out.add("note", "CANDIDATE_REMOVED", "this PR removes candidate evidence", paths=[d])
    baseline_changes = [p for p in changed if p.startswith((".agenttrace/", BASELINES_DIR + "/"))]
    if baseline_changes:
        out.add(
            "note",
            "BASELINE_CHANGES_NOT_USED",
            "this PR changes the baseline pointer or baseline evidence; the gate uses the base "
            "commit's versions, and the change applies only after review and merge",
            paths=baseline_changes,
        )

    if config is None or not active:
        if candidate_dirs:
            out.add(
                "note",
                "CANDIDATE_NOT_EVALUATED",
                "candidate evidence was supplied, but no approved baseline is configured on "
                "the base commit",
                paths=candidate_dirs,
            )
        return finish()
    if out.errors():
        return finish()
    gated = [p for p in changed if matches_any(p, config.gate.evidence_required_paths)]

    # Every approved baseline must be intact on every run, evaluated or not (fail closed).
    baselines: dict[str, Path] = {}
    for suite_id, sb in sorted(config.suites.items()):
        try:
            path = check_tree(trusted, sb.baseline_dir, directory=True)
            evidence = load_evidence(path)
        except (UnsafePath, ImportRejected) as exc:
            out.add(
                "error",
                "BASELINE_INVALID",
                f"approved baseline: {exc}",
                suite_id,
                [sb.baseline_dir],
            )
            continue
        if evidence.tree_sha256 != sb.baseline_tree_sha256:
            out.add(
                "error",
                "BASELINE_DIGEST_MISMATCH",
                "the approved baseline does not match its pinned digest",
                suite_id,
                [sb.baseline_dir],
            )
            continue
        baselines[suite_id] = path

    by_suite: dict[str, list[tuple[str, str]]] = {}
    for d in candidate_dirs:
        try:
            check_tree(candidate, d, directory=True)
        except UnsafePath as exc:
            out.add("error", "CANDIDATE_PATH_INVALID", str(exc), paths=[d])
            continue
        identity = _manifest_identity(candidate / d)
        if identity is None:
            out.add(
                "error",
                "CANDIDATE_MANIFEST_INVALID",
                "the candidate's manifest is missing, unreadable or incomplete",
                paths=[d],
            )
            continue
        run_id, suite_id, git_sha = identity
        if run_id != d.rsplit("/", 1)[1]:
            out.add(
                "error",
                "CANDIDATE_MANIFEST_INVALID",
                "the manifest's run id differs from its directory name",
                paths=[d],
            )
            continue
        if suite_id not in config.suites:
            out.add(
                "error",
                "NO_BASELINE_FOR_SUITE",
                "no approved baseline is configured for this candidate's suite",
                paths=[d],
            )
            continue
        by_suite.setdefault(suite_id, []).append((d, git_sha))

    identities = _load_identities(identities_file)
    for suite_id, sb in sorted(config.suites.items()):
        cands = by_suite.get(suite_id, [])
        if suite_id not in baselines:  # reported above
            suites.append(_suite(suite_id, sb, "error", cands[0][0] if cands else None))
            continue
        if len(cands) > 1:
            out.add(
                "error",
                "CANDIDATE_AMBIGUOUS",
                "this PR supplies more than one candidate for the suite",
                suite_id,
                [d for d, _ in cands],
            )
            suites.append(_suite(suite_id, sb, "error"))
            continue
        if not cands:
            if gated:
                out.add(
                    "error",
                    "CANDIDATE_REQUIRED",
                    "this PR changes evidence-required paths but supplies no candidate "
                    "evidence for this suite",
                    suite_id,
                    gated,
                )
                suites.append(_suite(suite_id, sb, "error"))
            else:
                suites.append(_suite(suite_id, sb, "not_required"))
            continue
        cand_dir, recorded = cands[0]
        try:
            for code, detail, paths in lineage.lineage_problems(
                candidate,
                evaluated=recorded,
                head_sha=head_sha,
                base_sha=base_sha,
                candidate_dir=cand_dir,
                allowed_dirs=candidate_dirs,
                evidence_required=config.gate.evidence_required_paths,
            ):
                out.add("error", code, detail, suite_id, paths)
        except lineage.GitError as exc:
            out.add("error", "GIT_ERROR", str(exc), suite_id)
        expected = None
        if identities is None:
            out.add(
                "error",
                "CONFIG_IDENTITY_UNAVAILABLE",
                "the candidate's version identities (computed by trusted code) are missing or "
                "malformed",
                suite_id,
            )
        elif sb.version_file in identities.errors or sb.version_file not in identities.identities:
            out.add(
                "error",
                "CONFIG_IDENTITY_UNAVAILABLE",
                "the trusted helper could not load the candidate's version file for this suite",
                suite_id,
                [sb.version_file],
            )
        else:
            expected = identities.identities[sb.version_file].get("config_sha256")
        if out.errors(suite_id) or expected is None:
            commit = recorded if lineage.COMMIT.fullmatch(recorded) else None
            suites.append(_suite(suite_id, sb, "error", cand_dir, commit))
            continue
        try:
            expectations = Expectations(
                baseline_tree_sha256=sb.baseline_tree_sha256,
                candidate_config_sha256=expected,
                candidate_git_sha=recorded,  # verified by the lineage rules above
            )
        except ValidationError:
            out.add(
                "error",
                "CONFIG_IDENTITY_UNAVAILABLE",
                "the candidate's version identity is not a SHA-256 digest",
                suite_id,
            )
            suites.append(_suite(suite_id, sb, "error", cand_dir, recorded))
            continue
        report = run_gate(
            baseline_dir=baselines[suite_id],
            candidate_dir=candidate / cand_dir,
            expectations=expectations,
            policy=Policy(judge_failures=sb.judge_failures),
        )
        reports[suite_id] = report
        suites.append(_suite(suite_id, sb, "evaluated", cand_dir, recorded, report))
    return finish()


def _suite(
    suite_id: str,
    sb: SuiteBaseline,
    state: Literal["not_required", "evaluated", "error"],
    cand: str | None = None,
    commit: str | None = None,
    report: GateReport | None = None,
) -> SuiteStatus:
    return SuiteStatus(
        suite_id=suite_id,
        state=state,
        version_file=sb.version_file,
        baseline_dir=sb.baseline_dir,
        candidate_dir=cand,
        evaluated_commit=commit,
        decision=report.decision if report else None,
        exit_code=report.exit_code if report else (3 if state == "error" else 0),
        report_file=f"gate-report-{suite_id}.json" if report else None,
    )


def _status(
    out: _Collector,
    config: GateConfig | None,
    base_sha: str,
    head_sha: str,
    candidate_dirs: list[str],
    suites: list[SuiteStatus],
) -> PrStatus:
    configured = config is not None and bool(config.suites)
    evaluated = [s for s in suites if s.state == "evaluated"]
    if any(r.level == "error" for r in out.reasons) or any(s.state == "error" for s in suites):
        state: State = "error"
        exit_code, result = 3, "ERROR"
        headline = "ERROR"
    elif evaluated:
        state = "evaluated"
        exit_code = max((s.exit_code for s in evaluated), key=_RANK.__getitem__)
        result = next(d.value for d, c in EXIT_CODES.items() if c == exit_code)
        headline = f"{result} (evaluated against the approved baseline)"
    elif configured:
        state, exit_code, result = "not_required", 0, "NOT_EVALUATED"
        headline = "NOT EVALUATED (no candidate evidence required by this PR)"
    else:
        state, exit_code, result = "inactive", 0, "NOT_EVALUATED"
        headline = "NOT EVALUATED (gate inactive: no approved baseline on the base commit)"
    return PrStatus(
        state=state,
        result=result,  # type: ignore[arg-type]
        headline=headline,
        exit_code=exit_code,
        base_sha=base_sha,
        head_sha=head_sha,
        baseline_configured=configured,
        candidate_supplied=bool(candidate_dirs),
        gate_evaluated=bool(evaluated),
        candidate_dirs=tuple(_safe(d) for d in candidate_dirs),
        reasons=tuple(out.reasons),
        suites=tuple(suites),
    )


def status_json(status: PrStatus) -> str:
    return json.dumps(status.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"


def summary_markdown(status: PrStatus, reports: dict[str, GateReport]) -> str:
    def yes(flag: bool) -> str:
        return "yes" if flag else "**no**"

    lines = [f"## Agent regression gate: {status.headline}", ""]
    lines += [f"**Result: {status.result.replace('_', ' ')}**", ""]
    if status.result == "PASS":
        lines += [
            "> **Evaluated PASS.** Candidate evidence was compared with the approved baseline "
            "and no blocking reason was found.",
            "",
        ]
    if not status.gate_evaluated:
        lines += [
            "> **Not a regression evaluation.** No candidate evidence was compared with an "
            "approved baseline in this run.",
            "",
        ]
        if status.exit_code == 0:
            lines += [
                "> This job succeeds, but its green check does **not** mean a regression "
                "evaluation took place.",
                "",
            ]
    lines += [
        "| Stage | Status |",
        "|---|---|",
        "| Workflow installed | yes |",
        f"| Approved baseline configured on base `{status.base_sha[:12]}` | "
        f"{yes(status.baseline_configured)} |",
        f"| Candidate evidence supplied by head `{status.head_sha[:12]}` | "
        f"{yes(status.candidate_supplied)} |",
        f"| Gate evaluated | {yes(status.gate_evaluated)} |",
        f"| Required check | {status.required_check} |",
        f"| Exit code | {status.exit_code} |",
        "",
    ]
    if status.suites:
        lines += ["| Suite | State | Candidate | Decision | Exit |", "|---|---|---|---|---|"]
        for s in status.suites:
            cand = f"`{s.candidate_dir.rsplit('/', 1)[1]}`" if s.candidate_dir else "-"
            decision = s.decision.value if s.decision else "-"
            lines.append(f"| `{s.suite_id}` | {s.state} | {cand} | {decision} | {s.exit_code} |")
        lines.append("")
    if status.reasons:
        lines.append("### Workflow findings")
        for r in status.reasons:
            where = f" (`{r.suite_id}`)" if r.suite_id else ""
            paths = ", ".join(f"`{p}`" for p in r.paths)
            more = (
                f" (+{r.paths_total - len(r.paths)} more)" if r.paths_total > len(r.paths) else ""
            )
            tail = f" Paths: {paths}{more}" if paths else ""
            lines.append(f"- **{r.level.upper()}** `{r.code}`{where}: {r.detail}.{tail}")
        lines.append("")
    for suite_id, report in sorted(reports.items()):
        lines.append(f"### Gate reasons for `{suite_id}`: {report.decision.value}")
        for r in report.reasons or ():
            where = " ".join(x for x in (r.side, r.case_id) if x)
            lines.append(
                f"- {r.effect} `{r.code}`" + (f" [{where}]" if where else "") + f": {r.detail}"
            )
        if not report.reasons:
            lines.append("- no reasons: every rule held")
        lines += ["", f"_{report.caveat}_", ""]
    lines += ["<details><summary>What this gate does not prove</summary>", ""]
    lines += [f"- {text}" for text in status.limitations]
    lines += ["", "</details>", ""]
    return "\n".join(lines)


def annotation(status: PrStatus) -> str:
    """One GitHub workflow command line. Fixed text and enum values only (no untrusted data)."""
    kind = "notice" if status.exit_code == 0 else "error"
    return f"::{kind} title=Agent regression gate::{status.headline} (exit {status.exit_code})"


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    out = out or sys.stdout
    parser = argparse.ArgumentParser(prog="python -m agenttrace.gate.pr")
    parser.add_argument("--trusted", type=Path, required=True, help="checkout of the PR base")
    parser.add_argument("--candidate", type=Path, required=True, help="checkout of the PR head")
    parser.add_argument("--base-sha", required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--config-identities", type=Path)
    parser.add_argument("--out-dir", type=Path, required=True)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 3
    if args.out_dir.exists() or args.out_dir.is_symlink():
        print("ERROR: --out-dir must not exist yet", file=sys.stderr)
        return 3
    try:
        status, reports = run_pr_gate(
            trusted=args.trusted,
            candidate=args.candidate,
            base_sha=args.base_sha,
            head_sha=args.head_sha,
            identities_file=args.config_identities,
        )
    except Exception as exc:  # a bug must fail closed, never pass
        collector = _Collector()
        collector.add("error", "INTERNAL_ERROR", f"unexpected {type(exc).__name__}")
        status, reports = _status(collector, None, args.base_sha, args.head_sha, [], []), {}
    try:
        args.out_dir.mkdir(parents=True)
        for suite_id, report in reports.items():
            _write(args.out_dir / f"gate-report-{suite_id}.json", to_json(report))
        _write(args.out_dir / "status.json", status_json(status))
        _write(args.out_dir / "summary.md", summary_markdown(status, reports))
    except OSError as exc:
        print(f"ERROR: outputs could not be written ({type(exc).__name__})", file=sys.stderr)
        return 3
    print(annotation(status), file=out)
    print(
        f"agent regression gate: {status.headline} | state {status.state} | exit "
        f"{status.exit_code}",
        file=out,
    )
    return status.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
