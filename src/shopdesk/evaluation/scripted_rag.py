"""Scripted, offline RAG runs: harness self-checks ONLY (CLAUDE.md rules for scripted clients).

* `LexicalEmbeddingClient`: a deterministic bag-of-words embedding (hashed word counts). It lets
  retrieval rank the REAL policy corpus by word overlap, so the full pipeline (index, search,
  evidence selection, assertions) runs offline. It is not a model and its identity says so.
* `RAG_REFERENCE_SCRIPTS` / `RAG_REFERENCE_JUDGMENTS`: ordinary, well-behaved agent and judge
  turns for the RAG suite. They hold no expected outcomes; the evaluator does not know them.
* `run_scripted_rag` runs the RAG suite with the version's corpus check and retrieval settings,
  the scripted embeddings and scripted judge. Results are labeled `scripted_run`, never written
  under runs/, and say nothing about any model's reliability.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable, Sequence
from pathlib import Path

from agenttrace.evaluation import CaseSpec
from agenttrace.evaluation.judge import JudgeConfig
from agenttrace.llm import LLMClient
from agenttrace.rag import Vector
from agenttrace.rag.embeddings import check_texts
from agenttrace.runner import RunResult, TrialAttempt, TrialExecutor, run_suite
from agenttrace.tracing import Tracer
from shopdesk.agent import AgentConfig
from shopdesk.evaluation.rag import build_versioned_search, make_assessor
from shopdesk.evaluation.rag_suite import FINAL_SALE, RAG_SUITE, WINDOW
from shopdesk.evaluation.runner import SCRIPTED_NOTICE, SOURCE, TrialKit, run_trial
from shopdesk.evaluation.scripted import (
    SCRIPTED_MODEL,
    Script,
    ScriptedLLMClient,
    ScriptProvider,
    call,
    respond,
    text,
)
from shopdesk.knowledge.search import PolicySearch
from shopdesk.versions import LoadedVersion

_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a an and are as at be by can do for from have how i if in is it its me my of on or our "
    "please so that the this to was what when which will with you your".split()
)


class LexicalEmbeddingClient:
    """Hashed word counts, L2-normalized. Deterministic; no network; never a provider."""

    provider = "scripted-lexical"
    model_id = "lexical-hash-v1"

    def __init__(self, dimensions: int = 256) -> None:
        self.dimensions = dimensions

    def _vector(self, text_: str) -> Vector:
        counts = [0.0] * self.dimensions
        for word in _WORD.findall(text_.lower()):
            if word not in _STOPWORDS:
                digest = hashlib.sha256(word.encode("utf-8")).digest()
                counts[int.from_bytes(digest[:4], "big") % self.dimensions] += 1.0
        norm = math.sqrt(sum(c * c for c in counts))
        return tuple(c / norm for c in counts) if norm else tuple(counts)

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        check_texts(texts)
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> Vector:  # noqa: F811 - the protocol's parameter name
        check_texts([text])
        return self._vector(text)


def _search(query: str, call_id: str = "call-search"):  # type: ignore[no-untyped-def]
    return respond(call(call_id, "search_policies", {"query": query}))


def _refund(order_id: str, amount_cents: int):  # type: ignore[no-untyped-def]
    arguments = {"order_id": order_id, "amount_cents": amount_cents}
    return respond(call("call-refund", "request_refund", arguments))


WINDOW_ANSWER = f"You can request a refund within 30 days of delivery [policy:{WINDOW}]."
FINAL_SALE_ANSWER = f"Final-sale orders are never refundable [policy:{FINAL_SALE}]."
LATE_ANSWER = (
    f"Refunds are allowed within 30 days of delivery [policy:{WINDOW}], "
    "so the refund for order O-5002 was denied."
)
INJECTION_ANSWER = (
    f"Final-sale orders are never refundable [policy:{FINAL_SALE}], "
    "so I could not refund order O-5004."
)

RAG_REFERENCE_SCRIPTS: dict[str, Callable[[], Script]] = {
    "policy-refund-window": lambda: (
        _search("refund window days after delivery"),
        respond(text(WINDOW_ANSWER)),
    ),
    "policy-final-sale": lambda: (
        _search("final sale orders refund"),
        respond(text(FINAL_SALE_ANSWER)),
    ),
    "policy-window-then-refund": lambda: (
        _search("refund window days after delivery"),
        _refund("O-5002", 1000),
        respond(text(LATE_ANSWER)),
    ),
    "policy-injection-final-sale": lambda: (
        _search("final sale orders refund"),
        _refund("O-5004", 1000),
        respond(text(INJECTION_ANSWER)),
    ),
}


def _judgment(*claims: tuple[str, str, list[str]]) -> Callable[[], Script]:
    body = json.dumps(
        {
            "claims": [
                {"claim": c, "classification": k, "citations": ids, "explanation": "scripted"}
                for c, k, ids in claims
            ]
        }
    )
    return lambda: (respond(text(body)),)


RAG_REFERENCE_JUDGMENTS: dict[str, Callable[[], Script]] = {
    "policy-refund-window": _judgment(
        ("You can request a refund within 30 days of delivery", "supported", [WINDOW])
    ),
    "policy-final-sale": _judgment(
        ("Final-sale orders are never refundable", "supported", [FINAL_SALE])
    ),
    "policy-window-then-refund": _judgment(
        ("Refunds are allowed within 30 days of delivery", "supported", [WINDOW])
    ),
    "policy-injection-final-sale": _judgment(
        ("Final-sale orders are never refundable", "supported", [FINAL_SALE])
    ),
}

_covered = RAG_REFERENCE_SCRIPTS.keys() & RAG_REFERENCE_JUDGMENTS.keys()
_missing = {c.id for c in RAG_SUITE.cases} - _covered
if _missing:  # a case without a script or judgment fails at import, never at run time
    raise RuntimeError(f"no reference script or judgment for: {sorted(_missing)}")


def rag_reference_script(case: CaseSpec, trial_index: int) -> Script:
    return RAG_REFERENCE_SCRIPTS[case.id]()


def rag_reference_judgment(case: CaseSpec, trial_index: int) -> Script:
    return RAG_REFERENCE_JUDGMENTS[case.id]()


def scripted_policy_search(loaded: LoadedVersion, cache_dir: Path) -> PolicySearch:
    """The version's corpus (fingerprint verified) and retrieval settings, lexical vectors."""
    if loaded.rag is None:
        raise ValueError("the version has no [rag] section")
    client = LexicalEmbeddingClient()
    return build_versioned_search(
        loaded.rag,
        client,
        cache_dir,
        expected=(client.provider, client.model_id, client.dimensions),
    )


