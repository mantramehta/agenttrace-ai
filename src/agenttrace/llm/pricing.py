"""Provider price table and the pure function that turns reported usage into a cost.

Rules (docs/architecture.md section 3.4):
* Prices come from a reviewed TOML table with a verification date; nothing is guessed. Rates are
  exact `Decimal` values written as strings; floats are rejected.
* Unknown stays unknown. If any usage field is missing, a cache write is reported, or the prompt is
  above the model's long-context threshold, the cost is `unknown` with a reason. It is never 0.
* The table assumes standard tier, standard speed and global inference geography. The request
  never asks for anything else; `ASSUMPTIONS` is copied into every cost record.
"""

import tomllib
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agenttrace.llm.types import Usage

MTOK = Decimal(1_000_000)
MAX_PRICE_AGE_DAYS = 30

ASSUMPTIONS: tuple[str, ...] = (
    "standard service tier",
    "standard speed (fast mode is never requested)",
    "global inference geography (no US-only 1.1x multiplier)",
    "no prompt caching is requested",
    "thinking tokens are billed as output tokens and are bounded by max_output_tokens",
)


class PriceTableError(ValueError):
    """The price table is missing, malformed, or does not list the model."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _decimal(value: object) -> Decimal:
    # Strings only: a float would silently carry binary rounding into money.
    if not isinstance(value, str):
        raise ValueError('rates must be decimal strings, e.g. "0.10"')
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise ValueError("not a decimal number") from None
    if not number.is_finite() or number < 0:
        raise ValueError("rates must be finite and non-negative")
    return number


class ModelPrice(_Frozen):
    input_per_mtok: Decimal
    cache_write_5m_per_mtok: Decimal
    cache_write_1h_per_mtok: Decimal
    cache_read_per_mtok: Decimal
    output_per_mtok: Decimal
    long_context_threshold_tokens: int = Field(ge=1)

    @field_validator(
        "input_per_mtok",
        "cache_write_5m_per_mtok",
        "cache_write_1h_per_mtok",
        "cache_read_per_mtok",
        "output_per_mtok",
        mode="before",
    )
    @classmethod
    def _rates_are_exact(cls, value: object) -> Decimal:
        return _decimal(value)


class PriceTable(_Frozen):
    provider: str = Field(min_length=1)
    source_url: str = Field(min_length=1)
    verified_on: date
    currency: Literal["USD"]
    models: dict[str, ModelPrice] = Field(min_length=1)

    def price_for(self, model: str) -> ModelPrice:
        try:
            return self.models[model]
        except KeyError:
            raise PriceTableError("model is not in the verified price table") from None

    def age_days(self, today: date) -> int:
        return (today - self.verified_on).days

    def check_fresh(self, today: date) -> None:
        age = self.age_days(today)
        if age < 0:
            raise PriceTableError("price table verification date is in the future")
        if age > MAX_PRICE_AGE_DAYS:
            raise PriceTableError(
                f"price table was verified {age} days ago (limit {MAX_PRICE_AGE_DAYS}); "
                "re-verify the prices and update verified_on"
            )


def default_price_table_path() -> Path:
    return Path(__file__).resolve().parent / "prices" / "anthropic.toml"


def load_price_table(path: Path | None = None) -> PriceTable:
    source = default_price_table_path() if path is None else Path(path)
    try:
        data: dict[str, Any] = tomllib.loads(source.read_text(encoding="utf-8"))
        return PriceTable.model_validate(data)
    except (OSError, tomllib.TOMLDecodeError):
        raise PriceTableError("price table could not be read") from None
    except ValueError:  # pydantic.ValidationError is a ValueError; its text may echo input
        raise PriceTableError("price table is invalid") from None


class UsageCost(_Frozen):
    status: Literal["priced", "unknown"]
    usd: Decimal | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if (self.status == "priced") != (self.usd is not None):
            raise ValueError("usd must be set exactly when the status is 'priced'")
        if self.status == "unknown" and not self.reason:
            raise ValueError("an unknown cost needs a reason")
        return self


def _unknown(reason: str) -> UsageCost:
    return UsageCost(status="unknown", reason=reason)


def price_usage(usage: Usage, price: ModelPrice) -> UsageCost:
    """Exact cost of one successful response, or an unknown cost with the reason (never 0)."""
    fields = {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_read_input_tokens": usage.cache_read_input_tokens,
        "cache_creation_input_tokens": usage.cache_creation_input_tokens,
    }
    missing = sorted(name for name, value in fields.items() if value is None)
    if missing:
        return _unknown("usage not reported: " + ", ".join(missing))
    assert usage.input_tokens is not None and usage.output_tokens is not None
    assert usage.cache_read_input_tokens is not None
    assert usage.cache_creation_input_tokens is not None
    if usage.cache_creation_input_tokens > 0:
        return _unknown("cache writes were reported but no caching was requested")
    prompt = usage.input_tokens + usage.cache_read_input_tokens + usage.cache_creation_input_tokens
    if prompt > price.long_context_threshold_tokens:
        return _unknown("prompt is above the long-context price threshold")
    total = (
        Decimal(usage.input_tokens) * price.input_per_mtok
        + Decimal(usage.cache_read_input_tokens) * price.cache_read_per_mtok
        + Decimal(usage.output_tokens) * price.output_per_mtok
    ) / MTOK
    return UsageCost(status="priced", usd=total)
