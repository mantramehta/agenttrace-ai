"""The live CLI with a RAG version, entirely offline.

Agent AND judge use the real AnthropicClient over MockTransport (hand-written responses); the
embedding client is injected (lexical vectors under the configured identity). Every injected
client makes the run `scripted_run`; nothing here is a provider run or a model result.
"""

import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from live_helpers import CANARY_KEY, MockProvider, body, usage

from agenttrace.runner import read_run_result
from agenttrace.runner.compare import compare_runs, format_comparison, load_run
from shopdesk.evaluation.live_cli import authorization_code, main, prepare
from shopdesk.evaluation.rag_suite import WINDOW
from shopdesk.evaluation.scripted_rag import LexicalEmbeddingClient
from shopdesk.versions import VERSIONS_DIR

CLOCK = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)  # both price tables are fresh on this date
V2, V3 = VERSIONS_DIR / "v2.toml", VERSIONS_DIR / "v3.toml"
VOYAGE_CANARY = "pa-voyage-canary-key-000000000000"
ANSWER = f"You can request a refund within 30 days of delivery [policy:{WINDOW}]."
CLAIM = "You can request a refund within 30 days of delivery"
ARGV = [
    "--version", str(V3), "--suite", "shopdesk-rag", "--case", "policy-refund-window",
    "--trials", "1", "--max-cost-usd", "0.50",
]  # fmt: skip


class VoyageShapedLexical(LexicalEmbeddingClient):
    """Test-only: lexical vectors under the configured identity (the CLI requires it)."""

    provider = "voyage"
    model_id = "voyage-4-lite"

    def __init__(self) -> None:
        super().__init__(dimensions=1024)
        self.documents = 0
        self.queries = 0

    def embed_documents(self, texts):  # type: ignore[no-untyped-def]
        self.documents += 1
        return super().embed_documents(texts)

    def embed_query(self, text):  # type: ignore[no-untyped-def]
        self.queries += 1
        return super().embed_query(text)


def judge_body(claim: str = CLAIM, classification: str = "supported", n: int = 3) -> dict:
    claims = [{"claim": claim, "classification": classification, "citations": [WINDOW],
               "explanation": "the passage states it"}]  # fmt: skip
    return body([{"type": "text", "text": json.dumps({"claims": claims})}], "end_turn", n,
                usage_=usage(900, 60))  # fmt: skip


def rag_flow(judge: Any = None) -> list[Any]:
    search = [{"type": "tool_use", "id": "toolu_s1", "name": "search_policies",
               "input": {"query": "refund window days after delivery"}}]  # fmt: skip
    return [
        body(search, "tool_use", 1, usage_=usage(1500, 40)),
        body([{"type": "text", "text": ANSWER}], "end_turn", 2, usage_=usage(2600, 30)),
        judge if judge is not None else judge_body(),
    ]


def env(**extra: str) -> dict[str, str]:
    return {"ANTHROPIC_API_KEY": CANARY_KEY, "VOYAGE_API_KEY": VOYAGE_CANARY, **extra}


def call_main(tmp_path: Path, argv: list[str], **kwargs: Any) -> int:
    kwargs.setdefault("git", lambda: ("a" * 40, False))
    kwargs.setdefault("clock", lambda: CLOCK)
    kwargs.setdefault("runs_root", tmp_path / "out")
    kwargs.setdefault("environ", env())
    return main(argv, **kwargs)


def plan_code(capsys: pytest.CaptureFixture[str], tmp_path: Path, argv: list[str] = ARGV) -> str:
    assert call_main(tmp_path, argv) == 2
    match = re.search(r"--authorize ([0-9a-f]{12})", capsys.readouterr().out)
    assert match
    return match.group(1)


def authorized_run(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    provider: MockProvider,
    embeddings: VoyageShapedLexical | None = None,
    argv: list[str] = ARGV,
) -> tuple[int, str]:
    code = plan_code(capsys, tmp_path, argv)
    embeddings = embeddings or VoyageShapedLexical()
    exit_code = call_main(
        tmp_path,
        [*argv, "--authorize", code],
        client_factory=provider.factory(),
        embedding_factory=lambda rag, environ: embeddings,
        embedding_cache=tmp_path / "cache",
    )
    return exit_code, capsys.readouterr().out


