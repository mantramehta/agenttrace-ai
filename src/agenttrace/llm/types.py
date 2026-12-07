"""Provider-neutral LLM request/response models.

Content blocks keep their order. Blocks that came from the provider keep the exact provider
dict in `provider_raw`, and replay sends that dict back unchanged (required for opaque blocks
such as `thinking`, whose signature must not be altered).

Nothing here is invented: a missing request id or usage field stays `None` (never 0).
"""

from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

JsonObject = dict[str, JsonValue]
Effort = Literal["low", "medium", "high", "xhigh", "max"]
AttemptCategory = Literal[
    "rate_limited",
    "overloaded_or_server_error",
    "timeout",
    "connection",
    "rejected",
    "malformed_response",
    "unexpected",
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# --- content blocks ------------------------------------------------------------------------


class TextBlock(_Frozen):
    type: Literal["text"] = "text"
    text: str
    provider_raw: JsonObject | None = None  # exact provider block, if it came from a response


class ToolCallBlock(_Frozen):
    type: Literal["tool_call"] = "tool_call"
    call_id: str = Field(min_length=1)  # provider-issued id (tool_use id)
    name: str = Field(min_length=1)
    arguments: JsonObject  # structure only; schema validation is the tools layer's job (M1.3)
    provider_raw: JsonObject | None = None


class ToolResultBlock(_Frozen):
    type: Literal["tool_result"] = "tool_result"
    call_id: str = Field(min_length=1)
    content: JsonValue
    is_error: bool = False


class ProviderBlock(_Frozen):
    """An opaque provider block (e.g. thinking), kept only so it can be replayed unchanged."""

    type: Literal["provider"] = "provider"
    provider_type: Literal["thinking", "redacted_thinking"]
    provider_raw: JsonObject

    @model_validator(mode="after")
    def _raw_matches_type(self) -> Self:
        if self.provider_raw.get("type") != self.provider_type:
            raise ValueError("provider_raw type does not match provider_type")
        return self


ContentBlock = Annotated[
    TextBlock | ToolCallBlock | ToolResultBlock | ProviderBlock, Field(discriminator="type")
]

_ALLOWED_BLOCKS: dict[str, tuple[type[BaseModel], ...]] = {
    "user": (TextBlock, ToolResultBlock),
    "assistant": (TextBlock, ToolCallBlock, ProviderBlock),
}


class Message(_Frozen):
    role: Literal["user", "assistant"]
    content: tuple[ContentBlock, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _blocks_fit_role(self) -> Self:
        allowed = _ALLOWED_BLOCKS[self.role]
        if not all(isinstance(block, allowed) for block in self.content):
            raise ValueError(f"block type not allowed in a {self.role} message")
        return self


# --- request ---------------------------------------------------------------------------------


class ToolDefinition(_Frozen):
    """Same shape as `shopdesk.tools.tool_definitions()` entries."""

    name: str = Field(min_length=1)
    description: str
    input_schema: JsonObject


class LLMRequest(_Frozen):
    model: str = Field(min_length=1, max_length=128)  # explicit; no default model anywhere
    max_output_tokens: int = Field(ge=1)
    messages: tuple[Message, ...] = Field(min_length=1)
    system: str | None = None
    tools: tuple[ToolDefinition, ...] = ()
    effort: Effort | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if any(ch.isspace() for ch in self.model):
            raise ValueError("model must not contain whitespace")
        if self.messages[0].role != "user":
            raise ValueError("the first message must be a user message")
        return self


# --- response --------------------------------------------------------------------------------


class Usage(_Frozen):
    """Token usage as reported by the provider. `None` means "not reported", never 0."""

    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cache_creation_input_tokens: int | None = Field(default=None, ge=0)
    cache_read_input_tokens: int | None = Field(default=None, ge=0)


class AttemptRecord(_Frozen):
    """One HTTP attempt inside a logical LLM request."""

    number: int = Field(ge=1)
    outcome: Literal["response", "error"]
    category: AttemptCategory | None  # None for a successful attempt
    status_code: int | None  # None when there was no HTTP response (connection/timeout)
    request_id: str | None  # from the provider's response header only
    duration_ms: float = Field(ge=0)  # measured with a monotonic clock
    decision: Literal["done", "retry", "stop"]
    wait_ms: float | None = Field(default=None, ge=0)  # wait before the next attempt
    usage_reported: bool


class LLMResponse(_Frozen):
    response_id: str = Field(min_length=1)  # provider-issued
    model: str = Field(min_length=1)  # the model the provider says answered
    content: tuple[ContentBlock, ...]  # provider order preserved
    stop_reason: str = Field(min_length=1)  # kept exactly as received
    stop_details: JsonObject | None = None
    usage: Usage
    request_id: str | None = None
    # Set by the client after its retry loop (None on a bare `normalize_response` result).
    attempts: tuple[AttemptRecord, ...] = ()
    latency_ms: float | None = Field(default=None, ge=0)
    # "final_attempt_only": earlier attempts failed; their usage (and billing) is unknown.
    usage_scope: Literal["single_attempt", "final_attempt_only"] | None = None

    @property
    def text(self) -> str:
        return "".join(b.text for b in self.content if isinstance(b, TextBlock))

    @property
    def tool_calls(self) -> tuple[ToolCallBlock, ...]:
        return tuple(b for b in self.content if isinstance(b, ToolCallBlock))

    def as_assistant_message(self) -> Message:
        """The response as the next turn's assistant message, every block kept as received."""
        return Message(role="assistant", content=self.content)


class LLMClient(Protocol):
    def complete(self, request: LLMRequest) -> LLMResponse: ...
