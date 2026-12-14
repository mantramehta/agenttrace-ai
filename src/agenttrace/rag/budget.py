"""Application budget for embedding requests (Voyage), enforced BEFORE every request.

The embedding adapter returns no billed usage, so the budget works only with an upper bound:
  * tokens <= UTF-8 bytes of each text (the same assumption as the LLM cost meter: a tokenizer never
    produces more tokens than the bytes it reads), plus `PER_TEXT_OVERHEAD_TOKENS` for the
    instruction the provider prepends for `input_type`;
  * the upper bound is reserved before sending and is never given back, also when the request
    fails (it may still have been billed). Nothing is ever recorded as free.
When a request would take the reserved total above the cap, it is refused before sending
(`EmbeddingBudgetExhausted`, a provider-side failure for the caller: retrieval fails, the trial
is errored, never a zero-hit "success").

This is an application budget, not a billing guarantee (other processes may use the same key;
free-token allowances are ignored, so real spend is usually far lower than the bound).
"""

import tomllib
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agenttrace.rag.embeddings import EmbeddingClient, EmbeddingProviderError, Vector

MTOK = Decimal(1_000_000)
MAX_PRICE_AGE_DAYS = 30
PER_TEXT_OVERHEAD_TOKENS = 64


class EmbeddingPriceError(ValueError):
    """The embedding price table is missing, stale, malformed, or does not list the model."""


