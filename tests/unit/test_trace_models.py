"""Span/Trace models: validation rules and JSON serialization."""

import json
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from agenttrace.tracing import ErrorInfo, ExecutionStatus, Span, SpanKind, Trace, Tracer
from agenttrace.tracing.attributes import GEN_AI_REQUEST_MODEL, GEN_AI_USAGE_INPUT_TOKENS


def make_span(**overrides: object) -> Span:
    fields: dict[str, object] = {"trace_id": uuid4(), "kind": SpanKind.TOOL, "name": "op"}
    fields.update(overrides)
    return Span(**fields)  # type: ignore[arg-type]


def test_ids_are_unique_uuids() -> None:
    spans = [make_span() for _ in range(1000)]
    traces = [Trace(name="t") for _ in range(1000)]
    assert len({s.span_id for s in spans}) == 1000
    assert len({t.trace_id for t in traces}) == 1000
    assert all(isinstance(s.span_id, UUID) for s in spans)


def test_defaults_describe_a_running_operation() -> None:
    span = make_span()
    assert span.status is ExecutionStatus.RUNNING
    assert span.parent_span_id is None
    assert span.end_time is None and span.duration_ms is None and span.error is None
    assert span.start_time.utcoffset() == timedelta(0)


def test_naive_datetime_rejected() -> None:
    with pytest.raises(ValidationError):
        make_span(start_time=datetime(2026, 1, 1, 12, 0))


def test_non_utc_offset_normalized_to_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    span = make_span(start_time=datetime(2026, 1, 1, 12, 0, tzinfo=ist))
    assert span.start_time.utcoffset() == timedelta(0)
    assert span.start_time == datetime(2026, 1, 1, 6, 30, tzinfo=UTC)


def test_unknown_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        make_span(unexpected="x")
    with pytest.raises(ValidationError):
        Trace(name="t", unexpected="x")  # type: ignore[call-arg]


def test_unknown_kind_and_status_rejected() -> None:
    with pytest.raises(ValidationError):
        make_span(kind="database")
    span = make_span()
    with pytest.raises(ValidationError):
        span.status = "maybe"  # type: ignore[assignment]


def test_negative_duration_rejected() -> None:
    with pytest.raises(ValidationError):
        make_span(duration_ms=-1.0)


def test_non_json_input_and_output_rejected() -> None:
    with pytest.raises(ValidationError):
        make_span(input=object())
    span = make_span()
    span.output = {"ok": [1, 2.5, "x", None, True]}
    with pytest.raises(ValidationError):
        span.output = {"bad": object()}


def test_attributes_must_be_flat_primitives() -> None:
    span = make_span()
    span.set_attribute(GEN_AI_REQUEST_MODEL, "some-model")
    span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, 12)
    span.set_attribute("flags", [True, False])
    assert span.attributes == {
        GEN_AI_REQUEST_MODEL: "some-model",
        GEN_AI_USAGE_INPUT_TOKENS: 12,
        "flags": [True, False],
    }
    with pytest.raises(ValidationError):
        span.set_attribute("nested", {"a": 1})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        span.set_attribute("none", None)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        make_span(attributes={"nested": {"a": 1}})


def test_error_info_type_names() -> None:
    class CustomError(Exception):
        pass

    assert ErrorInfo.from_exception(ValueError("bad")) == ErrorInfo(
        type="ValueError", message="bad"
    )
    custom = ErrorInfo.from_exception(CustomError("x"))
    # Non-builtin exceptions are module-qualified, so same-named errors stay distinguishable.
    assert custom.type == f"{__name__}.test_error_info_type_names.<locals>.CustomError"


def test_error_info_survives_broken_str() -> None:
    class Unprintable(Exception):
        def __str__(self) -> str:
            raise RuntimeError("no")

    info = ErrorInfo.from_exception(Unprintable())
    assert info.message.startswith("<unprintable ")


def _record_sample_trace() -> Trace:
    """A real traced execution with OK and ERROR spans, nesting, and None fields."""
    tracer = Tracer()
    with tracer.trace("roundtrip", attributes={"suite": "unit"}) as trace:
        with tracer.span("agent.run", SpanKind.AGENT, input={"message": "hi"}) as root:
            with tracer.span("chat", SpanKind.LLM, attributes={GEN_AI_REQUEST_MODEL: "m"}) as llm:
                llm.output = {"text": "hello", "tokens": [1, 2]}
            try:
                with tracer.span("execute_tool get_order", SpanKind.TOOL):
                    raise KeyError("order-42")
            except KeyError:
                pass
            root.output = "done"
    return trace


def test_json_round_trip_is_lossless() -> None:
    trace = _record_sample_trace()
    payload = trace.model_dump_json()
    restored = Trace.model_validate_json(payload)
    assert restored == trace
    assert restored.model_dump_json() == payload


def test_json_shape_is_consistent() -> None:
    trace = _record_sample_trace()
    data = json.loads(trace.model_dump_json())

    assert UUID(data["trace_id"]) == trace.trace_id
    assert data["status"] == "ok"
    assert data["start_time"].endswith("Z") and data["end_time"].endswith("Z")

    root, llm, tool = data["spans"]
    assert root["parent_span_id"] is None
    assert UUID(llm["parent_span_id"]) == UUID(root["span_id"])
    assert llm["kind"] == "llm" and llm["status"] == "ok" and llm["error"] is None
    assert tool["status"] == "error"
    assert tool["error"] == {"type": "KeyError", "message": "'order-42'"}
    assert tool["input"] is None and tool["output"] is None
    assert all(isinstance(s["duration_ms"], float) for s in data["spans"])


def test_incomplete_trace_round_trips_with_null_end() -> None:
    tracer = Tracer()
    with tracer.trace("incomplete") as trace:
        tracer.span("never closed", SpanKind.TOOL).__enter__()
    data = json.loads(trace.model_dump_json())
    assert data["status"] == "incomplete"
    (span,) = data["spans"]
    assert span["status"] == "incomplete"
    assert span["end_time"] is None and span["duration_ms"] is None
    assert Trace.model_validate_json(trace.model_dump_json()) == trace
