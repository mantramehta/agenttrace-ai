"""Embedding budget: upper bound reserved before every request, refused when over, never free."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fake_embeddings import FakeEmbeddingClient, boom

from agenttrace.rag import EmbeddingProviderError
from agenttrace.rag.budget import (
    MTOK,
    PER_TEXT_OVERHEAD_TOKENS,
    EmbeddingBudgetExhausted,
    EmbeddingMeter,
    EmbeddingPrice,
    EmbeddingPriceError,
    MeteredEmbeddingClient,
    load_embedding_price_table,
    upper_bound_tokens,
)

PRICE = EmbeddingPrice(input_per_mtok="0.02")  # type: ignore[arg-type]


def meter(cap: str = "1.00") -> EmbeddingMeter:
    return EmbeddingMeter(
        provider="fake", model="fake-hash-embedding", price=PRICE, cap_usd=Decimal(cap)
    )


def test_the_bundled_voyage_price_is_verified_and_fresh() -> None:
    table = load_embedding_price_table()
    assert table.price_for("voyage-4-lite").input_per_mtok == Decimal("0.02")
    table.check_fresh(date(2026, 12, 14))
    with pytest.raises(EmbeddingPriceError):
        table.check_fresh(date(2027, 2, 1))  # stale
    with pytest.raises(EmbeddingPriceError):
        table.check_fresh(date(2026, 12, 1))  # verified in the future
    with pytest.raises(EmbeddingPriceError):
        table.price_for("unknown-model")


def test_rates_must_be_decimal_strings(tmp_path: Path) -> None:
    bad = tmp_path / "p.toml"
    bad.write_text(
        'provider = "v"\nsource_url = "u"\nverified_on = 2026-12-13\ncurrency = "USD"\n'
        '[models."m"]\ninput_per_mtok = 0.02\n',
        encoding="utf-8",
    )
    with pytest.raises(EmbeddingPriceError):
        load_embedding_price_table(bad)


def test_upper_bound_counts_utf8_bytes_plus_overhead() -> None:
    assert upper_bound_tokens(["abc", "é"]) == 3 + 2 + 2 * PER_TEXT_OVERHEAD_TOKENS
    assert (
        meter().cost_of(["abc"]) == Decimal(3 + PER_TEXT_OVERHEAD_TOKENS) * Decimal("0.02") / MTOK
    )


def test_requests_are_reserved_before_sending_and_refused_over_the_cap() -> None:
    m = meter("0.000002")  # room for about 100 tokens
    client = MeteredEmbeddingClient(FakeEmbeddingClient(), m)
    client.embed_query("short")
    assert m.committed_usd > 0 and m.summary().requests_sent == 1
    inner = FakeEmbeddingClient()
    blocked = MeteredEmbeddingClient(inner, m)
    with pytest.raises(EmbeddingBudgetExhausted):
        blocked.embed_documents(["x" * 500])
    assert inner.calls == []  # refused requests never reach the provider
    assert m.summary().requests_refused == 1
    assert isinstance(EmbeddingBudgetExhausted("x"), EmbeddingProviderError)  # a provider failure


def test_a_failed_request_keeps_its_reservation() -> None:
    m = meter()
    inner = FakeEmbeddingClient()
    inner.fail_with = boom()
    with pytest.raises(EmbeddingProviderError):
        MeteredEmbeddingClient(inner, m).embed_documents(["abc"])
    (call,) = m.summary().calls
    assert call.outcome == "failed" and m.committed_usd == call.upper_bound_usd > 0


def test_empty_input_costs_nothing_and_sends_nothing() -> None:
    m = meter()
    inner = FakeEmbeddingClient()
    assert MeteredEmbeddingClient(inner, m).embed_documents([]) == []
    assert inner.calls == [] and m.committed_usd == 0


def test_spend_is_attributed_to_the_current_trial_key() -> None:
    m = meter()
    client = MeteredEmbeddingClient(FakeEmbeddingClient(), m)
    client.embed_documents(["corpus"])
    m.trial_key = "case--t0"
    client.embed_query("q")
    assert [c.kind for c in m.calls_for("index-build")] == ["documents"]
    assert [c.kind for c in m.calls_for("case--t0")] == ["query"]


def test_identity_is_passed_through_so_the_cache_is_unchanged() -> None:
    inner = FakeEmbeddingClient(dimensions=16)
    client = MeteredEmbeddingClient(inner, meter())
    assert (client.provider, client.model_id, client.dimensions) == ("fake", inner.model_id, 16)
    with pytest.raises(ValueError):
        MeteredEmbeddingClient(FakeEmbeddingClient(model_id="other"), meter())


def test_a_halted_meter_refuses_everything() -> None:
    m = meter()
    m.halt("evidence_persist_failed")
    with pytest.raises(EmbeddingBudgetExhausted):
        MeteredEmbeddingClient(FakeEmbeddingClient(), m).embed_query("q")
    assert m.summary().halted_reason == "evidence_persist_failed"
