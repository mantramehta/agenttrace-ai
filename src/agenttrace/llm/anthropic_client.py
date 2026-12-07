"""The single Anthropic adapter.

Design (see docs/architecture.md section 3.4):
* SDK retries are disabled (`max_retries=0`); this client owns one bounded retry loop so that
  every attempt is recorded (status, category, request id, measured duration, decision, wait).
* Responses are normalized from the raw JSON body. Each block keeps its exact provider dict in
  `provider_raw`, and `to_anthropic_params` sends that dict back unchanged on replay.
* Unknown or malformed blocks are rejected (`LLMResponseError`), never dropped or repaired.
* Sampling parameters, `thinking`, `tool_choice`, `strict`, and `fallbacks` are never sent.
* Only `LLMError` subclasses (safe messages, attempts attached) leave `complete()`;
  configuration problems raise `LLMConfigurationError` before any request.
* One `SpanKind.LLM` span per logical request when a tracer is given; attempt evidence is
  written to it after every attempt, so it survives failures.
"""

import copy
import json
import random
import re
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import anthropic
import httpx2

from agenttrace.config import AnthropicSettings, LLMConfigurationError
from agenttrace.llm.errors import (
    LLMError,
    LLMRequestRejected,
    LLMResponseError,
    LLMRetriesExhausted,
)
from agenttrace.llm.retry import classify, next_delay, retry_after_seconds
from agenttrace.llm.types import (
    AttemptCategory,
    AttemptRecord,
    ContentBlock,
    JsonObject,
    LLMRequest,
    LLMResponse,
    ProviderBlock,
    TextBlock,
    ToolCallBlock,
    Usage,
)
from agenttrace.tracing import Span, SpanKind, Tracer
from agenttrace.tracing import attributes as attr

PROVIDER = "anthropic"
_OPAQUE_BLOCK_TYPES = ("thinking", "redacted_thinking")
_USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
_SAFE_ERROR_TYPE = re.compile(r"^[a-z_]{1,64}$")
# Provider request ids look like "req_011C..."; anything else in the header is untrusted.
_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


def _safe_request_id(value: str | None) -> str | None:
    """The header value if it is a short, plain identifier; otherwise None (never invented,
    never echoed: an oversized or odd value could carry sensitive text into messages/traces)."""
    return value if value is not None and _SAFE_REQUEST_ID.fullmatch(value) else None


# --- request translation (pure) --------------------------------------------------------------


def _block_to_anthropic(block: ContentBlock) -> JsonObject:
    if isinstance(block, ProviderBlock):
        return copy.deepcopy(block.provider_raw)
    if isinstance(block, TextBlock | ToolCallBlock) and block.provider_raw is not None:
        return copy.deepcopy(block.provider_raw)  # exact replay of what the provider sent
    if isinstance(block, TextBlock):
        return {"type": "text", "text": block.text}
    if isinstance(block, ToolCallBlock):
        return {
            "type": "tool_use",
            "id": block.call_id,
            "name": block.name,
            "input": block.arguments,
        }
    content = block.content
    return {
        "type": "tool_result",
        "tool_use_id": block.call_id,
        "content": content if isinstance(content, str) else json.dumps(content, sort_keys=True),
        "is_error": block.is_error,
    }


def to_anthropic_params(request: LLMRequest) -> dict[str, Any]:
    """Translate a provider-neutral request into Messages API parameters."""
    params: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_output_tokens,
        "messages": [
            {"role": m.role, "content": [_block_to_anthropic(b) for b in m.content]}
            for m in request.messages
        ],
    }
    if request.system is not None:
        params["system"] = request.system
    if request.tools:
        params["tools"] = [t.model_dump(mode="json") for t in request.tools]
    if request.effort is not None:
        params["output_config"] = {"effort": request.effort}
    return params


# --- response normalization (pure) -------------------------------------------------------


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise LLMResponseError(f"malformed provider response: {reason}")


def _normalize_block(index: int, raw: object) -> ContentBlock:
    _require(isinstance(raw, dict), f"content[{index}] is not an object")
    assert isinstance(raw, dict)
    kind = raw.get("type")
    if kind == "text":
        _require(isinstance(raw.get("text"), str), f"content[{index}] text is not a string")
        return TextBlock(text=raw["text"], provider_raw=raw)
    if kind == "tool_use":
        call_id, name, args = raw.get("id"), raw.get("name"), raw.get("input")
        _require(isinstance(call_id, str) and bool(call_id), f"content[{index}] tool_use has no id")
        _require(isinstance(name, str) and bool(name), f"content[{index}] tool_use has no name")
        _require(isinstance(args, dict), f"content[{index}] tool_use input is not an object")
        return ToolCallBlock(call_id=call_id, name=name, arguments=args, provider_raw=raw)  # type: ignore[arg-type]
    if kind in _OPAQUE_BLOCK_TYPES:
        return ProviderBlock(provider_type=kind, provider_raw=raw)  # type: ignore[arg-type]
    # Fail closed: an unexpected block could mean something happened that we did not observe.
    raise LLMResponseError(
        f"malformed provider response: unsupported block type at content[{index}]"
    )


