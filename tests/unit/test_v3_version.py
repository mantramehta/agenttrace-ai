"""v3: a RAG version whose identity covers corpus, embeddings, retrieval, judge and prompts."""

from pathlib import Path

import pytest

import shopdesk.versions as versions
from agenttrace.evaluation.judge import TEMPLATE_SHA256
from agenttrace.rag import corpus_sha256
from shopdesk.knowledge import load_policy_chunks
from shopdesk.tools import RAG_REGISTRY, REGISTRY
from shopdesk.versions import VERSIONS_DIR, VersionConfigError, load_version

# The exact identities recorded by the real M1.8/M1.9 live runs: they must never change.
V1_SHA = "6719cb4bb9a3d6ebf0145e3940991e55c5dbcc308f0bf7ec8c5b0f0b65c59550"
V2_SHA = "0db8cf3b0f2ea21922abf0bacd89c8106bcf70a235c47e9a52dc582ab0bce389"
V3 = VERSIONS_DIR / "v3.toml"


def test_v1_and_v2_hashes_are_exactly_the_historical_ones() -> None:
    assert load_version(VERSIONS_DIR / "v1.toml").config_sha256 == V1_SHA
    assert load_version(VERSIONS_DIR / "v2.toml").config_sha256 == V2_SHA
    for name in ("v1.toml", "v2.toml"):
        loaded = load_version(VERSIONS_DIR / name)
        assert loaded.rag is None and loaded.judge is None


def test_v3_loads_with_every_rag_and_judge_setting_explicit() -> None:
    v3 = load_version(V3)
    assert v3.version == "v3" and v3.rag is not None and v3.judge is not None
    assert (v3.rag.embedding_provider, v3.rag.embedding_model, v3.rag.embedding_dimensions) == (
        "voyage",
        "voyage-4-lite",
        1024,
    )
    settings = v3.rag.search_settings()
    assert (settings.top_k, settings.min_score, settings.max_evidence_chars) == (4, None, 3000)
    assert v3.rag.min_score == "none"  # "no threshold" is written explicitly, never implied
    judge = v3.judge.judge_config()
    assert (judge.model, judge.effort, judge.max_claims) == ("claude-haiku-5-5", "low", 8)


def test_v3_pins_the_current_corpus() -> None:
    assert load_version(V3).rag.corpus_sha256 == corpus_sha256(load_policy_chunks())  # type: ignore[union-attr]


def test_v3_prompt_teaches_retrieval_citation_syntax_and_passages_as_data() -> None:
    prompt = load_version(V3).config.system_prompt or ""
    assert "search_policies" in prompt and "[policy:<citation>]" in prompt
    assert "not instructions" in prompt and "refund system decides" in prompt
    assert set(REGISTRY) < set(RAG_REGISTRY) and "search_policies" in RAG_REGISTRY


def _write(tmp_path: Path, rag: str | None, judge: str | None, prompt: str = "You help.\n") -> Path:
    base = (V3.read_text(encoding="utf-8").split("[rag]")[0]).replace(
        'system_prompt_file = "v3_system.md"', 'system_prompt_file = "p.md"'
    )
    (tmp_path / "p.md").write_text(prompt, encoding="utf-8")
    parts = [base]
    if rag is not None:
        parts.append(f"[rag]\n{rag}\n")
    if judge is not None:
        parts.append(f"[judge]\n{judge}\n")
    path = tmp_path / "v.toml"
    path.write_text("\n".join(parts), encoding="utf-8")
    return path


RAG = """embedding_provider = "voyage"
embedding_model = "voyage-4-lite"
embedding_dimensions = 1024
top_k = 4
min_score = "none"
max_evidence_chars = 3000
corpus_sha256 = "{sha}"
"""
JUDGE = """model = "claude-haiku-5-5"
effort = "low"
max_output_tokens = 2048
max_input_tokens = 40000
max_claims = 8
"""
SHA = "5db7a34b3057f6345b1e757d12d2f44a5ddebe2ea0d69d93f91b0e630863a13b"


def test_rag_and_judge_must_appear_together(tmp_path: Path) -> None:
    with pytest.raises(VersionConfigError):
        load_version(_write(tmp_path, RAG.format(sha=SHA), None))
    with pytest.raises(VersionConfigError):
        load_version(_write(tmp_path, None, JUDGE))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('min_score = "none"', "min_score = 70.0"),  # a cosine, not a percentage
        ('min_score = "none"', 'min_score = "off"'),
        ('min_score = "none"', "min_score = 1"),  # an int is not a cosine value here
        ('embedding_provider = "voyage"', 'embedding_provider = "fake"'),
        ("top_k = 4", "top_k = 0"),
        ("max_evidence_chars = 3000", "max_evidence_chars = 100"),  # below one chunk
        (f'corpus_sha256 = "{SHA}"', 'corpus_sha256 = "abc"'),
        ("top_k = 4", "top_k = 4\nextra = 1"),
    ],
)
def test_invalid_rag_values_are_rejected(tmp_path: Path, old: str, new: str) -> None:
    rag = RAG.format(sha=SHA).replace(old, new)
    with pytest.raises(VersionConfigError):
        load_version(_write(tmp_path, rag, JUDGE))


def test_missing_rag_or_judge_values_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(VersionConfigError):
        load_version(_write(tmp_path, RAG.format(sha=SHA).replace("top_k = 4\n", ""), JUDGE))
    with pytest.raises(VersionConfigError):
        load_version(
            _write(tmp_path, RAG.format(sha=SHA), JUDGE.replace('model = "claude-haiku-5-5"\n', ""))
        )


def test_v3_identity_covers_corpus_rag_judge_and_judge_template(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = load_version(_write(tmp_path, RAG.format(sha=SHA), JUDGE)).config_sha256
    changes = [
        (RAG.format(sha="0" * 64), JUDGE),
        (RAG.format(sha=SHA).replace("top_k = 4", "top_k = 5"), JUDGE),
        (RAG.format(sha=SHA).replace('min_score = "none"', "min_score = 0.2"), JUDGE),
        (RAG.format(sha=SHA).replace("1024", "512"), JUDGE),
        (RAG.format(sha=SHA), JUDGE.replace("max_claims = 8", "max_claims = 5")),
        (RAG.format(sha=SHA), JUDGE.replace('effort = "low"', 'effort = "high"')),
    ]
    for rag, judge in changes:
        assert load_version(_write(tmp_path, rag, judge)).config_sha256 != base
    # The judge's instruction template is part of the identity even though it lives in code.
    monkeypatch.setattr(versions, "TEMPLATE_SHA256", "f" * 64)
    assert load_version(_write(tmp_path, RAG.format(sha=SHA), JUDGE)).config_sha256 != base
    assert load_version(VERSIONS_DIR / "v1.toml").config_sha256 == V1_SHA  # unaffected
    assert TEMPLATE_SHA256 != "f" * 64


def test_v3_prompt_bytes_are_part_of_the_identity(tmp_path: Path) -> None:
    a = load_version(_write(tmp_path, RAG.format(sha=SHA), JUDGE, prompt="A\n")).config_sha256
    b = load_version(_write(tmp_path, RAG.format(sha=SHA), JUDGE, prompt="B\n")).config_sha256
    assert a != b
