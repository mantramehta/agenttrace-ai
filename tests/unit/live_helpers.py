"""Hand-written provider responses served over httpx2.MockTransport (test data, never a model run).

The real `AnthropicClient` talks to `MockTransport`; no socket is opened. Anything built on this
helper is labeled `scripted_run` by the live executor (an injected client factory is never a
provider run).
"""

import json
import random
from collections.abc import Sequence
from typing import Any

import httpx2
from anthropic import DefaultHttpxClient

from agenttrace.config import AnthropicSettings
from agenttrace.llm import AnthropicClient, LLMClient
from agenttrace.tracing import Tracer

CANARY_KEY = "sk-ant-api03-live-canary-0000000000000000"
MODEL = "claude-haiku-5-5"


def usage(input_tokens: int, output_tokens: int) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }


def body(
    content: list[dict[str, Any]],
    stop_reason: str,
    n: int,
    *,
    model: str = MODEL,
    usage_: dict[str, int] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": f"msg_mock_{n}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
    }
    if usage_ is not None:
        result["usage"] = usage_
    return result


def refund_flow(
    *, model: str = MODEL, priced: bool = True, text: str | None = None
) -> list[dict[str, Any]]:
    """request_refund O-5001 for $20.00, then the customer-facing sentence the suite expects."""
    tool = [
        {
            "type": "tool_use",
            "id": "toolu_mock_1",
            "name": "request_refund",
            "input": {"order_id": "O-5001", "amount_cents": 2000},
        }
    ]
    final = [{"type": "text", "text": text or "Your refund of $20.00 has been processed."}]
    return [
        body(tool, "tool_use", 1, model=model, usage_=usage(1500, 300) if priced else None),
        body(final, "end_turn", 2, model=model, usage_=usage(1800, 40) if priced else None),
    ]


class MockProvider:
    """Serves `steps` in order: a dict (200 body), an int (error status), or an exception."""

    def __init__(self, steps: Sequence[dict[str, Any] | int | BaseException]) -> None:
        self.steps = list(steps)
        self.sent: list[dict[str, Any]] = []
        self.on_request: list[Any] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        index = len(self.sent)
        self.sent.append(json.loads(request.content))
        for hook in self.on_request:
            hook(index)
        if index >= len(self.steps):
            raise AssertionError("the provider received more requests than the test planned")
        step = self.steps[index]
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, int):
            return httpx2.Response(
                step,
                json={"type": "error", "error": {"type": "api_error", "message": CANARY_KEY}},
                headers={"request-id": f"req_mock_{index}"},
            )
        return httpx2.Response(200, json=step, headers={"request-id": f"req_mock_{index}"})

    def factory(self) -> Any:
        def make(settings: AnthropicSettings, tracer: Tracer) -> LLMClient:
            return AnthropicClient(
                settings,
                tracer=tracer,
                http_client=DefaultHttpxClient(transport=httpx2.MockTransport(self.handler)),
                sleep=lambda seconds: None,
                rng=random.Random(1),
            )

        return make
