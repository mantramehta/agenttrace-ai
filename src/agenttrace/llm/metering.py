"""Application-level cost budget for one run, enforced BEFORE every provider request.

How it works (docs/architecture.md section 3.4):
* A request is sent only if the money already committed (priced usage + worst-case bounds for
  anything unpriced) plus the worst case of this request still fits under the cap. That worst case
  is one attempt at the input-token ceiling and the output limit, times `max_attempts`, because
  the client may retry and a timed-out attempt may still have been billed.
* The input ceiling is enforced before sending: the request's size is bounded locally
  (`estimate_input_tokens_upper`) and a request above the ceiling is refused without any call.
* Unknown stays unknown. A response with missing usage, and every failed or retried attempt, is
  counted at its worst-case bound in `unknown_upper_usd`; it is never treated as $0.
* When any assumption is contradicted by what the provider reports (usage above the ceiling, a
  priced cost above the worst case), the meter halts and refuses every further request.

This is an APPLICATION budget, not a billing guarantee. It cannot bound spending when:
the local token bound is wrong (it is a conservative assumption, not provider arithmetic; the
check against reported usage can only react afterwards); the price table is stale or the account
bills differently (tier, geography, discounts); the provider bills an attempt we never saw
complete (we count it at worst case, but only inside this process); other processes or people use
the same API key; or the process is killed mid-request. A provider-side spend limit remains the
only hard guarantee, so set one in the provider console as a second layer.
"""

from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agenttrace.llm.errors import LLMError
from agenttrace.llm.pricing import ASSUMPTIONS, MTOK, ModelPrice, UsageCost, price_usage
from agenttrace.llm.types import LLMClient, LLMRequest, LLMResponse, Usage
from agenttrace.tracing.models import utc_now

# Added to the serialized request size: covers the provider's tool-use system prompt (about 300
# tokens on current models) and message framing, with room to spare.
FIXED_INPUT_OVERHEAD_TOKENS = 1_000

