"""Load one saved run directory for the gate, read-only, through the existing validators.

Nothing here decides anything. It gathers what the policy needs:
- the run, fully validated by `persistence.read_run_directory` + `validate_run` (cross-file
  consistency, recomputed verdicts, `provider_run` only);
- a digest of the directory's exact bytes, so an approved baseline can be pinned;
- the judge instrument (judge settings from the manifest, judge template from the records);
- the ids that identify real provider exchanges and traces, to detect reused evidence;
- the cost evidence, combined exactly as the comparison engine combines it.

No network, no database connection, no API key. Files are opened for reading only.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, JsonValue

from agenttrace.persistence import ImportRejected, ValidatedRun, read_run_directory, validate_run
from agenttrace.runner.compare import CostEvidence, combine_costs

# The judge settings that define the measuring instrument (manifest `rag_plan`). The agent's own
# retrieval settings are not listed: they belong to the agent under test, not to the evaluator.
JUDGE_PLAN_KEYS = (
    "judging",
    "judge_model",
    "judge_effort",
    "judge_max_output_tokens",
    "judge_max_input_tokens",
    "judge_max_claims",
)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class FileDigest(_Frozen):
    path: str  # POSIX path relative to the run directory
    sha256: str


class JudgeTemplate(_Frozen):
    version: str
    sha256: str


class JudgeInstrument(_Frozen):
    settings: dict[str, JsonValue]  # the JUDGE_PLAN_KEYS present in the manifest's rag_plan
    templates: tuple[JudgeTemplate, ...]  # every template recorded in a judge result, sorted


@dataclass(frozen=True)
class Evidence:
    run_dir: Path
    tree_sha256: str
    files: tuple[FileDigest, ...]
    run: ValidatedRun
    cost: CostEvidence
    judge: JudgeInstrument | None  # None for a run without a RAG plan
    exchange_ids: frozenset[str]  # trace ids and provider response/request ids


def tree_digest(run_dir: Path) -> tuple[str, tuple[FileDigest, ...]]:
    """SHA-256 over every file's relative POSIX path and content hash, in sorted path order.

    Each line is `<path>\\0<sha256 of the bytes>\\n`. Any added, removed, renamed or changed file
    changes the digest. `gate digest <dir>` prints it, so a baseline can be pinned on approval.
    """
    run_dir = Path(run_dir)
    files = sorted(
        (p.relative_to(run_dir).as_posix(), p) for p in run_dir.rglob("*") if p.is_file()
    )
    entries = tuple(
        FileDigest(path=rel, sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for rel, p in files
    )
    tree = hashlib.sha256()
    for entry in entries:
        tree.update(f"{entry.path}\0{entry.sha256}\n".encode())
    return tree.hexdigest(), entries


def judge_instrument(run: ValidatedRun) -> JudgeInstrument | None:
    rag_plan = run.manifest.get("rag_plan")
    if not isinstance(rag_plan, dict):  # validate_run already rejects a malformed rag_plan
        return None
    pairs = {
        (t.groundedness.template_version, t.groundedness.template_sha256)
        for t in run.trials
        if t.groundedness is not None
    }
    return JudgeInstrument(
        settings={k: rag_plan[k] for k in JUDGE_PLAN_KEYS if k in rag_plan},
        templates=tuple(JudgeTemplate(version=v, sha256=s) for v, s in sorted(pairs)),
    )


def exchange_ids(run: ValidatedRun) -> frozenset[str]:
    """Ids that a genuinely separate run cannot share with another one."""
    ids: set[str] = set()
    for t in run.trials:
        for trace in (t.agent_trace, t.judge_trace):
            if trace is not None:
                ids.add(f"trace:{trace.trace_id}")
        for call in (*t.agent_calls, *t.judge_calls):
            if call.response_id:
                ids.add(f"response:{call.response_id}")
            if call.request_id:
                ids.add(f"request:{call.request_id}")
    return frozenset(ids)


def load_evidence(run_dir: Path) -> Evidence:
    """Digest, read and validate one run directory. Raises `ImportRejected` (fixed messages).

    The digest is taken before and after validation and must not change, so what was validated
    is exactly what the digest describes.
    """
    run_dir = Path(run_dir)
    try:
        tree, files = tree_digest(run_dir)
        run = validate_run(read_run_directory(run_dir))
        unchanged = tree_digest(run_dir)[0] == tree
    except OSError:
        raise ImportRejected("unreadable file in the run directory") from None
    if not unchanged:
        raise ImportRejected("the run directory changed while it was being read")
    embedding_upper = run.embedding_cost.upper_bound_usd if run.embedding_cost else None
    return Evidence(
        run_dir=run_dir,
        tree_sha256=tree,
        files=files,
        run=run,
        cost=combine_costs(run.cost, run.judge_cost, embedding_upper),
        judge=judge_instrument(run),
        exchange_ids=exchange_ids(run),
    )
