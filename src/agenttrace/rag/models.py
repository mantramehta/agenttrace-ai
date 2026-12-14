"""Document and chunk models. Frozen, so a chunk can't change after its id and hash are known."""

import hashlib
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]


class Document(BaseModel):
    """One source document. `version` is bumped by the author whenever the content changes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    doc_id: Slug
    version: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=200)
    tags: tuple[Slug, ...] = ()
    body: str  # markdown; headings (# to ###) define the chunks

    @field_validator("title")
    @classmethod
    def _title_not_blank(cls, value: str) -> str:
        if not value.strip() or "\n" in value:
            raise ValueError("title must be a single non-blank line")
        return value.strip()

    @field_validator("tags")
    @classmethod
    def _tags_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("tags must be unique")
        return value

    @field_validator("body")
    @classmethod
    def _body_usable(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("body must not be empty")
        if "\x00" in value:
            raise ValueError("body must not contain NUL characters")
        return value


class Chunk(BaseModel):
    """One heading section of a document, with the provenance needed to cite it later.

    `chunk_id` is `<doc_id>#<heading-slug>`: it depends only on where the section sits, not on
    its text or the document version, so citations survive edits. `content_sha256` covers
    exactly what will be embedded (`embedding_text`) and ignores the document version, so a
    version bump that leaves a section unchanged keeps its hash and its cached embedding.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunk_id: str
    doc_id: Slug
    doc_version: int = Field(ge=1)
    doc_title: str
    heading_path: tuple[str, ...]  # () for text before the first heading
    section_index: int = Field(ge=0)  # position among the document's chunks
    text: str = Field(min_length=1)  # section body, without its heading line
    tags: tuple[Slug, ...] = ()

    @property
    def embedding_text(self) -> str:
        """Title and headings travel with the body so a short section still carries its context."""
        return "\n".join([" > ".join((self.doc_title, *self.heading_path)), "", self.text])

    @property
    def content_sha256(self) -> str:
        return hashlib.sha256(self.embedding_text.encode("utf-8")).hexdigest()