class EmbeddingBudgetExhausted(EmbeddingProviderError):
    """An embedding request was refused BEFORE sending; nothing was called."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EmbeddingPrice(_Frozen):
    input_per_mtok: Decimal

    @field_validator("input_per_mtok", mode="before")
    @classmethod
    def _decimal_string(cls, value: object) -> Decimal:
        if not isinstance(value, str):  # floats would carry binary rounding into money
            raise ValueError("rates must be decimal strings")
        try:
            number = Decimal(value)
        except InvalidOperation:
            raise ValueError("not a decimal number") from None
        if not number.is_finite() or number < 0:
            raise ValueError("rates must be finite and non-negative")
        return number


class EmbeddingPriceTable(_Frozen):
    provider: str
    source_url: str
    verified_on: date
    currency: Literal["USD"]
    models: dict[str, EmbeddingPrice] = Field(min_length=1)

    def price_for(self, model: str) -> EmbeddingPrice:
        try:
            return self.models[model]
        except KeyError:
            raise EmbeddingPriceError(
                "embedding model is not in the verified price table"
            ) from None

    def check_fresh(self, today: date) -> None:
        age = (today - self.verified_on).days
        if age < 0 or age > MAX_PRICE_AGE_DAYS:
            raise EmbeddingPriceError(
                f"embedding price table must be verified within {MAX_PRICE_AGE_DAYS} days"
            )


def load_embedding_price_table(path: Path | None = None) -> EmbeddingPriceTable:
    source = Path(__file__).resolve().parent / "prices" / "voyage.toml" if path is None else path
    try:
        return EmbeddingPriceTable.model_validate(tomllib.loads(source.read_text(encoding="utf-8")))
    except (OSError, tomllib.TOMLDecodeError):
        raise EmbeddingPriceError("embedding price table could not be read") from None
    except ValueError:
        raise EmbeddingPriceError("embedding price table is invalid") from None


def upper_bound_tokens(texts: Sequence[str]) -> int:
    return sum(len(t.encode("utf-8")) + PER_TEXT_OVERHEAD_TOKENS for t in texts)


class EmbeddingCall(_Frozen):
    trial_key: str
    kind: Literal["documents", "query"]
    texts: int = Field(ge=0)
    upper_bound_tokens: int = Field(ge=0)
    upper_bound_usd: Decimal
    outcome: Literal["ok", "failed", "refused"]


class EmbeddingCostSummary(_Frozen):
    currency: Literal["USD"] = "USD"
    provider: str
    model: str
    input_per_mtok: Decimal
    cap_usd: Decimal
    upper_bound_usd: Decimal  # every sent request at its upper bound; refused ones excluded
    requests_sent: int
    requests_refused: int
    halted_reason: str | None
    basis: str = "upper bound from UTF-8 bytes; provider-reported usage is not read"
    calls: tuple[EmbeddingCall, ...]


class EmbeddingMeter:
    """One run's embedding budget. Sequential use only; `trial_key` names who is spending."""

    def __init__(
        self, *, provider: str, model: str, price: EmbeddingPrice, cap_usd: Decimal
    ) -> None:
        if cap_usd <= 0:
            raise ValueError("the embedding cap must be positive")
        self.provider, self.model, self._price, self.cap_usd = provider, model, price, cap_usd
        self.trial_key = "index-build"
        self._committed = Decimal(0)
        self._calls: list[EmbeddingCall] = []
        self._halted: str | None = None

    def cost_of(self, texts: Sequence[str]) -> Decimal:
        return Decimal(upper_bound_tokens(texts)) * self._price.input_per_mtok / MTOK

    @property
    def committed_usd(self) -> Decimal:
        return self._committed

    @property
    def halted_reason(self) -> str | None:
        return self._halted

    def halt(self, reason: str) -> None:
        if self._halted is None:
            self._halted = reason

    def fits(self, texts: Sequence[str]) -> bool:
        return self._halted is None and self._committed + self.cost_of(texts) <= self.cap_usd

    def reserve(self, texts: Sequence[str], kind: Literal["documents", "query"]) -> int:
        """Commit the upper bound and return the call's index, or refuse (nothing is sent)."""
        cost = self.cost_of(texts)
        if not self.fits(texts):
            self._calls.append(self._call(texts, kind, cost, "refused"))
            raise EmbeddingBudgetExhausted("embedding request refused before sending: budget")
        self._committed += cost
        self._calls.append(self._call(texts, kind, cost, "ok"))
        return len(self._calls) - 1

    def mark_failed(self, index: int) -> None:
        self._calls[index] = self._calls[index].model_copy(update={"outcome": "failed"})

    def calls_for(self, trial_key: str) -> tuple[EmbeddingCall, ...]:
        return tuple(c for c in self._calls if c.trial_key == trial_key)

    def _call(
        self, texts: Sequence[str], kind: Literal["documents", "query"], cost: Decimal, outcome: str
    ) -> EmbeddingCall:
        return EmbeddingCall(
            trial_key=self.trial_key,
            kind=kind,
            texts=len(texts),
            upper_bound_tokens=upper_bound_tokens(texts),
            upper_bound_usd=cost,
            outcome=outcome,  # type: ignore[arg-type]
        )

    def summary(self) -> EmbeddingCostSummary:
        return EmbeddingCostSummary(
            provider=self.provider,
            model=self.model,
            input_per_mtok=self._price.input_per_mtok,
            cap_usd=self.cap_usd,
            upper_bound_usd=self._committed,
            requests_sent=sum(1 for c in self._calls if c.outcome != "refused"),
            requests_refused=sum(1 for c in self._calls if c.outcome == "refused"),
            halted_reason=self._halted,
            calls=tuple(self._calls),
        )


class MeteredEmbeddingClient:
    """An `EmbeddingClient` that reserves budget before every request. Same identity as `inner`,
    so cache entries and index identity are exactly those of the real client."""

    def __init__(self, inner: EmbeddingClient, meter: EmbeddingMeter) -> None:
        if (inner.provider, inner.model_id) != (meter.provider, meter.model):
            raise ValueError("the embedding meter is budgeted for a different provider or model")
        self._inner, self._meter = inner, meter
        if getattr(inner, "origin", None) is not None:
            self.origin = inner.origin  # type: ignore[attr-defined]  # pass the origin through
        self.provider, self.model_id, self.dimensions = (
            inner.provider,
            inner.model_id,
            inner.dimensions,
        )

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        if not texts:
            return []  # no request, no spend
        index = self._meter.reserve(texts, "documents")
        try:
            return self._inner.embed_documents(texts)
        except BaseException:
            self._meter.mark_failed(index)  # the reservation stays: it may have been billed
            raise

    def embed_query(self, text: str) -> Vector:
        index = self._meter.reserve([text], "query")
        try:
            return self._inner.embed_query(text)
        except BaseException:
            self._meter.mark_failed(index)
            raise
