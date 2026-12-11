"""Price table and cost computation: exact decimals, and unknown usage is never priced as zero."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from agenttrace.llm.pricing import (
    ASSUMPTIONS,
    PriceTableError,
    UsageCost,
    load_price_table,
    price_usage,
)
from agenttrace.llm.types import Usage

TABLE = load_price_table()
HAIKU = TABLE.price_for("claude-haiku-5-5")


def full(input_tokens: int = 0, output_tokens: int = 0, read: int = 0, write: int = 0) -> Usage:
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=read,
        cache_creation_input_tokens=write,
    )


def test_the_bundled_table_matches_the_numbers_verified_on_2026_12_10() -> None:
    assert (TABLE.provider, TABLE.currency, TABLE.verified_on) == (
        "anthropic",
        "USD",
        date(2026, 12, 10),
    )
    assert TABLE.source_url == "https://platform.claude.com/docs/en/about-claude/pricing"
    assert set(TABLE.models) == {"claude-haiku-5-5"}  # only models that were actually verified
    assert (
        HAIKU.input_per_mtok,
        HAIKU.cache_write_5m_per_mtok,
        HAIKU.cache_write_1h_per_mtok,
        HAIKU.cache_read_per_mtok,
        HAIKU.output_per_mtok,
        HAIKU.long_context_threshold_tokens,
    ) == (
        Decimal("0.10"),
        Decimal("0.125"),
        Decimal("0.20"),
        Decimal("0.01"),
        Decimal("0.50"),
        100_000,
    )


def test_cost_is_exact_decimal_arithmetic() -> None:
    cost = price_usage(full(input_tokens=1000, output_tokens=500, read=2000), HAIKU)
    # (1000 * 0.10 + 2000 * 0.01 + 500 * 0.50) / 1e6 = 370 / 1e6
    assert cost.status == "priced" and cost.usd == Decimal("0.00037")
    assert price_usage(full(), HAIKU).usd == Decimal(0)  # reported zeros really are zero


@pytest.mark.parametrize(
    "field",
    ["input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"],
)
def test_a_missing_usage_field_is_unknown_never_zero(field: str) -> None:
    values = {
        "input_tokens": 10,
        "output_tokens": 10,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
        field: None,
    }
    cost = price_usage(Usage(**values), HAIKU)
    assert cost.status == "unknown" and cost.usd is None and field in (cost.reason or "")


def test_nothing_reported_at_all_is_unknown() -> None:
    cost = price_usage(Usage(), HAIKU)
    assert cost.status == "unknown" and cost.usd is None


def test_a_reported_cache_write_is_unknown_because_none_was_requested() -> None:
    cost = price_usage(full(input_tokens=10, write=1), HAIKU)
    assert cost.status == "unknown" and "cache write" in (cost.reason or "")


def test_the_long_context_threshold_counts_cache_reads_and_is_never_priced() -> None:
    assert price_usage(full(input_tokens=100_000), HAIKU).status == "priced"
    assert price_usage(full(input_tokens=100_001), HAIKU).status == "unknown"
    over = price_usage(full(input_tokens=50_000, read=50_001), HAIKU)
    assert over.status == "unknown" and "long-context" in (over.reason or "")


def test_a_priced_cost_needs_an_amount_and_an_unknown_needs_a_reason() -> None:
    with pytest.raises(ValidationError):
        UsageCost(status="priced")
    with pytest.raises(ValidationError):
        UsageCost(status="unknown")
    with pytest.raises(ValidationError):
        UsageCost(status="unknown", usd=Decimal(0), reason="x")


def test_the_assumptions_are_recorded_in_words() -> None:
    joined = " ".join(ASSUMPTIONS)
    for word in ("standard service tier", "global", "no prompt caching", "thinking tokens"):
        assert word in joined


# --- table validation --------------------------------------------------------------------------


def write_table(tmp_path: Path, rate: str, verified: str = "2026-12-10") -> Path:
    path = tmp_path / "prices.toml"
    path.write_text(
        f'provider = "anthropic"\nsource_url = "https://example.invalid"\n'
        f'verified_on = {verified}\ncurrency = "USD"\n\n[models."m"]\n'
        f'input_per_mtok = {rate}\ncache_write_5m_per_mtok = "0.1"\n'
        f'cache_write_1h_per_mtok = "0.1"\ncache_read_per_mtok = "0.1"\n'
        f'output_per_mtok = "0.1"\nlong_context_threshold_tokens = 1000\n',
        encoding="utf-8",
    )
    return path


def test_a_valid_custom_table_loads(tmp_path: Path) -> None:
    assert load_price_table(write_table(tmp_path, '"0.25"')).price_for(
        "m"
    ).input_per_mtok == Decimal("0.25")


@pytest.mark.parametrize("rate", ["0.10", "1", '"-0.1"', '"nan"', '"inf"', '"abc"', '""'])
def test_float_integer_negative_or_non_finite_rates_are_rejected(tmp_path: Path, rate: str) -> None:
    with pytest.raises(PriceTableError, match="invalid"):
        load_price_table(write_table(tmp_path, rate))


def test_an_unknown_model_is_refused() -> None:
    with pytest.raises(PriceTableError, match="not in the verified price table"):
        TABLE.price_for("claude-unlisted-1")


def test_a_stale_or_future_table_is_refused() -> None:
    TABLE.check_fresh(date(2026, 12, 10))
    TABLE.check_fresh(date(2027, 1, 9))  # exactly 30 days
    with pytest.raises(PriceTableError, match="31 days ago"):
        TABLE.check_fresh(date(2027, 1, 10))
    with pytest.raises(PriceTableError, match="future"):
        TABLE.check_fresh(date(2026, 12, 9))


def test_an_unreadable_or_broken_table_never_echoes_its_content(tmp_path: Path) -> None:
    broken = tmp_path / "broken.toml"
    broken.write_text("provider = 'sk-ant-CANARY-0000000000' [[[", encoding="utf-8")
    with pytest.raises(PriceTableError) as info:
        load_price_table(broken)
    assert "CANARY" not in str(info.value)
    with pytest.raises(PriceTableError, match="could not be read"):
        load_price_table(tmp_path / "missing.toml")