def _normalize_usage(raw: object) -> Usage:
    if raw is None:
        return Usage()
    _require(isinstance(raw, dict), "usage is not an object")
    assert isinstance(raw, dict)
    values: dict[str, int | None] = {}
    for field in _USAGE_FIELDS:
        value = raw.get(field)
        _require(
            value is None
            or (isinstance(value, int) and not isinstance(value, bool) and value >= 0),
            f"usage.{field} is not a non-negative integer",
        )
        values[field] = value  # missing stays None, never 0
    return Usage(**values)


def normalize_response(body: object, *, request_id: str | None) -> LLMResponse:
    """Build an `LLMResponse` from the raw Messages API JSON body, without inventing fields."""
    _require(isinstance(body, dict), "body is not an object")
    assert isinstance(body, dict)
    response_id, model, stop_reason = body.get("id"), body.get("model"), body.get("stop_reason")
    _require(isinstance(response_id, str) and bool(response_id), "missing id")
    _require(isinstance(model, str) and bool(model), "missing model")
    _require(isinstance(stop_reason, str) and bool(stop_reason), "missing stop_reason")
    content = body.get("content")
    _require(isinstance(content, list), "missing content list")
    assert isinstance(content, list)
    stop_details = body.get("stop_details")
    _require(
        stop_details is None or isinstance(stop_details, dict), "stop_details is not an object"
    )
    return LLMResponse(
        response_id=response_id,  # type: ignore[arg-type]
        model=model,  # type: ignore[arg-type]
        content=tuple(_normalize_block(i, block) for i, block in enumerate(content)),
        stop_reason=stop_reason,  # type: ignore[arg-type]
        stop_details=stop_details,  # type: ignore[arg-type]
        usage=_normalize_usage(body.get("usage")),
        request_id=request_id,
    )


# --- the client ---------------------------------------------------------------------------


