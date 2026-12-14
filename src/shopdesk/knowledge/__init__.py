"""The synthetic ShopDesk policy knowledge base.

Documents live in `policies/*.md` (TOML front matter + markdown). This module is the only place that
knows where they are. Chunking is generic and lives in `agenttrace.rag`. All content is fictional.

Refund rules in `refund-eligibility` and related documents must match `shopdesk.policy`; a test
checks the numbers and rule names against the oracle's constants.
"""

from pathlib import Path

from agenttrace.rag import Chunk, Document, build_chunks, parse_document

POLICIES_DIR = Path(__file__).resolve().parent / "policies"


def load_policy_documents(directory: Path = POLICIES_DIR) -> tuple[Document, ...]:
    """Read every `*.md` file, sorted by file name. A file name must equal its doc_id."""
    paths = sorted(directory.glob("*.md"))
    if not paths:
        raise FileNotFoundError(f"no policy documents found in {directory.name}")
    documents = []
    for path in paths:
        document = parse_document(path.read_text(encoding="utf-8"), source=path.name)
        if document.doc_id != path.stem:
            raise ValueError(f"{path.name}: doc_id '{document.doc_id}' must match the file name")
        documents.append(document)
    return tuple(documents)


def load_policy_chunks(directory: Path = POLICIES_DIR) -> tuple[Chunk, ...]:
    return build_chunks(load_policy_documents(directory))
