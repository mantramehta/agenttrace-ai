"""Test-only scripted LLM client. Never used outside tests; never presented as a model run.

Responses are hand-built `LLMResponse` objects with obviously fake ids and model name. The fake
makes no network calls, needs no credentials, and creates no spans (so traces from fake runs
contain no LLM spans: no provider evidence is fabricated).
"""

import itertools

from agenttrace.llm import (
    LLMRequest,
    LLMResponse,
    ProviderBlock,
    TextBlock,
    ToolCallBlock,
    Usage,
)
from agenttrace.llm.types import ContentBlock, JsonObject

FAKE_MODEL = "fake-model-not-a-provider"
_ids = itertools.count(1)


class FakeLLMClient:
    """Returns scripted responses (or raises scripted exceptions) in order."""

    def __init__(self, *script: LLMResponse | Exception) -> None:
        self._script = list(script)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request.model_copy(deep=True))  # independent snapshot
        if not self._script:
            raise AssertionError("FakeLLMClient: unexpected extra LLM call")
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def assert_exhausted(self) -> None:
        assert not self._script, f"FakeLLMClient: {len(self._script)} scripted step(s) unused"


def text(value: str) -> TextBlock:
    raw: JsonObject = {"type": "text", "text": value}
    return TextBlock(text=value, provider_raw=raw)


def call(call_id: str, name: str, arguments: JsonObject) -> ToolCallBlock:
    raw: JsonObject = {"type": "tool_use", "id": call_id, "name": name, "input": arguments}
    return ToolCallBlock(call_id=call_id, name=name, arguments=arguments, provider_raw=raw)


def thinking(signature: str = "fake-signature==") -> ProviderBlock:
    raw: JsonObject = {"type": "thinking", "thinking": "", "signature": signature}
    return ProviderBlock(provider_type="thinking", provider_raw=raw)


def fake_response(
    *blocks: ContentBlock,
    stop_reason: str = "end_turn",
    stop_details: JsonObject | None = None,
) -> LLMResponse:
    return LLMResponse(
        response_id=f"fake-msg-{next(_ids)}",
        model=FAKE_MODEL,
        content=blocks,
        stop_reason=stop_reason,
        stop_details=stop_details,
        usage=Usage(),  # unknown: a fake reports no usage
    )