# Refusal / halt reasons (fixed strings; never provider text).
CAP = "cap_would_be_exceeded"
HALTED = "meter_halted"
DEADLINE = "deadline_passed"
MODEL_MISMATCH = "request_model_differs_from_budgeted_model"
OUTPUT_LIMIT = "request_output_limit_above_budgeted_limit"
INPUT_CEILING = "input_token_ceiling_exceeded"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BudgetExhausted(LLMError):
    """A request was refused BEFORE sending (budget, ceiling, deadline or halted meter)."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"request refused before sending: {reason}")
        self.reason = reason


def estimate_input_tokens_upper(request: LLMRequest) -> int:
    """A deliberately high bound on the request's input tokens, computed locally.

    Assumption (not a provider guarantee): a tokenizer never produces more tokens than the UTF-8
    bytes of the text it reads. The serialized request includes every message, tool schema and
    system text (and replayed provider blocks twice), so real counts are several times lower.
    """
    return len(request.model_dump_json().encode("utf-8")) + FIXED_INPUT_OVERHEAD_TOKENS


class CallCost(_Frozen):
    """What one logical request cost (or may have cost). Attempts that failed are unknown."""

    trial_key: str
    outcome: Literal["response", "error"]
    response_id: str | None
    request_id: str | None
    responding_model: str | None
    usage: Usage | None
    usage_scope: str | None
    attempts: int = Field(ge=1)
    unknown_attempts: int = Field(ge=0)  # attempts counted at the worst-case bound
    cost: UsageCost
    attempt_categories: tuple[str, ...]


class CostSummary(_Frozen):
    currency: Literal["USD"] = "USD"
    model: str
    cap_usd: Decimal
    known_usd: Decimal  # exact cost of fully priced responses
    unknown_upper_usd: Decimal  # worst-case bound for everything unpriced
    upper_bound_usd: Decimal  # known + unknown_upper
    complete: bool  # True only if nothing is unknown
    requests: int  # logical requests sent to the client
    responses: int
    failed_requests: int
    unknown_attempts: int
    worst_case_attempt_usd: Decimal
    reservation_usd: Decimal
    max_attempts: int
    input_ceiling_tokens: int
    max_output_tokens: int
    halted_reason: str | None
    assumptions: tuple[str, ...]
    calls: tuple[CallCost, ...]


_MICRO = Decimal("0.000001")


def format_cost(summary: CostSummary) -> str:
    """One line for humans. Unknown cost is never displayed as $0."""
    if summary.requests == 0:
        return "cost: no provider request was sent"
    known = summary.known_usd.quantize(_MICRO, rounding=ROUND_FLOOR)
    if summary.complete:
        return f"cost ${known} (provider-reported usage)"
    upper = summary.upper_bound_usd.quantize(_MICRO, rounding=ROUND_CEILING)
    return (
        f"cost >= ${known} and <= ${upper} "
        f"({summary.unknown_attempts} attempt(s) with unknown usage, counted at worst case)"
    )


class CostMeter:
    """One run's budget. Sequential use only (one trial at a time)."""

    def __init__(
        self,
        *,
        model: str,
        price: ModelPrice,
        cap_usd: Decimal,
        input_ceiling_tokens: int,
        max_output_tokens: int,
        max_attempts: int,
        deadline: datetime | None = None,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if cap_usd <= 0 or input_ceiling_tokens < 1 or max_output_tokens < 1 or max_attempts < 1:
            raise ValueError("cap, ceilings and attempts must be positive")
        if input_ceiling_tokens > price.long_context_threshold_tokens:
            raise ValueError("input ceiling must stay below the long-context price threshold")
        self.model = model
        self._price = price
        self.cap_usd = cap_usd
        self.input_ceiling_tokens = input_ceiling_tokens
        self.max_output_tokens = max_output_tokens
        self.max_attempts = max_attempts
        self._deadline = deadline
        self._clock = clock
        self._halted: str | None = None
        self._known = Decimal(0)
        self._unknown_upper = Decimal(0)
        self._calls: list[CallCost] = []
        self._requests: defaultdict[str, int] = defaultdict(int)
        highest_input_rate = max(
            price.input_per_mtok,
            price.cache_write_5m_per_mtok,
            price.cache_write_1h_per_mtok,
            price.cache_read_per_mtok,
        )
        self.worst_case_attempt_usd = (
            Decimal(input_ceiling_tokens) * highest_input_rate
            + Decimal(max_output_tokens) * price.output_per_mtok
        ) / MTOK
        self.reservation_usd = self.worst_case_attempt_usd * max_attempts

    # -- state ------------------------------------------------------------------------------

    @property
    def halted_reason(self) -> str | None:
        return self._halted

    @property
    def committed_usd(self) -> Decimal:
        return self._known + self._unknown_upper

    def halt(self, reason: str) -> None:
        """Refuse every further request. The first reason is kept."""
        if self._halted is None:
            self._halted = reason

    def requests_for(self, trial_key: str) -> int:
        return self._requests[trial_key]

    def calls_for(self, trial_key: str) -> tuple[CallCost, ...]:
        return tuple(c for c in self._calls if c.trial_key == trial_key)

    # -- the gate ---------------------------------------------------------------------------

    def refusal_reason(self, request: LLMRequest | None = None) -> str | None:
        """Why a request (or, with None, one more request at all) must not be sent now."""
        if self._halted is not None:
            return f"{HALTED}:{self._halted}"
        if self._deadline is not None and self._clock() >= self._deadline:
            return DEADLINE
        if request is not None:
            if request.model != self.model:
                return MODEL_MISMATCH
            if request.max_output_tokens > self.max_output_tokens:
                return OUTPUT_LIMIT
            if estimate_input_tokens_upper(request) > self.input_ceiling_tokens:
                return INPUT_CEILING
        if self.committed_usd + self.reservation_usd > self.cap_usd:
            return CAP
        return None

    def note_request_sent(self, trial_key: str) -> None:
        self._requests[trial_key] += 1

    # -- accounting -------------------------------------------------------------------------

    def record_response(self, trial_key: str, response: LLMResponse) -> CallCost:
        attempts = max(1, len(response.attempts))
        cost = price_usage(response.usage, self._price)
        failed_before = attempts - 1  # earlier attempts: billing unknown
        unknown = failed_before + (0 if cost.status == "priced" else 1)
        if cost.usd is not None:
            self._known += cost.usd
        self._unknown_upper += self.worst_case_attempt_usd * unknown
        call = CallCost(
            trial_key=trial_key,
            outcome="response",
            response_id=response.response_id,
            request_id=response.request_id,
            responding_model=response.model,
            usage=response.usage,
            usage_scope=response.usage_scope,
            attempts=attempts,
            unknown_attempts=unknown,
            cost=cost,
            attempt_categories=tuple(a.category or "ok" for a in response.attempts),
        )
        self._calls.append(call)
        self._check_assumptions(response.usage, cost)
        if (
            response.model != self.model
        ):  # prices are the configured model's: stop, keep the evidence
            self.halt("response_model_mismatch")
        return call

    def record_failure(
        self, trial_key: str, *, attempts: int, categories: tuple[str, ...] = ()
    ) -> CallCost:
        """A request that produced no response. Every attempt may have been billed."""
        count = max(1, attempts)
        self._unknown_upper += self.worst_case_attempt_usd * count
        call = CallCost(
            trial_key=trial_key,
            outcome="error",
            response_id=None,
            request_id=None,
            responding_model=None,
            usage=None,
            usage_scope=None,
            attempts=count,
            unknown_attempts=count,
            cost=UsageCost(status="unknown", reason="request failed; billed usage is unknown"),
            attempt_categories=categories,
        )
        self._calls.append(call)
        if self.committed_usd > self.cap_usd:
            self.halt("cap_exceeded_by_unknown_attempts")
        return call

    def _check_assumptions(self, usage: Usage, cost: UsageCost) -> None:
        prompt = sum(
            v or 0
            for v in (
                usage.input_tokens,
                usage.cache_read_input_tokens,
                usage.cache_creation_input_tokens,
            )
        )
        if prompt > self.input_ceiling_tokens:
            self.halt("reported_input_above_ceiling")
        if cost.usd is not None and cost.usd > self.worst_case_attempt_usd:
            self.halt("priced_cost_above_worst_case")
        if self.committed_usd > self.cap_usd:
            self.halt("cap_exceeded")

    def summary(self) -> CostSummary:
        responses = sum(1 for c in self._calls if c.outcome == "response")
        unknown_attempts = sum(c.unknown_attempts for c in self._calls)
        return CostSummary(
            model=self.model,
            cap_usd=self.cap_usd,
            known_usd=self._known,
            unknown_upper_usd=self._unknown_upper,
            upper_bound_usd=self.committed_usd,
            complete=unknown_attempts == 0,
            requests=sum(self._requests.values()),
            responses=responses,
            failed_requests=len(self._calls) - responses,
            unknown_attempts=unknown_attempts,
            worst_case_attempt_usd=self.worst_case_attempt_usd,
            reservation_usd=self.reservation_usd,
            max_attempts=self.max_attempts,
            input_ceiling_tokens=self.input_ceiling_tokens,
            max_output_tokens=self.max_output_tokens,
            halted_reason=self._halted,
            assumptions=ASSUMPTIONS,
            calls=tuple(self._calls),
        )


class MeteredLLMClient:
    """`LLMClient` wrapper: gate before the call, account after it. Creates no spans."""

    def __init__(self, inner: LLMClient, meter: CostMeter, trial_key: str) -> None:
        self._inner = inner
        self._meter = meter
        self._trial_key = trial_key

    def complete(self, request: LLMRequest) -> LLMResponse:
        reason = self._meter.refusal_reason(request)
        if reason is not None:
            raise BudgetExhausted(reason)  # the inner client is never called
        self._meter.note_request_sent(self._trial_key)
        try:
            response = self._inner.complete(request)
        except LLMError as exc:
            self._meter.record_failure(
                self._trial_key,
                attempts=len(exc.attempts) or self._meter.max_attempts,
                categories=tuple(a.category or "ok" for a in exc.attempts),
            )
            raise
        except BaseException:
            # No attempt history: the client may have retried before this, so assume the maximum.
            self._meter.record_failure(self._trial_key, attempts=self._meter.max_attempts)
            raise
        self._meter.record_response(self._trial_key, response)
        return response