class AnthropicClient:
    """Synchronous Messages API client with one wrapper-owned retry loop."""

    def __init__(
        self,
        settings: AnthropicSettings,
        *,
        tracer: Tracer | None = None,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._tracer = tracer
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._clock = clock
        self._server_address = urlsplit(settings.base_url).hostname or ""
        self._sdk = anthropic.Anthropic(
            api_key=settings.api_key.get_secret_value(),  # the only place the key is unwrapped
            base_url=settings.base_url,
            timeout=settings.timeout_seconds,
            max_retries=0,  # this client owns retries; no nested retry policies
            http_client=http_client,
        )

    def complete(self, request: LLMRequest) -> LLMResponse:
        if request.max_output_tokens > self._settings.max_output_tokens_limit:
            raise LLMConfigurationError(
                "max_output_tokens exceeds the configured max_output_tokens_limit"
            )
        params = to_anthropic_params(request)
        span_scope = (
            self._tracer.span(
                f"chat {request.model}",
                SpanKind.LLM,
                input={
                    "model": request.model,
                    "system": request.system,
                    "messages": [m.model_dump(mode="json") for m in request.messages],
                    "tool_names": [t.name for t in request.tools],
                    "max_output_tokens": request.max_output_tokens,
                    "effort": request.effort,
                },
                attributes={
                    attr.GEN_AI_OPERATION_NAME: "chat",
                    attr.GEN_AI_PROVIDER_NAME: PROVIDER,
                    attr.GEN_AI_REQUEST_MODEL: request.model,
                    attr.GEN_AI_REQUEST_MAX_TOKENS: request.max_output_tokens,
                    attr.SERVER_ADDRESS: self._server_address,
                },
            )
            if self._tracer is not None
            else nullcontext()
        )
        with span_scope as span:
            return self._run(params, span)

    def _run(self, params: dict[str, Any], span: Span | None) -> LLMResponse:
        settings = self._settings
        attempts: list[AttemptRecord] = []
        started = time.perf_counter_ns()
        for number in range(1, settings.max_attempts + 1):
            attempt_start = time.perf_counter_ns()
            try:
                raw = self._sdk.messages.with_raw_response.create(**params)
                request_id = _safe_request_id(raw.headers.get("request-id"))
                try:
                    body = json.loads(raw.http_response.text)
                except ValueError:
                    raise LLMResponseError(
                        "malformed provider response: body is not JSON"
                    ) from None
                response = normalize_response(body, request_id=request_id)
            except Exception as exc:
                category, retryable = classify(exc)
                status, request_id, headers = _error_details(exc)
                wait: float | None = None
                decision = "stop"
                if retryable and number < settings.max_attempts:
                    wait = next_delay(
                        number,
                        retry_after_seconds(headers, self._clock()),
                        base_delay=settings.retry_base_delay_seconds,
                        max_delay=settings.retry_max_delay_seconds,
                        max_retry_after=settings.max_retry_after_seconds,
                        rng=self._rng,
                    )
                    decision = "retry" if wait is not None else "stop"
                attempts.append(
                    AttemptRecord(
                        number=number,
                        outcome="error",
                        category=category,
                        status_code=status,
                        request_id=request_id,
                        duration_ms=_ms_since(attempt_start),
                        decision=decision,  # type: ignore[arg-type]
                        wait_ms=None if wait is None or decision == "stop" else wait * 1000,
                        usage_reported=False,
                    )
                )
                _write_attempts(span, attempts)  # evidence stored BEFORE any raise or sleep
                if decision == "stop":
                    raise _safe_error(category, exc, tuple(attempts)) from exc
                assert wait is not None
                self._sleep(wait)
                continue

            attempts.append(
                AttemptRecord(
                    number=number,
                    outcome="response",
                    category=None,
                    status_code=raw.http_response.status_code,
                    request_id=request_id,
                    duration_ms=_ms_since(attempt_start),
                    decision="done",
                    usage_reported=response.usage.input_tokens is not None,
                )
            )
            response = response.model_copy(
                update={
                    "attempts": tuple(attempts),
                    "latency_ms": _ms_since(started),
                    "usage_scope": "single_attempt" if number == 1 else "final_attempt_only",
                }
            )
            _write_attempts(span, attempts, response)
            return response
        raise AssertionError("unreachable: the loop always returns or raises")  # pragma: no cover


# --- helpers ---------------------------------------------------------------------------------


def _ms_since(start_ns: int) -> float:
    return (time.perf_counter_ns() - start_ns) / 1_000_000


def _error_details(exc: Exception) -> tuple[int | None, str | None, Mapping[str, str]]:
    """Status code, request id (from the header only) and headers of a failed attempt."""
    if isinstance(exc, anthropic.APIStatusError):
        headers = exc.response.headers
        return exc.status_code, _safe_request_id(headers.get("request-id")), headers
    return None, None, {}


def _provider_error_type(exc: Exception) -> str | None:
    """The provider's short error type (e.g. "rate_limit_error"); never its message."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        value = body["error"].get("type")
        if isinstance(value, str) and _SAFE_ERROR_TYPE.match(value):
            return value
    return None


def _safe_error(
    category: AttemptCategory, exc: Exception, attempts: tuple[AttemptRecord, ...]
) -> LLMError:
    """Our exception for a failed request: safe facts only, attempts attached."""
    if category == "malformed_response":
        return LLMResponseError(str(exc), attempts=attempts)  # our own safe text
    if category == "unexpected":
        return LLMError(f"unexpected LLM client failure: {type(exc).__name__}", attempts=attempts)
    last = attempts[-1]
    facts = f"category={category} status={last.status_code} request_id={last.request_id}"
    error_type = _provider_error_type(exc)
    if error_type is not None:
        facts += f" provider_error_type={error_type}"
    if category == "rejected":
        return LLMRequestRejected(f"LLM request rejected: {facts}", attempts=attempts)
    # A transient-category failure that was not (or no longer) retried: attempt limit reached,
    # server-requested wait above the cap, or `x-should-retry: false`.
    return LLMRetriesExhausted(
        f"LLM request failed after {len(attempts)} attempt(s): {facts}", attempts=attempts
    )


def _write_attempts(
    span: Span | None, attempts: list[AttemptRecord], response: LLMResponse | None = None
) -> None:
    if span is None:
        return
    records = [a.model_dump(mode="json") for a in attempts]
    if response is None:
        span.output = {"attempts": records}
    else:
        span.output = {
            "content": [b.model_dump(mode="json") for b in response.content],
            "stop_reason": response.stop_reason,
            "attempts": records,
        }
    span.set_attribute("agenttrace.llm.attempt_count", len(attempts))
    span.set_attribute("agenttrace.llm.attempt_categories", [a.category or "ok" for a in attempts])
    # 0 means "no HTTP status" (connection error or timeout).
    span.set_attribute(
        "agenttrace.llm.attempt_status_codes", [a.status_code or 0 for a in attempts]
    )
    span.set_attribute("agenttrace.llm.attempt_durations_ms", [a.duration_ms for a in attempts])
    span.set_attribute("agenttrace.llm.retry_waits_ms", [a.wait_ms or 0.0 for a in attempts])
    span.set_attribute("agenttrace.llm.final_decision", attempts[-1].decision)
    if response is None:
        return
    span.set_attribute(attr.GEN_AI_RESPONSE_ID, response.response_id)
    span.set_attribute(attr.GEN_AI_RESPONSE_MODEL, response.model)
    span.set_attribute(attr.GEN_AI_RESPONSE_FINISH_REASONS, [response.stop_reason])
    span.set_attribute("agenttrace.llm.usage_scope", response.usage_scope or "single_attempt")
    if response.request_id is not None:
        span.set_attribute("agenttrace.llm.request_id", response.request_id)
    usage = response.usage
    for key, value in (
        (attr.GEN_AI_USAGE_INPUT_TOKENS, usage.input_tokens),
        (attr.GEN_AI_USAGE_OUTPUT_TOKENS, usage.output_tokens),
        ("agenttrace.usage.cache_creation_input_tokens", usage.cache_creation_input_tokens),
        ("agenttrace.usage.cache_read_input_tokens", usage.cache_read_input_tokens),
    ):
        if value is not None:  # only what the provider actually reported
            span.set_attribute(key, value)
