"""Discovery and reading of one saved run directory. Read-only: files are opened for reading
only and never written, moved or touched.

Layout (written by the live run CLI and agenttrace.runner.storage):

  <run_dir>/
    manifest.json                          required  plan, identity, caps, git sha
    <source>-<suite>-<run_id>.json         required  the RunResult (verdict-bearing)
    cost.json                              required  agent LLM cost summary (CostSummary)
    judge_cost.json                        RAG runs  judge LLM cost summary (CostSummary)
    embedding_cost.json                    RAG runs  embedding spend (EmbeddingCostSummary)
    trials/<case>--t<i>.json               per trial that reached persistence (full record)
    trials/<case>--t<i>.fallback.json      persisting the full record failed  -> rejected
    trials/<case>--t<i>.interrupted.json   the run was interrupted           -> rejected

Any other JSON file is rejected rather than ignored, so no evidence is silently dropped.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agenttrace.persistence.errors import ImportRejected

MANIFEST = "manifest.json"
COST = "cost.json"
JUDGE_COST = "judge_cost.json"
EMBEDDING_COST = "embedding_cost.json"
TRIALS = "trials"
_TRIAL_FILE = re.compile(
    r"^(?P<case>[a-z0-9][a-z0-9_.-]{0,63})--t(?P<index>0|[1-9][0-9]{0,3})"
    r"(?P<partial>\.fallback|\.interrupted)?\.json$"
)


def trial_key(case_id: str, trial_index: int) -> str:
    """The key that names a trial in file names and cost records."""
    return f"{case_id}--t{trial_index}"


def judge_trial_key(case_id: str, trial_index: int) -> str:
    return f"{trial_key(case_id, trial_index)}--judge"


@dataclass(frozen=True)
class RunArtifacts:
    run_dir: Path
    manifest: dict[str, Any]
    result_name: str
    result_text: str  # validated by RunResult itself, from the exact file text
    cost: dict[str, Any]
    judge_cost: dict[str, Any] | None
    embedding_cost: dict[str, Any] | None
    records: dict[tuple[str, int], dict[str, Any]]  # full trial records
    partial_records: tuple[str, ...]  # names of fallback/interrupted files


def _reject_constant(name: str) -> Any:
    raise ValueError("non-finite number")


def _load(path: Path, label: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ImportRejected(f"missing required file: {label}") from None
    except (OSError, UnicodeDecodeError):
        raise ImportRejected(f"unreadable file: {label}") from None
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        raise ImportRejected(f"not valid JSON: {label}") from None


def _object(path: Path, label: str) -> dict[str, Any]:
    value = _load(path, label)
    if not isinstance(value, dict):
        raise ImportRejected(f"not a JSON object: {label}")
    return value


def read_run_directory(run_dir: Path) -> RunArtifacts:
    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise ImportRejected("run directory not found")
    manifest = _object(run_dir / MANIFEST, MANIFEST)
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str) or not re.fullmatch(r"run-\d{8}t\d{6}z-[0-9a-f]{8}", run_id):
        raise ImportRejected("manifest.json: missing or malformed run_id")

    known = {MANIFEST, COST, JUDGE_COST, EMBEDDING_COST}
    top = sorted(p.name for p in run_dir.iterdir() if p.is_file() and p.suffix == ".json")
    results = [n for n in top if n not in known and n.endswith(f"-{run_id}.json")]
    if not results:
        raise ImportRejected(
            "missing required file: the run result (a manifest without a result means the run "
            "was interrupted or crashed)"
        )
    unexpected = [n for n in top if n not in known and n not in results]
    if len(results) > 1 or unexpected:
        raise ImportRejected("unexpected JSON file(s) in the run directory")
    (result_name,) = results
    try:
        result_text = (run_dir / result_name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ImportRejected(f"unreadable file: {result_name}") from None

    def optional(name: str) -> dict[str, Any] | None:
        return _object(run_dir / name, name) if (run_dir / name).exists() else None

    records: dict[tuple[str, int], dict[str, Any]] = {}
    partial: list[str] = []
    trials_dir = run_dir / TRIALS
    if trials_dir.exists():
        if not trials_dir.is_dir():
            raise ImportRejected("trials is not a directory")
        for path in sorted(trials_dir.iterdir()):
            match = _TRIAL_FILE.fullmatch(path.name)
            if match is None or not path.is_file():
                raise ImportRejected("unexpected entry in trials/")
            if match["partial"]:
                partial.append(path.name)
                continue
            label = f"{TRIALS}/{path.name}"
            records[(match["case"], int(match["index"]))] = _object(path, label)

    return RunArtifacts(
        run_dir=run_dir,
        manifest=manifest,
        result_name=result_name,
        result_text=result_text,
        cost=_object(run_dir / COST, COST),
        judge_cost=optional(JUDGE_COST),
        embedding_cost=optional(EMBEDDING_COST),
        records=records,
        partial_records=tuple(partial),
    )
