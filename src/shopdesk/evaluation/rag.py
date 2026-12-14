"""RAG composition for versioned runs (M2.7): small, explicit steps, no framework.

    version [rag] + [judge]
      -> verify the corpus fingerprint            (local, no API call; mismatch refuses the run)
      -> check the embedding client's identity    (provider, model, dimensions == the version)
      -> build the VectorIndex once               (uncached chunks are embedded; cache isolated
                                                   by provider/model/dimensions and content hash)
      -> PolicySearch(index, trusted settings)    (shared by trials: immutable, holds no evidence)
      -> per trial: a fresh agent; afterwards an optional groundedness judge in its OWN trace

Nothing here calls a provider by itself: the caller passes the embedding client and the judge's
LLM client factory, so scripted tests inject fakes and only the live CLI constructs real ones.
The judge gets its own trace so the agent trace keeps exactly the M1 structure that the trace
checks expect (one AGENT root; LLM spans only under it).
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agenttrace.evaluation import CaseSpec
from agenttrace.evaluation.judge import GroundednessJudge, GroundednessResult, JudgeConfig
from agenttrace.llm import LLMClient
from agenttrace.rag import Chunk, EmbeddingCache, EmbeddingClient, VectorIndex, corpus_sha256
from agenttrace.tracing import Trace, Tracer
from shopdesk.evaluation.evidence import ShopDeskEvidence
from shopdesk.evaluation.groundedness import assess_groundedness
from shopdesk.knowledge import load_policy_chunks
from shopdesk.knowledge.search import PolicySearch
from shopdesk.versions import RagSection

Identity = tuple[str, str, int]  # (provider, model, dimensions)


class RagSetupError(ValueError):
    """The RAG dependencies cannot be built safely. Fixed text; nothing was embedded."""


def version_identity(rag: RagSection) -> Identity:
    return (rag.embedding_provider, rag.embedding_model, rag.embedding_dimensions)


def verified_chunks(rag: RagSection) -> tuple[Chunk, ...]:
    """The corpus on disk, only if it is exactly the corpus the version was built for."""
    chunks = load_policy_chunks()
    found = corpus_sha256(chunks)
    if found != rag.corpus_sha256:
        raise RagSetupError(
            f"the policy corpus does not match the version: expected corpus_sha256 "
            f"{rag.corpus_sha256[:12]}..., found {found[:12]}..."
        )
    return chunks


def build_versioned_search(
    rag: RagSection, client: EmbeddingClient, cache_dir: Path, *, expected: Identity
) -> PolicySearch:
    """Verify, then embed (or load from cache) the corpus and wrap it with the version's settings.

    `expected` is the identity the caller requires: the version's own for a real run; a scripted
    run passes its scripted client's identity explicitly (and is never labeled a provider run).
    """
    chunks = verified_chunks(rag)  # before any embedding call
    actual = (client.provider, client.model_id, client.dimensions)
    if actual != expected:
        raise RagSetupError("the embedding client does not have the required identity")
    index = VectorIndex.build(chunks, client, EmbeddingCache(cache_dir, client))
    if index.corpus_sha256 != rag.corpus_sha256:  # unreachable unless chunks changed mid-build
        raise RagSetupError("the index was built from a different corpus")
    return PolicySearch(index, rag.search_settings())


@dataclass(frozen=True)
class JudgeRun:
    """One trial's groundedness assessment and the separate trace it was recorded in."""

    result: GroundednessResult
    trace: Trace | None


Assessor = Callable[[ShopDeskEvidence, CaseSpec, int], JudgeRun]
# (judge tracer, trial key) -> the judge's LLM client (metered under that key in live runs)
JudgeClientFactory = Callable[[Tracer, str], LLMClient]


def judge_trial_key(case_id: str, trial_index: int) -> str:
    return f"{case_id}--t{trial_index}--judge"


def make_assessor(
    config: JudgeConfig, client_for: JudgeClientFactory, *, suite_id: str
) -> Assessor:
    """A per-trial judge: a fresh tracer, trace and client for every trial; no shared state."""

    def assess(evidence: ShopDeskEvidence, case: CaseSpec, trial_index: int) -> JudgeRun:
        tracer = Tracer()
        key = judge_trial_key(case.id, trial_index)
        with tracer.trace(
            f"{suite_id}/{case.id}/trial-{trial_index}/judge",
            attributes={"agenttrace.source": evidence.source, "agenttrace.case_id": case.id},
        ) as trace:
            judge = GroundednessJudge(client_for(tracer, key), config, tracer=tracer)
            result = assess_groundedness(evidence, judge)
        return JudgeRun(result=result, trace=trace)

    return assess