def run_dir(tmp_path: Path) -> Path:
    (directory,) = sorted((tmp_path / "out").iterdir())
    return directory


# --- the plan ------------------------------------------------------------------------------------


def test_the_rag_plan_splits_the_budget_and_calls_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    embeddings = VoyageShapedLexical()
    code = call_main(tmp_path, ARGV, embedding_factory=lambda rag, environ: embeddings)
    out = capsys.readouterr().out
    assert code == 2 and "NOT AUTHORIZED" in out
    assert "corpus 5db7a34b3057f634 (38 chunks)" in out
    assert "voyage/voyage-4-lite (1024 dims, $0.02/MTok, verified 2026-12-13)" in out
    assert "top_k 4 | min_score none | evidence budget 3000 chars" in out
    assert re.search(r"budget split +agent \$[0-9.]+ \| judge \$[0-9.]+ \| embeddings \$", out)
    assert embeddings.documents == embeddings.queries == 0  # nothing embedded at plan time
    assert not (tmp_path / "out").exists()


def test_the_three_budgets_add_up_to_the_cap() -> None:
    prepared = prepare(
        version_path=V3,
        case_ids=["policy-refund-window", "policy-final-sale"],
        trials=2,
        cap=Decimal("0.50"),
        environ={},
        git=lambda: ("a" * 40, False),
        now=CLOCK,
        price_path=None,
        suite_id="shopdesk-rag",
    )
    rag = prepared.rag
    assert rag is not None and rag.judging
    total = Decimal(rag.agent_cap_usd) + Decimal(rag.judge_cap_usd) + Decimal(rag.embedding_cap_usd)
    assert total == Decimal("0.50") and prepared.cap == Decimal(rag.agent_cap_usd)
    assert Decimal(rag.judge_cap_usd) == Decimal(rag.judge_reservation_usd) * 4  # one per trial


def _prepared(cap: str = "0.50"):  # type: ignore[no-untyped-def]
    return prepare(
        version_path=V3,
        case_ids=["policy-refund-window"],
        trials=1,
        cap=Decimal(cap),
        environ={},
        git=lambda: ("a" * 40, False),
        now=CLOCK,
        price_path=None,
        suite_id="shopdesk-rag",
    )


def test_the_authorization_code_covers_the_rag_plan() -> None:
    p = _prepared()
    assert p.rag is not None
    base = authorization_code(p.plan, p.rag)
    assert authorization_code(p.plan) != base  # the RAG part is inside the code
    changed = p.rag.model_copy(update={"judge_cap_usd": "0.000001"})
    assert authorization_code(p.plan, changed) != base


@pytest.mark.parametrize(
    ("argv_change", "message"),
    [
        ({"--version": str(V2)}, "the RAG suite needs a version with [rag] and [judge]"),
        ({"--max-cost-usd": "0.02"}, "cannot cover the judge and embedding budgets"),
    ],
)
def test_rag_plans_are_refused_before_any_key_or_call(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, argv_change: dict, message: str
) -> None:
    argv = list(ARGV)
    for flag, value in argv_change.items():
        argv[argv.index(flag) + 1] = value
    assert call_main(tmp_path, argv) == 2
    assert message in capsys.readouterr().err


