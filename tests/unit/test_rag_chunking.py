"""Generic document parsing and heading-based chunking (no ShopDesk content)."""

import pytest

from agenttrace.rag import (
    MAX_CHUNK_CHARS,
    ChunkingError,
    Document,
    DocumentError,
    build_chunks,
    chunk_document,
    corpus_sha256,
    parse_document,
)


def doc(body: str, *, doc_id: str = "doc-a", version: int = 1, title: str = "Doc A") -> Document:
    return Document(doc_id=doc_id, version=version, title=title, tags=("t",), body=body)


BODY = """Intro text.

## One

First body.

## Two

### Two A

Nested body.

## Three

Third body.
"""


# --- chunk boundaries ------------------------------------------------------------------------


def test_one_chunk_per_section_with_heading_paths() -> None:
    chunks = chunk_document(doc(BODY))
    assert [c.heading_path for c in chunks] == [
        (),
        ("One",),
        ("Two", "Two A"),  # "Two" has no text of its own, so it makes no chunk
        ("Three",),
    ]
    assert [c.text for c in chunks] == ["Intro text.", "First body.", "Nested body.", "Third body."]
    assert [c.section_index for c in chunks] == [0, 1, 2, 3]


def test_sibling_heading_pops_the_stack() -> None:
    body = "## A\n### A1\nx\n### A2\ny\n## B\nz\n"
    assert [c.heading_path for c in chunk_document(doc(body))] == [
        ("A", "A1"),
        ("A", "A2"),
        ("B",),
    ]


def test_text_between_a_parent_and_its_child_is_its_own_chunk() -> None:
    chunks = chunk_document(doc("## A\nparent text\n### A1\nchild text\n"))
    assert [(c.heading_path, c.text) for c in chunks] == [
        (("A",), "parent text"),
        (("A", "A1"), "child text"),
    ]


def test_headings_inside_code_fences_are_text() -> None:
    body = "## Real\nbefore\n```\n## not a heading\n```\nafter\n"
    chunks = chunk_document(doc(body))
    assert len(chunks) == 1
    assert "## not a heading" in chunks[0].text


def test_deeper_than_level_three_is_not_a_boundary() -> None:
    chunks = chunk_document(doc("## A\ntext\n#### small\nmore\n"))
    assert len(chunks) == 1
    assert "#### small" in chunks[0].text


def test_crlf_and_lf_give_identical_chunks() -> None:
    lf = chunk_document(doc(BODY))
    crlf = chunk_document(doc(BODY.replace("\n", "\r\n")))
    assert [c.content_sha256 for c in lf] == [c.content_sha256 for c in crlf]
    assert [c.text for c in lf] == [c.text for c in crlf]


# --- stable ids -------------------------------------------------------------------------------


def test_chunk_ids_are_doc_id_plus_heading_slug() -> None:
    ids = [c.chunk_id for c in chunk_document(doc(BODY))]
    assert ids == ["doc-a#intro", "doc-a#one", "doc-a#two-two-a", "doc-a#three"]


def test_repeated_heading_gets_a_numbered_id() -> None:
    ids = [c.chunk_id for c in chunk_document(doc("## Notes\na\n## Notes\nb\n## Notes\nc\n"))]
    assert ids == ["doc-a#notes", "doc-a#notes-2", "doc-a#notes-3"]


def test_symbol_only_heading_still_gets_an_id() -> None:
    assert chunk_document(doc("## ???\ntext\n"))[0].chunk_id == "doc-a#section"


def test_chunking_is_deterministic() -> None:
    assert chunk_document(doc(BODY)) == chunk_document(doc(BODY))


# --- document revisions ------------------------------------------------------------------------


def test_editing_one_section_changes_only_that_hash_and_keeps_ids() -> None:
    before = chunk_document(doc(BODY, version=1))
    after = chunk_document(doc(BODY.replace("First body.", "First body, revised."), version=2))
    assert [c.chunk_id for c in before] == [c.chunk_id for c in after]
    changed = [
        a.chunk_id
        for b, a in zip(before, after, strict=True)
        if b.content_sha256 != a.content_sha256
    ]
    assert changed == ["doc-a#one"]
    assert {c.doc_version for c in after} == {2}


def test_version_bump_alone_keeps_chunk_hashes_so_cached_embeddings_stay_valid() -> None:
    v1 = chunk_document(doc(BODY, version=1))
    v2 = chunk_document(doc(BODY, version=2))
    assert [c.content_sha256 for c in v1] == [c.content_sha256 for c in v2]


def test_version_bump_changes_the_corpus_fingerprint() -> None:
    """The fingerprint names the evidence version, even when no text changed."""
    v1 = chunk_document(doc(BODY, version=1))
    v2 = chunk_document(doc(BODY, version=2))
    assert corpus_sha256(v1) != corpus_sha256(v2)
    assert corpus_sha256(v2) == corpus_sha256(chunk_document(doc(BODY, version=2)))


def test_corpus_fingerprint_changes_when_a_chunk_is_added_or_removed() -> None:
    chunks = chunk_document(doc(BODY))
    assert corpus_sha256(chunks) != corpus_sha256(chunks[:-1])


