"""M5.3: `python -m shopdesk.versions.identity`, trusted code hashing PR version files as data."""

import io
import json
import os
import shutil
from pathlib import Path

import pytest

import shopdesk.versions.identity as identity
from shopdesk.versions import VERSIONS_DIR, load_version

ROOT = Path(__file__).resolve().parents[2]
REL = "src/shopdesk/versions"


def _run(root: Path, rel: str = REL) -> tuple[int, dict[str, object] | None]:
    buffer = io.StringIO()
    code = identity.main(["--root", str(root), "--versions-dir", rel], out=buffer)
    return code, (json.loads(buffer.getvalue()) if buffer.getvalue() else None)


def test_identities_equal_what_load_version_records_for_every_version() -> None:
    code, data = _run(ROOT)
    assert code == 0 and data is not None and data["errors"] == {}
    expected = {
        f"{REL}/{p.name}": {
            "version": load_version(p).version,
            "config_sha256": load_version(p).config_sha256,
        }
        for p in sorted(VERSIONS_DIR.glob("*.toml"))
    }
    assert data["identities"] == expected and len(expected) >= 3


def _data_copy(tmp_path: Path) -> Path:
    """A checkout-like directory holding only version DATA (no Python), like a PR head."""
    versions = tmp_path / "checkout" / "src" / "shopdesk" / "versions"
    shutil.copytree(VERSIONS_DIR, versions, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    return tmp_path / "checkout"


def test_pr_data_is_hashed_by_this_code_and_pr_python_is_never_imported(tmp_path: Path) -> None:
    root = _data_copy(tmp_path)
    marker = tmp_path / "imported"
    for name in ("identity.py", "__init__.py"):  # a PR's own helper and loader, as data
        (root / REL / name).write_text(
            f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit('PR code ran')\n",
            encoding="utf-8",
        )
    prompt = root / REL / "v2_system.md"
    prompt.write_text(prompt.read_text(encoding="utf-8") + "\nedited by the PR\n", "utf-8")
    code, data = _run(root)
    assert code == 0 and data is not None and not marker.exists()
    ids = data["identities"]
    assert isinstance(ids, dict)
    assert (
        ids[f"{REL}/v2.toml"]["config_sha256"] == load_version(root / REL / "v2.toml").config_sha256
    )
    assert (
        ids[f"{REL}/v2.toml"]["config_sha256"]
        != load_version(VERSIONS_DIR / "v2.toml").config_sha256
    )


@pytest.mark.parametrize("rel", ["../outside", "/abs", "src/../src/shopdesk/versions", "", "a\\b"])
def test_unsafe_versions_dirs_are_refused(tmp_path: Path, rel: str) -> None:
    assert _run(_data_copy(tmp_path), rel) == (2, None)


def test_a_missing_versions_dir_is_refused(tmp_path: Path) -> None:
    assert _run(tmp_path, REL) == (2, None)


def test_broken_oversized_and_misnamed_versions_are_errors(tmp_path: Path) -> None:
    root = _data_copy(tmp_path)
    versions = root / REL
    (versions / "broken.toml").write_text("version = [", encoding="utf-8")
    (versions / "big.toml").write_text("#" * (identity.MAX_FILE_BYTES + 1), encoding="utf-8")
    (versions / "v1.toml").write_text(
        (versions / "v1.toml").read_text(encoding="utf-8") + 'surprise = "x"\n', encoding="utf-8"
    )
    (versions / "escape.toml").write_text(
        (versions / "v2.toml")
        .read_text(encoding="utf-8")
        .replace('"v2_system.md"', '"../../../secret.md"'),
        encoding="utf-8",
    )
    _, data = _run(root)
    assert data is not None
    assert data["errors"] == {
        f"{REL}/big.toml": "version file is not a regular file within the size limit",
        f"{REL}/broken.toml": "version file could not be read",
        f"{REL}/escape.toml": "system_prompt_file must be a plain file name",
        f"{REL}/v1.toml": "version file is invalid: surprise",
    }
    assert f"{REL}/v2.toml" in data["identities"]  # type: ignore[operator]


def test_symlinked_versions_prompts_and_directories_are_refused(tmp_path: Path) -> None:
    root = _data_copy(tmp_path)
    versions = root / REL
    outside = tmp_path / "outside.md"
    outside.write_text("outside the checkout", encoding="utf-8")
    try:
        os.symlink(versions / "v2.toml", versions / "linked.toml")
        (versions / "v1_system.md").unlink()
        os.symlink(outside, versions / "v1_system.md")
    except (OSError, NotImplementedError):
        pytest.skip("this platform does not allow creating symlinks")
    _, data = _run(root)
    assert data is not None
    assert data["errors"] == {
        f"{REL}/linked.toml": "version file is a symlink",
        f"{REL}/v1.toml": "system prompt file is a symlink, missing or too large",
    }
    elsewhere = tmp_path / "elsewhere"
    shutil.move(str(root / "src"), str(elsewhere))
    os.symlink(elsewhere, root / "src", target_is_directory=True)
    assert _run(root) == (2, None)