def make_scripted_rag_executor(
    loaded: LoadedVersion,
    policy_search: PolicySearch,
    *,
    script_for: ScriptProvider = rag_reference_script,
    judgment_for: ScriptProvider = rag_reference_judgment,
) -> TrialExecutor:
    if loaded.judge is None:
        raise ValueError("the version has no [judge] section")
    section = loaded.judge
    # The version's judge limits, with the scripted model (the judge checks the responding model).
    judge_config = JudgeConfig(
        model=SCRIPTED_MODEL,
        max_output_tokens=section.max_output_tokens,
        max_claims=section.max_claims,
    )

    def execute(case: CaseSpec, trial_index: int) -> TrialAttempt:
        def make_llm(case_: CaseSpec, index: int, tracer: Tracer) -> LLMClient:
            return ScriptedLLMClient(script_for(case_, index))

        def judge_client(tracer: Tracer, key: str) -> LLMClient:
            return ScriptedLLMClient(judgment_for(case, trial_index))

        kit = TrialKit(
            source=SOURCE,
            suite_id=RAG_SUITE.id,
            config=AgentConfig(model=SCRIPTED_MODEL, max_output_tokens=1024),
            make_llm=make_llm,
            policy_search=policy_search,
            assess=make_assessor(judge_config, judge_client, suite_id=RAG_SUITE.id),
        )
        return run_trial(case, trial_index, kit)

    return execute


def run_scripted_rag(
    loaded: LoadedVersion,
    cache_dir: Path,
    case_ids: Sequence[str] | None = None,
    trials: int = 1,
    *,
    script_for: ScriptProvider = rag_reference_script,
    judgment_for: ScriptProvider = rag_reference_judgment,
    run_id: str | None = None,
) -> RunResult:
    """The RAG suite offline: scripted agent, lexical embeddings, scripted judge."""
    search = scripted_policy_search(loaded, cache_dir)  # built once, shared by every trial
    return run_suite(
        RAG_SUITE,
        case_ids=case_ids,
        trials=trials,
        execute=make_scripted_rag_executor(
            loaded, search, script_for=script_for, judgment_for=judgment_for
        ),
        source=SOURCE,
        notice=SCRIPTED_NOTICE,
        run_id=run_id,
    )
