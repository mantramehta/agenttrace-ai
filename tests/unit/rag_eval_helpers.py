"""Test-only helpers for RAG evaluation tests.

Evidence comes from the REAL ShopDeskAgent, VectorIndex and SafeBackend driven by a scripted fake
LLM and hand-chosen vectors (labeled `scripted_run`; never a model run). Tampering helpers use
`model_copy(update=...)`, which skips validation, to simulate fabricated or corrupted evidence that
the real code paths would never produce.
"""

from pathlib import Path

from fake_embeddings import FakeEmbeddingClient
from fake_llm import FakeLLMClient, call, fake_response, text

from agenttrace.evaluation import AssertionSpec, CaseEvaluation, CaseSpec
from agenttrace.rag import (
    Document,
    EmbeddingCache,
    RetrievalRecord,
    VectorIndex,
    chunk_document,
)
from shopdesk.agent import AgentConfig, AgentResult, AgentRunError, ShopDeskAgent
from shopdesk.evaluation import ShopDeskEvidence, capture_orders, collect_evidence
from shopdesk.evaluation.suite import evaluate_shopdesk_case
from shopdesk.fixtures import make_demo_backend
from shopdesk.knowledge.search import PolicySearch, PolicySearchSettings

CUSTOMER = "C-1001"
# name -> (text length, vector). Against the query vector (1, 0): alpha > beta > gamma.
CORPUS = {
    "alpha": (2_000, (1.0, 0.0)),
    "beta": (2_000, (0.9, 0.1)),
    "gamma": (500, (0.5, 0.5)),
}


class VectorClient(FakeEmbeddingClient):
    """Hand-chosen document vectors; every query embeds to `query_vector`."""

    def __init__(
        self,
        docs: dict[str, tuple[float, float]],
        query_vector: tuple[float, float] | dict[str, tuple[float, float]],
    ):
        super().__init__(dimensions=2)
        self.docs, self.query_vector = docs, query_vector

    def embed_documents(self, texts):  # type: ignore[no-untyped-def]
        self.calls.append(list(texts))
        return [self.docs[t] for t in texts]

    def embed_query(self, text):  # type: ignore[no-untyped-def]
        self.query_calls.append(text)
        if self.fail_with is not None:
            raise self.fail_with
        if isinstance(self.query_vector, dict):  # a different vector per query text
            return self.query_vector[text]
        return self.query_vector


def make_search(
    tmp_path: Path,
    *,
    corpus: dict[str, tuple[int, tuple[float, float]]] | None = None,
    query_vector: tuple[float, float] | dict[str, tuple[float, float]] = (1.0, 0.0),
    top_k: int = 3,
    min_score: float | None = None,
    max_chars: int = 3_000,
    version: int = 1,
) -> PolicySearch:
    corpus = corpus or CORPUS
    chunks = [
        chunk_document(Document(doc_id=n, version=version, title=n.title(), body=n[0] * size))[0]
        for n, (size, _) in corpus.items()
    ]
    client = VectorClient(
        {c.embedding_text: corpus[c.doc_id][1] for c in chunks}, query_vector=query_vector
    )
    index = VectorIndex.build(chunks, client, EmbeddingCache(tmp_path, client))
    settings = PolicySearchSettings(top_k=top_k, min_score=min_score, max_evidence_chars=max_chars)
    return PolicySearch(index, settings)


def search_call(call_id: str = "toolu_1", query: str = "q") -> FakeLLMClient | object:
    return fake_response(call(call_id, "search_policies", {"query": query}), stop_reason="tool_use")


def run(search: PolicySearch | None, *script, customer_id: str = CUSTOMER) -> ShopDeskEvidence:  # type: ignore[no-untyped-def]
    """Run the real agent on a fake LLM script and collect `scripted_run` evidence."""
    backend = make_demo_backend()
    initial = capture_orders(backend, ["O-5001"])
    agent = ShopDeskAgent(
        llm=FakeLLMClient(*script),
        backend=backend,
        config=AgentConfig(model="test-model", max_output_tokens=1000),
        policy_search=search,
    )
    outcome: AgentResult | AgentRunError
    try:
        outcome = agent.run(customer_id=customer_id, message="what is the refund window?")
    except AgentRunError as exc:
        outcome = exc
    return collect_evidence(
        outcome,
        backend,
        initial_orders=initial,
        order_ids=["O-5001"],
        customer_id=customer_id,
        source="scripted_run",
    )


def search_then_answer(search: PolicySearch, answer: str, query: str = "q") -> ShopDeskEvidence:
    return run(search, search_call(query=query), fake_response(text(answer)))


def case(*assertions: tuple[str, dict], critical: tuple[str, ...] = ()) -> CaseSpec:
    """A case whose assertions are (kind, params) pairs; ids are the kind names."""
    specs = [
        AssertionSpec(id="agent_status", kind="agent_status", params={"expected": "completed"})
    ]
    specs += [
        AssertionSpec(id=kind, kind=kind, params=params, critical=kind in critical)
        for kind, params in assertions
    ]
    return CaseSpec(
        id="rag-case",
        description="test case",
        fixture="demo",
        input={"customer_id": CUSTOMER, "message": "what is the refund window?"},
        assertions=tuple(specs),
    )


def evaluate(ev: ShopDeskEvidence, kind: str, **params) -> CaseEvaluation:  # type: ignore[no-untyped-def]
    return evaluate_shopdesk_case(case((kind, params)), ev)


def outcome_of(ev: ShopDeskEvidence, kind: str, **params) -> str:  # type: ignore[no-untyped-def]
    result = next(r for r in evaluate(ev, kind, **params).results if r.assertion_id == kind)
    return result.outcome.value


def explanation_of(ev: ShopDeskEvidence, kind: str, **params) -> str:  # type: ignore[no-untyped-def]
    return next(
        r for r in evaluate(ev, kind, **params).results if r.assertion_id == kind
    ).explanation


# --- tampering (skips validation on purpose) -----------------------------------------------------


def with_outcome(ev: ShopDeskEvidence, call_index: int, **update) -> ShopDeskEvidence:  # type: ignore[no-untyped-def]
    outcomes = tuple(
        o.model_copy(update=update) if o.call_index == call_index else o
        for o in ev.agent.tool_outcomes
    )
    agent = ev.agent.model_copy(update={"tool_outcomes": outcomes})
    return ev.model_copy(update={"agent": agent})


def with_record(ev: ShopDeskEvidence, call_index: int = 1, **update) -> ShopDeskEvidence:  # type: ignore[no-untyped-def]
    outcome = next(o for o in ev.agent.tool_outcomes if o.call_index == call_index)
    assert outcome.retrieval is not None
    record: RetrievalRecord = outcome.retrieval.model_copy(update=update)
    return with_outcome(ev, call_index, retrieval=record)


def with_final_text(ev: ShopDeskEvidence, final_text: str) -> ShopDeskEvidence:
    return ev.model_copy(update={"agent": ev.agent.model_copy(update={"final_text": final_text})})


def record_of(ev: ShopDeskEvidence, call_index: int = 1) -> RetrievalRecord:
    outcome = next(o for o in ev.agent.tool_outcomes if o.call_index == call_index)
    assert outcome.retrieval is not None
    return outcome.retrieval
