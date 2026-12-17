"""Configuration identities of ShopDesk version files, for the PR regression gate (M5.3).

    uv run python -m shopdesk.versions.identity --root <checkout> \\
        --versions-dir src/shopdesk/versions

In the PR gate this module runs from the TRUSTED base checkout, and `--root` is the PR HEAD
checkout: the PR's version files and prompts are read as data and hashed by the base commit's
`load_version`. No PR code is imported or executed, so a PR that edits this helper, or the loader,
cannot change the expected identity the gate uses. The hash is exactly what the live CLI records as
`config_sha256` in a run's manifest.

Consequence (fail closed): a PR that changes how identities are computed (the loader, the version
schema, or the judge template that RAG identities include) cannot be gated by its own evidence,
because the trusted code computes a different identity or cannot load the file. Such a change must
land first, through review, and be followed by a newly approved baseline.

Output (JSON on stdout, keys relative to `--root`):

    {"identity_version": 1,
     "identities": {"src/shopdesk/versions/v1.toml":
                    {"version": "v1", "config_sha256": "<64 hex>"}},
     "errors": {"src/shopdesk/versions/broken.toml": "<fixed message>"}}

`--versions-dir` must be a plain relative path inside `--root` with no symlink on the way; version
and prompt files must be regular files (not symlinks) under 256 KiB. Anything else is an error entry
or, for the directory itself, exit 2. Messages are fixed text, never file content.

Exit codes: 0 the document was written (individual files may be in `errors`); 2 unusable arguments
or versions directory (nothing is written).
"""

import argparse
import json
import re
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from shopdesk.versions import VersionConfigError, load_version

IDENTITY_VERSION = 1
MAX_FILE_BYTES = 256 * 1024
_PART = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}"
_RELATIVE = re.compile(rf"^{_PART}(?:/{_PART})*$")
_PROMPT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")  # as load_version requires


class UnsafeVersionsDir(ValueError):
    """The versions directory is not a plain, symlink-free directory inside the root."""


def versions_directory(root: Path, relative: str) -> Path:
    if not _RELATIVE.fullmatch(relative):
        raise UnsafeVersionsDir("--versions-dir must be a plain relative path")
    current = Path(root)
    for part in relative.split("/"):
        current = current / part
        if current.is_symlink():
            raise UnsafeVersionsDir("--versions-dir contains a symlink")
    if not current.is_dir() or not current.resolve().is_relative_to(Path(root).resolve()):
        raise UnsafeVersionsDir("--versions-dir is not a directory inside --root")
    return current


def _regular(path: Path) -> bool:
    return not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_FILE_BYTES


def identities(root: Path, relative: str) -> dict[str, object]:
    """Identity of every `*.toml` in `root/relative`, computed by this (trusted) code."""
    directory = versions_directory(root, relative)
    found: dict[str, dict[str, str]] = {}
    errors: dict[str, str] = {}
    for path in sorted(directory.iterdir()):
        if path.suffix != ".toml":
            continue
        key = f"{relative}/{path.name}"
        if path.is_symlink():
            errors[key] = "version file is a symlink"
            continue
        if not _regular(path):
            errors[key] = "version file is not a regular file within the size limit"
            continue
        try:
            prompt = tomllib.loads(path.read_text(encoding="utf-8")).get("system_prompt_file")
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            errors[key] = "version file could not be read"
            continue
        if not isinstance(prompt, str) or not _PROMPT.fullmatch(prompt):
            errors[key] = "system_prompt_file must be a plain file name"
            continue
        if not _regular(directory / prompt):
            errors[key] = "system prompt file is a symlink, missing or too large"
            continue
        try:
            loaded = load_version(path)
        except VersionConfigError as exc:  # fixed messages, never file content
            errors[key] = str(exc)
            continue
        found[key] = {"version": loaded.version, "config_sha256": loaded.config_sha256}
    return {"identity_version": IDENTITY_VERSION, "identities": found, "errors": errors}


def main(argv: Sequence[str] | None = None, *, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    parser = argparse.ArgumentParser(prog="python -m shopdesk.versions.identity")
    parser.add_argument("--root", type=Path, required=True, help="the checkout holding the data")
    parser.add_argument("--versions-dir", required=True, help="relative path of the version files")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return 0 if exc.code == 0 else 2
    try:
        document = identities(args.root, args.versions_dir)
    except UnsafeVersionsDir as exc:
        print(str(exc), file=sys.stderr)
        return 2
    json.dump(document, stream, indent=2, sort_keys=True)
    stream.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