def test_a_corpus_that_does_not_match_the_version_is_refused_at_plan_time(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    text_ = V3.read_text(encoding="utf-8").replace(
        "5db7a34b3057f6345b1e757d12d2f44a5ddebe2ea0d69d93f91b0e630863a13b", "0" * 64
    )
    (tmp_path / "v3.toml").write_text(text_, encoding="utf-8")
    (tmp_path / "v3_system.md").write_text("You help.\n", encoding="utf-8")
    argv = list(ARGV)
    argv[1] = str(tmp_path / "v3.toml")
    assert call_main(tmp_path, argv) == 2
    assert "does not match the version" in capsys.readouterr().err


def test_injected_embeddings_need_their_own_cache(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Run from a scratch directory: even if the guard ever broke, the relative default cache
    # (.cache/embeddings) could not receive fake vectors in the real repository.
    monkeypatch.chdir(tmp_path)
    code = plan_code(capsys, tmp_path)
    exit_code = call_main(
        tmp_path,
        [*ARGV, "--authorize", code],
        client_factory=MockProvider([]).factory(),
        embedding_factory=lambda rag, environ: VoyageShapedLexical(),
    )
    assert exit_code == 2 and "own cache directory" in capsys.readouterr().err
    assert not (tmp_path / ".cache").exists()  # nothing was written to the default cache


# --- an authorized RAG run -----------------------------------------------------------------------


def test_an_authorized_rag_run_records_everything_separately(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    provider = MockProvider(rag_flow())
    embeddings = VoyageShapedLexical()
    exit_code, out = authorized_run(capsys, tmp_path, provider, embeddings)
    assert exit_code == 0, out
    assert "TEST RUN with an injected client" in out
    assert len(provider.sent) == 3  # two agent turns, one judge request
    assert provider.sent[2]["system"].startswith("You are a strict groundedness judge")
    assert embeddings.documents >= 1 and embeddings.queries == 1

    directory = run_dir(tmp_path)
    names = {p.name for p in directory.iterdir()}
    assert {"manifest.json", "cost.json", "judge_cost.json", "embedding_cost.json"} <= names
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["rag_plan"]["corpus_sha256"].startswith("5db7a34b")
    (trial_file,) = (directory / "trials").iterdir()
    trial = json.loads(trial_file.read_text(encoding="utf-8"))
    assert trial["config_sha256"] == manifest["plan"]["config_sha256"]
    assert trial["rag"]["embedding_model"] == "voyage-4-lite"
    assert trial["rag"]["settings"] == {"top_k": 4, "min_score": None, "max_evidence_chars": 3000}
    assert trial["groundedness"]["status"] == "assessed"
    assert trial["groundedness"]["verdict"] == "supported"
    assert "completeness of claim selection is not verified" in trial["groundedness_coverage"]
    assert [s["kind"] for s in trial["judge_trace"]["spans"]] == ["judge", "llm"]
    assert [c["trial_key"] for c in trial["judge_calls"]] == ["policy-refund-window--t0--judge"]
    assert [c["kind"] for c in trial["embedding_calls"]] == ["query"]
    agent_kinds = [s["kind"] for s in trial["trace"]["spans"]]
    assert (
        agent_kinds.count("llm") == 2 and "retrieval" in agent_kinds and "judge" not in agent_kinds
    )
    retrieval = trial["evidence"]["agent"]["tool_outcomes"][0]["retrieval"]
    assert retrieval["candidates"] and retrieval["supplied"]

    judge_cost = json.loads((directory / "judge_cost.json").read_text(encoding="utf-8"))
    agent_cost = json.loads((directory / "cost.json").read_text(encoding="utf-8"))
    assert len(judge_cost["calls"]) == 1 and len(agent_cost["calls"]) == 2  # never mixed
    embedding_cost = json.loads((directory / "embedding_cost.json").read_text(encoding="utf-8"))
    assert (
        embedding_cost["requests_refused"] == 0 and Decimal(embedding_cost["upper_bound_usd"]) > 0
    )

    result = read_run_result(next(directory.glob("scripted_run-*.json")))
    assert result.source == "scripted_run" and result.suite_id == "shopdesk-rag"
    for path in directory.rglob("*.json"):
        content = path.read_text(encoding="utf-8")
        assert CANARY_KEY not in content and VOYAGE_CANARY not in content, path.name


def test_a_judge_failure_is_visible_and_never_a_pass_or_agent_failure(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    provider = MockProvider([*rag_flow()[:2], 400])  # the judge request is rejected
    exit_code, out = authorized_run(capsys, tmp_path, provider)
    assert exit_code == 2 and "evaluator_error: groundedness" in out
    (trial_file,) = (run_dir(tmp_path) / "trials").iterdir()
    trial = json.loads(trial_file.read_text(encoding="utf-8"))
    assert trial["groundedness"]["status"] == "judge_error"
    assert trial["groundedness"]["reason"] == "the judge request failed: LLMRequestRejected"
    assert CANARY_KEY not in trial_file.read_text(encoding="utf-8")


def test_an_exhausted_embedding_budget_stops_paid_work_and_is_not_a_pass(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Enough embedding budget for the index build, not for one more worst-case query: the trial
    is refused before the agent is called, recorded as errored, and the run is not a pass."""
    import shopdesk.evaluation.live_cli as cli
    from agenttrace.rag.budget import EmbeddingMeter, load_embedding_price_table
    from shopdesk.evaluation.live import MAX_QUERY_BYTES
    from shopdesk.knowledge import load_policy_chunks

    probe = EmbeddingMeter(
        provider="voyage",
        model="voyage-4-lite",
        price=load_embedding_price_table().price_for("voyage-4-lite"),
        cap_usd=Decimal(1),
    )
    index_cost = probe.cost_of([c.embedding_text for c in load_policy_chunks()])
    cap = index_cost + probe.cost_of(["x" * MAX_QUERY_BYTES]) / 2
    real = cli._rag_plan

    def tiny_embedding_budget(*args: Any, **kwargs: Any):  # type: ignore[no-untyped-def]
        plan, judge_price, embedding_price = real(*args, **kwargs)
        return plan.model_copy(update={"embedding_cap_usd": str(cap)}), judge_price, embedding_price

    monkeypatch.setattr(cli, "_rag_plan", tiny_embedding_budget)
    provider = MockProvider(rag_flow())
    exit_code, out = authorized_run(capsys, tmp_path, provider)
    assert exit_code == 2 and "setup: embedding_budget_exhausted" in out
    assert provider.sent == []  # no agent or judge request was made
    assert "verdict INCONCLUSIVE" in out
    cost = json.loads((run_dir(tmp_path) / "embedding_cost.json").read_text(encoding="utf-8"))
    assert Decimal(cost["upper_bound_usd"]) == index_cost <= Decimal(cost["cap_usd"])


def test_a_rag_version_on_the_refund_suite_runs_without_the_judge(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    argv = ["--version", str(V3), "--case", "refund-approved", "--trials", "1",
            "--max-cost-usd", "0.50"]  # fmt: skip
    from live_helpers import refund_flow

    provider = MockProvider(refund_flow())
    exit_code, out = authorized_run(capsys, tmp_path, provider, argv=argv)
    assert "judge            not run" in out
    assert len(provider.sent) == 2  # the agent only: no judge request
    tools = [t["name"] for t in provider.sent[0]["tools"]]
    assert tools == ["get_order", "request_refund", "search_policies"]  # v3 agent
    (trial_file,) = (run_dir(tmp_path) / "trials").iterdir()
    assert json.loads(trial_file.read_text(encoding="utf-8"))["groundedness"] is None
    assert exit_code in (0, 2)


# --- comparison ----------------------------------------------------------------------------------


def test_comparing_two_rag_runs_adds_all_costs_and_prints_the_coverage_note(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    paths = []
    for name in ("a", "b"):
        root = tmp_path / name
        assert authorized_run(capsys, root, MockProvider(rag_flow()))[0] == 0
        paths.append(next(run_dir(root).glob("scripted_run-*.json")))
    (a, cost_a), (b, cost_b) = load_run(paths[0]), load_run(paths[1])
    assert cost_a is not None and cost_a.parts == ("agent", "judge", "embeddings")
    assert cost_a.complete is False  # embedding spend is only an upper bound
    text_ = format_comparison(compare_runs(a, b, cost_a=cost_a, cost_b=cost_b))
    assert "[agent + judge + embeddings]" in text_
    assert "groundedness judge: covers only the claims the judge selected" in text_
    assert "not proof of an improvement or a regression" in text_


# --- executor guards -----------------------------------------------------------------------------


def _live_pieces(tmp_path: Path, judge_model: str = "claude-haiku-5-5"):  # type: ignore[no-untyped-def]
    from agenttrace.config import AnthropicSettings
    from agenttrace.llm.metering import CostMeter
    from agenttrace.llm.pricing import load_price_table
    from agenttrace.rag.budget import EmbeddingMeter, load_embedding_price_table
    from shopdesk.evaluation.live import LiveRag, LiveSettings
    from shopdesk.evaluation.scripted_rag import scripted_policy_search
    from shopdesk.versions import load_version

    v3 = load_version(V3)
    price = load_price_table().price_for("claude-haiku-5-5")

    def meter(model: str) -> CostMeter:
        return CostMeter(
            model=model,
            price=price,
            cap_usd=Decimal("1"),
            input_ceiling_tokens=40_000,
            max_output_tokens=4096,
            max_attempts=3,
        )

    rag = LiveRag(
        policy_search=scripted_policy_search(v3, tmp_path / "cache"),
        embedding_meter=EmbeddingMeter(
            provider="voyage",
            model="voyage-4-lite",
            price=load_embedding_price_table().price_for("voyage-4-lite"),
            cap_usd=Decimal("1"),
        ),
        judge_meter=meter(judge_model),
    )
    settings = AnthropicSettings(api_key=CANARY_KEY)  # type: ignore[arg-type]
    live = LiveSettings(run_id="run-20261214t120000z-00000000", run_dir=tmp_path / "out",
                        known_secrets=(CANARY_KEY,))  # fmt: skip
    (tmp_path / "out" / "trials").mkdir(parents=True)
    return v3, rag, meter("claude-haiku-5-5"), settings, live


def test_the_live_executor_refuses_inconsistent_rag_wiring(tmp_path: Path) -> None:
    from shopdesk.evaluation.live import make_live_executor
    from shopdesk.evaluation.rag_suite import RAG_SUITE
    from shopdesk.versions import load_version

    v3, rag, meter, settings, live = _live_pieces(tmp_path)
    factory = MockProvider([]).factory()
    common = {"settings": settings, "meter": meter, "live": live, "client_factory": factory}
    with pytest.raises(ValueError, match="RAG version needs RAG dependencies"):
        make_live_executor(loaded=v3, **common)  # v3 without its index
    v2 = load_version(V2)
    with pytest.raises(ValueError):
        make_live_executor(loaded=v2, rag=rag, **common)  # RAG dependencies for v2
    with pytest.raises(ValueError, match="RAG suite needs a RAG version"):
        make_live_executor(loaded=v2, suite=RAG_SUITE, **common)
    _, other_rag, _, _, _ = _live_pieces(tmp_path / "x", judge_model="another-model")
    with pytest.raises(ValueError, match="judge meter"):
        make_live_executor(loaded=v3, rag=other_rag, suite=RAG_SUITE, **common)


def test_a_halted_judge_meter_stops_the_next_trial_before_any_request(tmp_path: Path) -> None:
    from shopdesk.evaluation.live import make_live_executor
    from shopdesk.evaluation.rag_suite import RAG_SUITE

    v3, rag, meter, settings, live = _live_pieces(tmp_path)
    provider = MockProvider([])
    execute = make_live_executor(
        loaded=v3, settings=settings, meter=meter, live=live, client_factory=provider.factory(),
        suite=RAG_SUITE, rag=rag,
    )  # fmt: skip
    rag.judge_meter.halt("evidence_persist_failed")
    attempt = execute(RAG_SUITE.cases[0], 0)
    assert [(e.stage, e.code) for e in attempt.errors] == [("setup", "judge_budget_exhausted")]
    assert attempt.evaluation is None and provider.sent == []


def test_m1_authorization_codes_are_computed_exactly_as_before() -> None:
    import hashlib

    from shopdesk.evaluation.live_cli import CODE_LENGTH

    p = prepare(version_path=V2, case_ids=["refund-approved"], trials=1, cap=Decimal("0.25"),
                environ={}, git=lambda: ("a" * 40, False), now=CLOCK, price_path=None)  # fmt: skip
    assert p.rag is None and p.suite.id == "shopdesk-refunds"
    canonical = json.dumps(p.plan.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:CODE_LENGTH]
    assert authorization_code(p.plan) == expected


def test_injected_embeddings_never_produce_a_provider_run(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real Anthropic client (its factory name patched to a mock: still no network) with
    injected embeddings: fake vectors may never be labeled as provider evidence."""
    import shopdesk.evaluation.live as live_module

    provider = MockProvider(rag_flow())
    monkeypatch.setattr(live_module, "anthropic_client_factory", provider.factory())
    code = plan_code(capsys, tmp_path)
    exit_code = call_main(
        tmp_path,
        [*ARGV, "--authorize", code],
        embedding_factory=lambda rag, environ: VoyageShapedLexical(),
        embedding_cache=tmp_path / "cache",
    )
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert "TEST RUN with an injected client (not a provider run)" in out
    directory = run_dir(tmp_path)
    assert not list(directory.glob("provider_run-*.json"))
    assert read_run_result(next(directory.glob("scripted_run-*.json"))).source == "scripted_run"


# --- the real (non-injected) embedding path, offline ---------------------------------------------


def voyage_over_offline_transport(calls: list[dict]):  # type: ignore[no-untyped-def]
    """A real VoyageEmbeddingClient whose HTTP transport is a local function (no network)."""
    from pydantic import SecretStr

    from agenttrace.rag import VoyageEmbeddingClient

    lexical = LexicalEmbeddingClient(dimensions=1024)

    def send(url, headers, request_body, timeout):  # type: ignore[no-untyped-def]
        payload = json.loads(request_body)
        calls.append({"url": url, "n": len(payload["input"]), "type": payload["input_type"]})
        data = [
            {"index": i, "embedding": list(lexical.embed_documents([t])[0])}
            for i, t in enumerate(payload["input"])
        ]
        return 200, json.dumps({"data": data, "model": payload["model"]}).encode()

    return VoyageEmbeddingClient(
        api_key=SecretStr(VOYAGE_CANARY), model_id="voyage-4-lite", dimensions=1024, send=send
    )


def test_the_real_path_uses_the_voyage_adapter_and_writes_only_provider_entries(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenttrace.rag import VoyageEmbeddingClient

    calls: list[dict] = []
    built: list[str] = []
    real_client = voyage_over_offline_transport(calls)

    def from_env(**kwargs: Any) -> Any:
        built.append(kwargs["model_id"])
        return real_client

    monkeypatch.setattr(VoyageEmbeddingClient, "from_env", staticmethod(from_env))
    code = plan_code(capsys, tmp_path)
    assert built == [] and calls == []  # the plan step never constructs or calls the client
    exit_code = call_main(
        tmp_path,
        [*ARGV, "--authorize", code],
        client_factory=MockProvider(rag_flow()).factory(),
        embedding_cache=tmp_path / "cache",
    )
    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert built == ["voyage-4-lite"]  # created once, only after authorization
    assert [c["type"] for c in calls] == ["document", "query"]  # index build, then one search
    assert all(c["url"] == "https://api.voyageai.com/v1/embeddings" for c in calls)
    files = list((tmp_path / "cache").rglob("*.json"))
    assert len(files) == 38
    assert all(p.relative_to(tmp_path / "cache").parts[:3] == ("voyage", "voyage-4-lite", "d1024")
               for p in files)  # fmt: skip
    assert all(json.loads(p.read_text(encoding="utf-8"))["origin"] == "provider" for p in files)
    assert not (tmp_path / "cache" / "unverified").exists()
    embedding_cost = json.loads((run_dir(tmp_path) / "embedding_cost.json").read_text("utf-8"))
    assert [c["kind"] for c in embedding_cost["calls"]] == ["documents", "query"]  # all metered


def test_a_real_run_refuses_a_client_that_is_not_a_provider_client(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenttrace.rag import VoyageEmbeddingClient

    fake = (
        VoyageShapedLexical()
    )  # claims provider/model "voyage"/"voyage-4-lite", declares no origin
    monkeypatch.setattr(VoyageEmbeddingClient, "from_env", staticmethod(lambda **kw: fake))
    code = plan_code(capsys, tmp_path)
    provider = MockProvider([])
    exit_code = call_main(
        tmp_path,
        [*ARGV, "--authorize", code],
        client_factory=provider.factory(),
        embedding_cache=tmp_path / "cache",
    )
    assert exit_code == 2 and "RAG setup failed (RagSetupError)" in capsys.readouterr().err
    assert fake.documents == 0 and provider.sent == []  # nothing embedded, nothing sent
    assert not list((tmp_path / "cache").rglob("*.json")) if (tmp_path / "cache").exists() else True


def test_an_injected_run_leaves_the_real_provider_area_empty(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    exit_code, _ = authorized_run(capsys, tmp_path, MockProvider(rag_flow()))
    assert exit_code == 0
    cache = tmp_path / "cache"
    assert {p.relative_to(cache).parts[0] for p in cache.rglob("*.json")} == {"unverified"}
    assert not (cache / "voyage").exists()


def test_the_default_cache_directory_holds_no_fake_vectors() -> None:
    """The repository's own real cache location: empty, or only real-provider entries."""
    root = Path(__file__).resolve().parents[2] / ".cache" / "embeddings"
    for path in root.rglob("*.json") if root.exists() else []:
        entry = json.loads(path.read_text(encoding="utf-8"))
        assert entry.get("origin") == "provider" and entry["provider"] == "voyage", path
        assert "unverified" not in path.parts, path


# --- spending safety and per-trial integrity -----------------------------------------------------


def two_trial_argv() -> list[str]:
    argv = list(ARGV)
    argv[argv.index("--trials") + 1] = "2"
    return argv


def test_each_trials_judge_result_and_costs_belong_to_that_trial(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    import hashlib

    flow = [*rag_flow(), *rag_flow()]
    for n, step in enumerate(flow):  # distinct response ids, as a real provider would send
        step["id"] = f"msg_mock_{n}"
    provider = MockProvider(flow)
    exit_code, out = authorized_run(capsys, tmp_path, provider, argv=two_trial_argv())
    assert exit_code == 0, out
    trials = sorted((run_dir(tmp_path) / "trials").iterdir())
    assert [t.name for t in trials] == [
        "policy-refund-window--t0.json",
        "policy-refund-window--t1.json",
    ]
    for index, path in enumerate(trials):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["trial_index"] == index
        final = data["evidence"]["agent"]["final_text"]
        assert data["groundedness"]["answer_sha256"] == hashlib.sha256(final.encode()).hexdigest()
        assert {c["trial_key"] for c in data["judge_calls"]} == {
            f"policy-refund-window--t{index}--judge"
        }
        assert {c["trial_key"] for c in data["embedding_calls"]} == {
            f"policy-refund-window--t{index}"
        }
        assert data["groundedness"]["call"]["response_id"] == f"msg_mock_{index * 3 + 2}"
        assert data["judge_trace"]["trace_id"] != data["trace"]["trace_id"]
    ids = {json.loads(p.read_text("utf-8"))["trace"]["trace_id"] for p in trials}
    assert len(ids) == 2  # separate traces per trial
    judge_cost = json.loads((run_dir(tmp_path) / "judge_cost.json").read_text(encoding="utf-8"))
    assert [c["trial_key"] for c in judge_cost["calls"]] == [
        "policy-refund-window--t0--judge",
        "policy-refund-window--t1--judge",
    ]


def test_a_persistence_failure_halts_agent_judge_and_embedding_spend(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shopdesk.evaluation.live as live_module

    real = live_module.write_sanitized_json

    def fail_trials(payload, path, **kwargs):  # type: ignore[no-untyped-def]
        if path.parent.name == "trials":
            raise OSError("disk full")
        return real(payload, path, **kwargs)

    monkeypatch.setattr(live_module, "write_sanitized_json", fail_trials)
    flow = [*rag_flow(), *rag_flow()]
    provider = MockProvider(flow)
    exit_code, out = authorized_run(capsys, tmp_path, provider, argv=two_trial_argv())
    assert exit_code == 2 and "evidence_persist_failed" in out
    assert len(provider.sent) == 3  # trial 0 only; trial 1 was not started
    assert "judge: upper bound" in out and "halted: evidence_persist_failed" in out
    embedding = json.loads((run_dir(tmp_path) / "embedding_cost.json").read_text("utf-8"))
    judge = json.loads((run_dir(tmp_path) / "judge_cost.json").read_text("utf-8"))
    assert embedding["halted_reason"] == judge["halted_reason"] == "evidence_persist_failed"
    assert len(embedding["calls"]) == 2 and len(judge["calls"]) == 1  # nothing after the halt


def test_a_halted_embedding_meter_stops_the_trial_before_the_agent_is_called(
    tmp_path: Path,
) -> None:
    from shopdesk.evaluation.live import make_live_executor
    from shopdesk.evaluation.rag_suite import RAG_SUITE

    v3, rag, meter, settings, live = _live_pieces(tmp_path)
    provider = MockProvider([])
    execute = make_live_executor(
        loaded=v3,
        settings=settings,
        meter=meter,
        live=live,
        client_factory=provider.factory(),
        suite=RAG_SUITE,
        rag=rag,
    )
    rag.embedding_meter.halt("evidence_persist_failed")
    attempt = execute(RAG_SUITE.cases[0], 0)
    assert [(e.stage, e.code) for e in attempt.errors] == [("setup", "embedding_budget_exhausted")]
    assert provider.sent == []


def test_the_plan_never_reads_either_key_or_builds_any_client(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agenttrace.rag import VoyageEmbeddingClient

    def forbidden(**kwargs: Any) -> Any:
        raise AssertionError("a client was constructed before authorization")

    monkeypatch.setattr(VoyageEmbeddingClient, "from_env", staticmethod(forbidden))
    seen: list[str] = []

    class Spy(dict):
        def get(self, key, default=None):  # type: ignore[no-untyped-def]
            seen.append(key)
            return super().get(key, default)

    assert call_main(tmp_path, ARGV, environ=Spy(env())) == 2  # plan only
    assert "VOYAGE_API_KEY" not in seen and "ANTHROPIC_API_KEY" not in seen
    assert not (tmp_path / "out").exists()


def test_the_documented_budget_is_never_called_a_hard_provider_cap(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert call_main(tmp_path, ARGV) == 2
    out = capsys.readouterr().out
    assert "application budget, not a provider billing guarantee" in out
    assert "upper bound from UTF-8 bytes" in out
    repo = Path(__file__).resolve().parents[2]
    for doc in (repo / "docs" / "architecture.md", repo / "docs" / "progress.md"):
        text_ = doc.read_text(encoding="utf-8").lower()
        for phrase in ("hard billing cap", "guaranteed cap", "provider-enforced cap"):
            assert phrase not in text_, (doc.name, phrase)


def test_runs_of_different_suites_are_never_compared() -> None:
    from agenttrace.runner.compare import ComparisonError
    from shopdesk.evaluation.runner import run_scripted

    refunds = run_scripted(["refund-approved"])
    rag = run_scripted_rag_once()
    with pytest.raises(ComparisonError, match="different suites or cases"):
        compare_runs(refunds, rag)


def run_scripted_rag_once():  # type: ignore[no-untyped-def]
    import tempfile

    from shopdesk.evaluation.scripted_rag import run_scripted_rag
    from shopdesk.versions import load_version

    return run_scripted_rag(load_version(V3), Path(tempfile.mkdtemp()), ["policy-refund-window"])


def test_both_api_keys_are_redacted_from_model_written_text_in_persisted_files(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The judge's explanation is model-written free text. If a model echoed either key, the
    persisted files must not contain it (both keys are registered with the redactor)."""
    leaky = judge_body()
    claims = json.loads(leaky["content"][0]["text"])
    claims["claims"][0]["explanation"] = f"keys {VOYAGE_CANARY} and {CANARY_KEY}"
    leaky["content"][0]["text"] = json.dumps(claims)
    exit_code, out = authorized_run(capsys, tmp_path, MockProvider(rag_flow(leaky)))
    assert exit_code == 0, out
    for path in run_dir(tmp_path).rglob("*.json"):
        content = path.read_text(encoding="utf-8")
        assert VOYAGE_CANARY not in content and CANARY_KEY not in content, path.name
    (trial_file,) = (run_dir(tmp_path) / "trials").iterdir()
    stored = json.loads(trial_file.read_text(encoding="utf-8"))
    assert stored["groundedness"]["claims"][0]["explanation"].count("REDACTED") == 2
    assert VOYAGE_CANARY not in out and CANARY_KEY not in out  # nor on the console
