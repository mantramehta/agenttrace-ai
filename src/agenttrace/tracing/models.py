"""Data models for traces and spans.

These are plain data: they hold no context or clock logic (that lives in `tracer.py`), so
they can be built directly in tests, loaded back from JSON, and consumed by evaluators and
storage without importing the tracer.

A `Trace` is one execution (later: one trial of one test case). It owns its spans in a flat
list ordered by start time; the tree is expressed through `parent_span_id`.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated
from uuid import UUID, uuid4

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    TypeAdapter,
)


class SpanKind(StrEnum):
    """What kind of operation a span records."""

    AGENT = "agent"
    LLM = "llm"
    TOOL = "tool"
    RETRIEVAL = "retrieval"
    JUDGE = "judge"


class ExecutionStatus(StrEnum):
    """Lifecycle of a span or trace.

    `ERROR` means an exception escaped the operation. `INCOMPLETE` means the operation never
    finished before its trace closed: for a span, it has no end time or duration (none is
    invented); for a trace, at least one of its spans is incomplete. Neither is a trial
    verdict: whether the agent misbehaved (`failed`) or the harness broke (`errored`) is
    decided later by the runner, partly from these statuses.
    """

    RUNNING = "running"
    OK = "ok"
    ERROR = "error"
    INCOMPLETE = "incomplete"


def _to_utc(value: datetime) -> datetime:
    return value.astimezone(UTC)


# Timezone-aware datetimes only (naive ones are rejected), normalized to UTC.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(_to_utc)]

# OpenTelemetry-style attribute values: flat primitives or homogeneous-ish lists of them.
# Structured payloads (messages, tool arguments, retrieved chunks) belong in input/output.
Primitive = str | bool | int | float
AttributeValue = Primitive | list[Primitive]
_attribute_value = TypeAdapter(AttributeValue)


def utc_now() -> datetime:
    return datetime.now(UTC)


class ErrorInfo(BaseModel):
    """An exception that escaped a span or trace. No traceback is stored on purpose:
    tracebacks are large, leak file paths, and the type + message is what evaluation needs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str
    message: str

    @classmethod
    def from_exception(cls, exc: BaseException) -> "ErrorInfo":
        exc_type = type(exc)
        module = exc_type.__module__
        name = (
            exc_type.__qualname__ if module == "builtins" else f"{module}.{exc_type.__qualname__}"
        )
        try:
            message = str(exc)
        except Exception:  # a broken __str__ must not replace the original exception
            message = f"<unprintable {name}>"
        return cls(type=name, message=message)


class Span(BaseModel):
    """One operation inside a trace (an agent step, LLM call, tool call, retrieval, judge)."""

    # validate_assignment: `span.output = <non-JSON object>` fails immediately, not at save time.
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    span_id: UUID = Field(default_factory=uuid4)
    trace_id: UUID
    parent_span_id: UUID | None = None
    kind: SpanKind
    name: str
    status: ExecutionStatus = ExecutionStatus.RUNNING
    start_time: UtcDatetime = Field(default_factory=utc_now)
    end_time: UtcDatetime | None = None
    # Measured with a monotonic clock, so it is the trustworthy elapsed time even if the
    # wall clock jumps; start/end timestamps place the span in real time.
    duration_ms: float | None = Field(default=None, ge=0)
    input: JsonValue = None
    output: JsonValue = None
    attributes: dict[str, AttributeValue] = Field(default_factory=dict)
    error: ErrorInfo | None = None

    def set_attribute(self, key: str, value: AttributeValue) -> None:
        """Set one attribute, validating the value (mutating the dict directly would skip it)."""
        self.attributes[key] = _attribute_value.validate_python(value, strict=True)


class Trace(BaseModel):
    """One execution and every span recorded during it."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    trace_id: UUID = Field(default_factory=uuid4)
    name: str
    status: ExecutionStatus = ExecutionStatus.RUNNING
    start_time: UtcDatetime = Field(default_factory=utc_now)
    end_time: UtcDatetime | None = None
    duration_ms: float | None = Field(default=None, ge=0)
    attributes: dict[str, AttributeValue] = Field(default_factory=dict)
    error: ErrorInfo | None = None
    # Ordered by start time, so a parent always appears before its children.
    spans: list[Span] = Field(default_factory=list)
