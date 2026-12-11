"""Redacted, atomic JSON persistence for run results.

Order of operations (each step fails closed, nothing is written before redaction):
  policy check -> sanitize -> refuse structural truncation -> re-validate -> serialize
  -> temp file in the destination directory -> fsync -> os.replace.

Atomic publication: readers see either the previous file or the complete new one, never a
partial file (`os.replace` within one directory). Power-loss durability is NOT claimed: the file's
contents are fsynced, but making the rename itself durable needs a directory fsync, which is not
available on Windows.

Error messages are fixed text plus an exception *type name*; `str(exc)` is never used, because
OS and validation messages can echo paths or data.
"""

import json
import os
import tempfile
from contextlib import suppress
from pathlib import Path

from pydantic import JsonValue, SecretStr, ValidationError

from agenttrace.redaction import TRUNCATED_DEPTH, TRUNCATED_ITEMS, SanitizationError, sanitize
from agenttrace.runner.models import RunResult

PROVIDER_RUN = "provider_run"
RESERVED_DIR = "runs"  # reserved for real-model (provider_run) results


class StorageError(RuntimeError):
    """Persisting a result failed. The message never contains data or OS error text."""


class StoragePolicyError(StorageError):
    """The destination is not allowed for this result's source."""


def check_destination(source: str, directory: Path) -> None:
    """Non-provider results (e.g. scripted self-checks) may never be written under `runs/`."""
    if source == PROVIDER_RUN:
        return
    parts = Path(directory).resolve().parts
    if any(part.lower() == RESERVED_DIR for part in parts):
        raise StoragePolicyError(
            f"{source} results may not be written under a '{RESERVED_DIR}' directory"
        )


def _contains_truncation_marker(value: JsonValue) -> bool:
    if isinstance(value, str):
        return value in (TRUNCATED_DEPTH, TRUNCATED_ITEMS)
    if isinstance(value, list):
        return any(_contains_truncation_marker(v) for v in value)
    if isinstance(value, dict):
        return any(k == TRUNCATED_ITEMS or _contains_truncation_marker(v) for k, v in value.items())
    return False


def atomic_write_text(path: Path, text: str) -> None:
    """Write `text` to `path` atomically; on any failure the temp file is removed."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def result_filename(result: RunResult) -> str:
    # Every part is pattern-validated (source, slug, run id): no separators, no traversal.
    return f"{result.source}-{result.suite_id}-{result.run_id}.json"


def write_run_result(
    result: RunResult,
    directory: Path,
    *,
    known_secrets: tuple[str | SecretStr, ...] = (),
) -> Path:
    """Redact, validate and atomically publish `result` in `directory`. Returns the file path."""
    directory = Path(directory)
    check_destination(result.source, directory)
    if not directory.is_dir():
        raise StorageError("output directory does not exist")
    try:
        payload = sanitize(result, known_secrets=known_secrets)
    except SanitizationError:
        raise StorageError("redaction failed") from None
    if _contains_truncation_marker(payload):
        raise StorageError("result exceeds sanitizer limits")
    try:
        RunResult.model_validate(payload)
    except ValidationError:
        raise StorageError("sanitized result is not a valid run result") from None
    text = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    path = directory / result_filename(result)
    if path.exists():
        raise StorageError("refusing to overwrite an existing result file")
    try:
        atomic_write_text(path, text)
    except Exception as exc:  # reported (type name only) and nonzero exit; never "saved"
        raise StorageError(f"write failed: {type(exc).__name__}") from None
    return path


def write_sanitized_json(
    payload: object,
    path: Path,
    *,
    known_secrets: tuple[str | SecretStr, ...] = (),
    truncation_key: str | None = None,
) -> bool:
    """Redact `payload` and atomically publish it at `path` (never overwriting). Fails closed.

    For supporting evidence (trial records, cost summaries, manifests), not for the verdict-bearing
    `RunResult`. Over-limit data is truncated by the sanitizer; the return value says whether any
    truncation marker is present. With `truncation_key`, that flag is also written into the file
    itself (top-level key), so a reader of the file alone can tell. Errors carry no data.
    """
    path = Path(path)
    if not path.parent.is_dir():
        raise StorageError("output directory does not exist")
    try:
        sanitized = sanitize(payload, known_secrets=known_secrets)
    except SanitizationError:
        raise StorageError("redaction failed") from None
    truncated = _contains_truncation_marker(sanitized)
    if truncation_key is not None and isinstance(sanitized, dict):
        sanitized[truncation_key] = truncated
    try:
        text = json.dumps(sanitized, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    except (TypeError, ValueError):
        raise StorageError("redacted payload is not valid JSON") from None
    if path.exists():
        raise StorageError("refusing to overwrite an existing file")
    try:
        atomic_write_text(path, text)
    except Exception as exc:
        raise StorageError(f"write failed: {type(exc).__name__}") from None
    return truncated


def read_run_result(path: Path) -> RunResult:
    """Read and fully validate a stored result (schema version, identities, counts, verdict)."""
    return RunResult.model_validate_json(Path(path).read_text(encoding="utf-8"))
