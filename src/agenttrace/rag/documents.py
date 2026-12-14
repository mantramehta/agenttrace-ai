"""Parse a document file: TOML front matter between `+++` lines, then a markdown body.

TOML (standard-library `tomllib`) matches how version files are read and needs no dependency.
"""

import tomllib

from pydantic import ValidationError

from agenttrace.rag.models import Document

_FENCE = "+++"


class DocumentError(ValueError):
    """The file is malformed. `source` (usually a file name) is in the message; content is not."""


def parse_document(raw: str, source: str) -> Document:
    text = raw.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    if lines[0].strip() != _FENCE:
        raise DocumentError(f"{source}: must start with a '+++' front matter line")
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == _FENCE)
    except StopIteration:
        raise DocumentError(f"{source}: front matter is not closed with '+++'") from None
    try:
        meta = tomllib.loads("\n".join(lines[1:end]))
    except tomllib.TOMLDecodeError as exc:
        raise DocumentError(f"{source}: front matter is not valid TOML ({exc})") from None
    try:
        return Document(**meta, body="\n".join(lines[end + 1 :]))
    except ValidationError as exc:
        # Field names only: error text could echo document content.
        fields = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]})
        raise DocumentError(f"{source}: invalid document, check fields {fields}") from None
    except TypeError:  # duplicate keyword, e.g. a `body` key in the front matter
        raise DocumentError(f"{source}: invalid front matter keys") from None
