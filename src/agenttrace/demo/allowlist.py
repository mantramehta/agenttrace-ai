"""The approved public-demo dataset: an explicit list of evidence DIRECTORIES with their exact
SHA-256 tree digests (the digest `python -m agenttrace.gate.cli digest <dir>` prints).

A run id alone approves nothing: the sanitized public copy of a run and its private original share
a run id but not a digest, and only the copy may ever be published. Each entry also pins the
suite and the verdict the run must have, so a swapped-in run with the same id is caught.

Paths must be plain relative paths under `evidence/` (never `runs/`, never absolute, no `..`, no
symlinks; checked again, against the real filesystem, by `check_tree` when seeding).
"""

import hashlib
import json
import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from agenttrace.gate.pr_config import RELATIVE_FILE

SCHEMA_VERSION = 1
EVIDENCE_ROOT = "evidence/"
# What a sanitized public copy writes in place of a provider thinking-block signature.
REDACTION_MARKER = "REDACTED-FOR-PUBLICATION: opaque provider thinking-block signature"

RunId = Annotated[str, StringConstraints(pattern=r"^run-[0-9]{8}t[0-9]{6}z-[0-9a-f]{8}$")]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")]


class AllowlistError(ValueError):
    """The allowlist is missing or malformed. Messages are fixed text."""


class AllowedRun(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: RunId
    path: str
    tree_sha256: Sha256
    suite_id: Slug
    verdict: Literal["PASS", "FAIL", "INCONCLUSIVE"]
    label: str = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _safe_path(self) -> Self:
        parts = self.path.split("/")
        if (
            not RELATIVE_FILE.fullmatch(self.path)
            or not self.path.startswith(EVIDENCE_ROOT)
            or "runs" in (p.lower() for p in parts)
            or parts[-1] != self.run_id
        ):
            raise ValueError("path must be evidence/.../<run id>, a plain relative path")
        return self


class Allowlist(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1]
    runs: tuple[AllowedRun, ...] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _unique(self) -> Self:
        for field in ("run_id", "path", "tree_sha256"):
            values = [getattr(r, field) for r in self.runs]
            if len(set(values)) != len(values):
                raise ValueError(f"duplicate {field}")
        return self

    @property
    def run_ids(self) -> frozenset[str]:
        return frozenset(r.run_id for r in self.runs)

    def manifest(self) -> dict[str, object]:
        """What is recorded in the database after seeding, and checked again at every start."""
        return {
            "agenttrace_demo_manifest": SCHEMA_VERSION,
            "allowlist_sha256": self.fingerprint(),
            "runs": {r.run_id: r.tree_sha256 for r in sorted(self.runs, key=lambda r: r.run_id)},
        }

    def fingerprint(self) -> str:
        canonical = json.dumps(
            [[r.run_id, r.path, r.tree_sha256, r.suite_id, r.verdict] for r in self.runs],
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_allowlist(path: Path) -> Allowlist:
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise AllowlistError("the demo allowlist is missing or not readable TOML") from None
    try:
        return Allowlist.model_validate(data)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"][:3]) for e in exc.errors()})
        raise AllowlistError(f"the demo allowlist is invalid ({', '.join(fields)})") from None
