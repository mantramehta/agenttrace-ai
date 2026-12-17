"""The baseline pointer `.agenttrace/baselines.toml` and safe path handling for the PR gate (M5.3).

The pointer is read ONLY from the PR's base commit (a separate checkout), never from the PR head,
so a PR cannot choose its own baseline. Format (stdlib `tomllib`, unknown keys are errors):

    schema_version = 1

    [gate]
    # A PR changing any of these paths must supply candidate evidence once a suite is configured.
    # An entry ending in "/" is a directory prefix; otherwise it names one file.
    evidence_required_paths = ["src/shopdesk/", "uv.lock"]

    [suites.shopdesk-refunds]                  # none until a baseline is approved (bootstrap)
    version_file = "src/shopdesk/versions/v2.toml"   # the version the gate requires evidence for
    baseline_dir = "evidence/baselines/shopdesk-refunds/run-20261211t045524z-34fb9224"
    baseline_tree_sha256 = "<64 hex, from `python -m agenttrace.gate.cli digest`>"
    judge_failures = "review"                  # optional: "review" (default) or "block"

Every path is a relative POSIX path made of plain components (no "..", no leading "/" or ".",
no backslash); baseline and candidate directories must sit at their fixed locations and end in a
run id. `check_tree` refuses symlinks on the way to a path and anywhere inside it, and anything that
would resolve outside its checkout. Messages are fixed text.
"""

import os
import re
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

POINTER = ".agenttrace/baselines.toml"
CANDIDATES_DIR = "evidence/candidates"
BASELINES_DIR = "evidence/baselines"

_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
_RUN_ID = r"run-\d{8}t\d{6}z-[0-9a-f]{8}"
_SLUG = r"[a-z0-9][a-z0-9_.-]{0,63}"
RELATIVE_FILE = re.compile(rf"^(?:{_PART}/)*{_PART}$")
RELATIVE_PREFIX = re.compile(rf"^(?:{_PART}/)*{_PART}/?$")
BASELINE_DIR = re.compile(rf"^{BASELINES_DIR}/{_SLUG}/{_RUN_ID}$")
CANDIDATE_FILE = re.compile(rf"^{CANDIDATES_DIR}/(?P<run>{_RUN_ID})/.+$")
SUITE_ID = re.compile(rf"^{_SLUG}$")


class PrConfigError(ValueError):
    """The baseline pointer is missing required data or is malformed. Fixed messages only."""


class UnsafePath(ValueError):
    """A path escapes its checkout, contains a symlink, or is not where it must be."""


class _Strict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class GateSection(_Strict):
    evidence_required_paths: tuple[
        Annotated[str, StringConstraints(pattern=RELATIVE_PREFIX.pattern)], ...
    ] = Field(min_length=1)


class SuiteBaseline(_Strict):
    version_file: Annotated[
        str, StringConstraints(pattern=r"^(?:" + _PART + r"/)*" + _PART + r"\.toml$")
    ]
    baseline_dir: Annotated[str, StringConstraints(pattern=BASELINE_DIR.pattern)]
    baseline_tree_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    judge_failures: Literal["review", "block"] = "review"


class GateConfig(_Strict):
    schema_version: Literal[1]
    gate: GateSection
    suites: dict[Annotated[str, StringConstraints(pattern=SUITE_ID.pattern)], SuiteBaseline] = {}


def matches_any(path: str, entries: Sequence[str]) -> bool:
    """An entry ending in "/" matches every path below it; any other entry matches itself."""
    return any(path == e or (e.endswith("/") and path.startswith(e)) for e in entries)


def check_tree(root: Path, relative: str, *, directory: bool) -> Path:
    """`root/relative`, after checking that no component on the way is a symlink, that nothing
    inside it (for a directory) is a symlink, and that it resolves inside `root`."""
    if not RELATIVE_FILE.fullmatch(relative):
        raise UnsafePath("path is not a plain relative path")
    root = Path(root)
    current = root
    for part in relative.split("/"):
        current = current / part
        if current.is_symlink():
            raise UnsafePath("path contains a symlink")
    if not current.resolve().is_relative_to(root.resolve()):
        raise UnsafePath("path resolves outside its checkout")
    if directory:
        if not current.is_dir():
            raise UnsafePath("directory not found")
        for dirpath, dirnames, filenames in os.walk(current, followlinks=False):
            for name in (*dirnames, *filenames):
                if Path(dirpath, name).is_symlink():
                    raise UnsafePath("directory contains a symlink")
    elif not current.is_file():
        raise UnsafePath("file not found")
    return current


def load_config(trusted_root: Path) -> GateConfig | None:
    """The pointer from the trusted (base) checkout; None when the file does not exist."""
    path = Path(trusted_root) / POINTER
    if not path.exists() and not path.is_symlink():
        return None
    for part in (Path(trusted_root) / ".agenttrace", path):
        if part.is_symlink():
            raise PrConfigError(f"{POINTER}: symlinks are not allowed")
    if not path.is_file():
        raise PrConfigError(f"{POINTER}: not a regular file")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise PrConfigError(f"{POINTER}: not readable TOML") from None
    try:
        return GateConfig.model_validate(data)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"][:2]) for e in exc.errors()})
        raise PrConfigError(f"{POINTER}: invalid ({', '.join(fields) or 'schema'})") from None