def test_corpus_hash_changes_with_content_and_ignores_order() -> None:
    a, b = doc(BODY, doc_id="doc-a"), doc("## X\ny\n", doc_id="doc-b", title="B")
    assert corpus_sha256(build_chunks([a, b])) == corpus_sha256(build_chunks([b, a]))
    edited = doc("## X\ny!\n", doc_id="doc-b", title="B")
    assert corpus_sha256(build_chunks([a, b])) != corpus_sha256(build_chunks([a, edited]))


def test_title_change_changes_hash_because_it_is_embedded() -> None:
    assert (
        chunk_document(doc(BODY, title="Old"))[1].content_sha256
        != chunk_document(doc(BODY, title="New"))[1].content_sha256
    )


# --- provenance --------------------------------------------------------------------------------


def test_chunk_keeps_document_provenance() -> None:
    chunk = chunk_document(doc(BODY, version=3))[2]
    assert (chunk.doc_id, chunk.doc_version, chunk.doc_title, chunk.tags) == (
        "doc-a",
        3,
        "Doc A",
        ("t",),
    )
    assert chunk.embedding_text.startswith("Doc A > Two > Two A\n\nNested body.")


# --- malformed input -----------------------------------------------------------------------------


@pytest.mark.parametrize("body", ["", "   \n\n", "## Only a heading\n", "## A\n## B\n"])
def test_documents_with_no_text_are_rejected(body: str) -> None:
    with pytest.raises((ChunkingError, ValueError)):
        chunk_document(doc(body))


def test_oversized_section_is_rejected_not_split() -> None:
    with pytest.raises(ChunkingError, match="limit"):
        chunk_document(doc("## Big\n" + "x" * (MAX_CHUNK_CHARS + 1)))


def test_duplicate_document_ids_are_rejected() -> None:
    with pytest.raises(ChunkingError, match="duplicate document id"):
        build_chunks([doc(BODY), doc(BODY)])


def test_colliding_chunk_ids_are_rejected() -> None:
    with pytest.raises(ChunkingError, match="duplicate chunk ids"):
        build_chunks([doc("## A\nx\n## A\ny\n## A 2\nz\n")])  # "a", "a-2", "a-2"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"doc_id": "Bad Id"},
        {"doc_id": ""},
        {"version": 0},
        {"title": "  "},
        {"title": "two\nlines"},
        {"tags": ("a", "a")},
        {"tags": ("Not Slug",)},
        {"body": "has\x00nul"},
    ],
)
def test_invalid_metadata_is_rejected(kwargs: dict) -> None:
    base = {"doc_id": "d", "version": 1, "title": "T", "tags": (), "body": "text"}
    with pytest.raises(ValueError):
        Document(**{**base, **kwargs})


# --- parse_document ------------------------------------------------------------------------------

GOOD = '+++\ndoc_id = "d-1"\nversion = 2\ntitle = "Title"\ntags = ["x"]\n+++\n## H\nbody\n'


def test_parse_document_reads_front_matter_and_body() -> None:
    parsed = parse_document(GOOD, "d-1.md")
    assert (parsed.doc_id, parsed.version, parsed.title, parsed.tags) == ("d-1", 2, "Title", ("x",))
    assert chunk_document(parsed)[0].text == "body"


def test_parse_document_accepts_crlf_and_bom() -> None:
    parsed = parse_document("﻿" + GOOD.replace("\n", "\r\n"), "d-1.md")
    assert parsed.doc_id == "d-1"


@pytest.mark.parametrize(
    "raw",
    [
        "no front matter\n",
        "+++\ndoc_id = 'x'\n",  # never closed
        "+++\nnot toml ===\n+++\nbody\n",
        '+++\ndoc_id = "d"\nversion = 1\n+++\nbody\n',  # title missing
        '+++\ndoc_id = "d"\nversion = 1\ntitle = "T"\nextra = 1\n+++\nbody\n',  # unknown field
        '+++\ndoc_id = "d"\nversion = 1\ntitle = "T"\n+++\n\n',  # empty body
    ],
)
def test_parse_document_rejects_malformed_files(raw: str) -> None:
    with pytest.raises(DocumentError, match="bad.md"):
        parse_document(raw, "bad.md")


def test_parse_error_does_not_echo_document_content() -> None:
    raw = '+++\ndoc_id = "d"\nversion = 1\ntitle = "T"\n+++\nSECRET-BODY\x00\n'
    with pytest.raises(DocumentError) as info:
        parse_document(raw, "bad.md")
    assert "SECRET-BODY" not in str(info.value)


def test_corpus_fingerprint_includes_chunk_ids() -> None:
    """Same title, text and version under another doc_id is different evidence to cite."""
    a = chunk_document(doc(BODY, doc_id="doc-a"))
    b = chunk_document(doc(BODY, doc_id="doc-b"))
    assert [c.content_sha256 for c in a] == [c.content_sha256 for c in b]
    assert corpus_sha256(a) != corpus_sha256(b)
