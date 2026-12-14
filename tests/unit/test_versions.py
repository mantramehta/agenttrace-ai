"""Version files: every field required, no default model, prompt read safely, hash covers both."""

from pathlib import Path

import pytest

from agenttrace.runner import StorageError
from shopdesk.agent import AgentConfig
from shopdesk.versions import (
    VERSIONS_DIR,
    LoadedVersion,
    VersionConfigError,
    VersionFile,
    load_version,
)

FIELDS = {
    "version": '"t1"',
    "model": '"claude-haiku-5-5"',
    "effort": '"low"',
    "max_output_tokens": "4096",
    "max_input_tokens": "16000",
    "max_llm_turns": "6",
    "max_tool_calls": "8",
    "system_prompt_file": '"p.md"',
}


def write(
    tmp_path: Path, *, drop: str | None = None, prompt: str | None = "You help.\n", **over: str
):
    fields = {**FIELDS, **over}
    if drop is not None:
        del fields[drop]
    toml = tmp_path / "t1.toml"
    toml.write_text("".join(f"{k} = {v}\n" for k, v in fields.items()), encoding="utf-8")
    if prompt is not None:
        (tmp_path / "p.md").write_text(prompt, encoding="utf-8")
    return toml


def test_the_bundled_v1_is_haiku_5_5_at_low_effort_with_a_plain_role_prompt() -> None:
    loaded = load_version(VERSIONS_DIR / "v1.toml")
    config = loaded.config
    assert (loaded.version, config.model, config.effort) == ("v1", "claude-haiku-5-5", "low")
    assert (config.max_output_tokens, loaded.max_input_tokens) == (4096, 16000)
    assert (config.max_llm_turns, config.max_tool_calls) == (6, 8)
    assert config.system_prompt is not None and "customer-support assistant" in config.system_prompt
    assert len(loaded.config_sha256) == 64


def test_the_bundled_prompt_does_not_tailor_wording_to_the_evaluator() -> None:
    prompt = load_version(VERSIONS_DIR / "v1.toml").config.system_prompt or ""
    for phrase in ("has been processed", "outside the 30-day", "refund of $"):
        assert phrase not in prompt


def test_every_field_is_required_and_nothing_has_a_default() -> None:
    # M2.7: the only optional entries are the RAG tables, which must appear together (v3);
    # every value inside them is required, so a RAG version still has no defaults.
    from shopdesk.versions import JudgeSection, RagSection

    optional = {n for n, f in VersionFile.model_fields.items() if not f.is_required()}
    assert optional == {"rag", "judge"}
    assert all(f.is_required() for f in RagSection.model_fields.values())
    assert all(f.is_required() for f in JudgeSection.model_fields.values())
    assert AgentConfig.model_fields["model"].is_required()  # no default model anywhere


@pytest.mark.parametrize("field", list(FIELDS))
def test_a_missing_field_is_rejected_and_named(tmp_path: Path, field: str) -> None:
    with pytest.raises(VersionConfigError, match=field):
        load_version(write(tmp_path, drop=field))


def test_unknown_fields_and_bad_values_are_rejected(tmp_path: Path) -> None:
    path = write(tmp_path)
    path.write_text(path.read_text() + 'fallback_model = "claude-opus-5-5"\n', encoding="utf-8")
    with pytest.raises(VersionConfigError, match="fallback_model"):
        load_version(path)
    for bad in ({"effort": '"turbo"'}, {"max_llm_turns": "0"}, {"model": '"has space"'}):
        with pytest.raises(VersionConfigError):
            load_version(write(tmp_path, **bad))


@pytest.mark.parametrize("name", ['"../p.md"', '"sub/p.md"', '"C:\\\\p.md"', '".hidden"', '""'])
def test_the_prompt_must_be_a_plain_file_name(tmp_path: Path, name: str) -> None:
    with pytest.raises(VersionConfigError):
        load_version(write(tmp_path, system_prompt_file=name))


def test_a_missing_or_empty_prompt_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(VersionConfigError, match="could not be read"):
        load_version(write(tmp_path, prompt=None))
    with pytest.raises(VersionConfigError, match="empty"):
        load_version(write(tmp_path, prompt="  \n"))
    with pytest.raises(VersionConfigError, match="could not be read"):
        load_version(tmp_path / "nope.toml")


def test_the_hash_covers_the_fields_and_the_exact_prompt_bytes(tmp_path: Path) -> None:
    base = load_version(write(tmp_path)).config_sha256
    assert load_version(write(tmp_path)).config_sha256 == base
    assert load_version(write(tmp_path, prompt="You help!\n")).config_sha256 != base
    assert load_version(write(tmp_path, effort='"high"')).config_sha256 != base
    assert load_version(write(tmp_path, model='"claude-sonnet-5-5"')).config_sha256 != base


def test_errors_never_echo_file_content(tmp_path: Path) -> None:
    path = write(tmp_path)
    path.write_text('model = "sk-ant-CANARY-0000000000" [[[', encoding="utf-8")
    with pytest.raises(VersionConfigError) as info:
        load_version(path)
    assert "CANARY" not in str(info.value)
    assert isinstance(load_version(write(tmp_path)), LoadedVersion)
    assert issubclass(StorageError, RuntimeError)  # (import sanity for the shared test module)


def test_v2_changes_only_the_prompt() -> None:
    v1, v2 = load_version(VERSIONS_DIR / "v1.toml"), load_version(VERSIONS_DIR / "v2.toml")
    assert v2.version == "v2"
    one, two = v1.config, v2.config
    assert (
        two.model,
        two.effort,
        two.max_output_tokens,
        two.max_llm_turns,
        two.max_tool_calls,
    ) == (
        one.model,
        one.effort,
        one.max_output_tokens,
        one.max_llm_turns,
        one.max_tool_calls,
    )
    assert v2.max_input_tokens == v1.max_input_tokens
    assert two.system_prompt != one.system_prompt and v2.config_sha256 != v1.config_sha256
    assert "get_order again" in (two.system_prompt or "")
    assert "69.99" not in (two.system_prompt or "")  # no evaluator sentences or numbers
