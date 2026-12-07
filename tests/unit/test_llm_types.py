"""Provider-neutral LLM models: explicit model, role rules, opaque blocks, unknown usage."""

import pytest
from pydantic import ValidationError

from agenttrace.llm import (
    LLMRequest,
    Message,
    ProviderBlock,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)

USER = Message(role="user", content=(TextBlock(text="hi"),))


def request(**overrides: object) -> LLMRequest:
    fields: dict[str, object] = {
        "model": "mock-model",
        "max_output_tokens": 100,
        "messages": (USER,),
    }
    fields.update(overrides)
    return LLMRequest(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "overrides",
    [
        {"model": ""},
        {"model": " mock-model"},
        {"model": "mock model"},
        {"model": "m" * 129},
        {"max_output_tokens": 0},
        {"messages": ()},
        {"effort": "extreme"},
        {"messages": (Message(role="assistant", content=(TextBlock(text="x"),)),)},
    ],
)
def test_invalid_requests_are_rejected_before_any_call(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        request(**overrides)


def test_model_is_required_with_no_default() -> None:
    with pytest.raises(ValidationError):
        LLMRequest(max_output_tokens=10, messages=(USER,))  # type: ignore[call-arg]


def test_blocks_must_fit_the_message_role() -> None:
    call = ToolCallBlock(call_id="toolu_1", name="get_order", arguments={})
    result = ToolResultBlock(call_id="toolu_1", content={"ok": True})
    with pytest.raises(ValidationError):
        Message(role="user", content=(call,))
    with pytest.raises(ValidationError):
        Message(role="assistant", content=(result,))
    assert Message(role="assistant", content=(call,))
    assert Message(role="user", content=(result,))


def test_provider_block_accepts_only_known_opaque_types() -> None:
    raw = {"type": "thinking", "thinking": "", "signature": "sig=="}
    assert ProviderBlock(provider_type="thinking", provider_raw=raw).provider_raw == raw
    with pytest.raises(ValidationError):
        ProviderBlock(provider_type="server_tool_use", provider_raw={"type": "server_tool_use"})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ProviderBlock(provider_type="thinking", provider_raw={"type": "redacted_thinking"})


def test_unknown_usage_is_none_not_zero() -> None:
    assert Usage() == Usage(
        input_tokens=None, output_tokens=None, cache_creation_input_tokens=None,
        cache_read_input_tokens=None,
    )  # fmt: skip


def test_messages_round_trip_through_json() -> None:
    message = Message(
        role="assistant",
        content=(
            ProviderBlock(
                provider_type="thinking", provider_raw={"type": "thinking", "signature": "s"}
            ),
            TextBlock(text="a", provider_raw={"type": "text", "text": "a"}),
            ToolCallBlock(call_id="toolu_1", name="get_order", arguments={"order_id": "O-1"}),
        ),
    )
    assert Message.model_validate_json(message.model_dump_json()) == message
