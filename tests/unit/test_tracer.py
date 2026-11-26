"""Tracer behavior in synchronous code: nesting, context restoration, errors, timing."""

from datetime import timedelta

import pytest

from agenttrace.tracing import (
    ExecutionStatus,
    NoActiveTraceError,
    Span,
    SpanKind,
    Trace,
    Tracer,
)

tracer = Tracer()


def assert_finished(record: Span | Trace) -> None:
    assert record.end_time is not None and record.duration_ms is not None
    assert record.start_time.utcoffset() == timedelta(0)
    assert record.end_time.utcoffset() == timedelta(0)
    assert record.duration_ms >= 0
    assert record.end_time >= record.start_time


def test_root_span_has_no_parent_and_belongs_to_trace() -> None:
    with tracer.trace("t") as trace:
        assert tracer.current_trace() is trace
        with tracer.span("agent.run", SpanKind.AGENT) as root:
            assert tracer.current_span() is root
    assert root.parent_span_id is None
    assert root.trace_id == trace.trace_id
    assert trace.spans == [root]


def test_child_span_links_to_parent() -> None:
    with tracer.trace("t") as trace:
        with tracer.span("agent.run", SpanKind.AGENT) as parent:
            with tracer.span("chat", SpanKind.LLM) as child:
                with tracer.span("grandchild", SpanKind.TOOL) as grandchild:
                    pass
    assert child.parent_span_id == parent.span_id
    assert grandchild.parent_span_id == child.span_id
    assert {s.trace_id for s in trace.spans} == {trace.trace_id}


def test_sibling_spans_share_parent_and_do_not_nest() -> None:
    with tracer.trace("t"):
        with tracer.span("agent.run", SpanKind.AGENT) as parent:
            with tracer.span("first", SpanKind.LLM) as first:
                pass
            with tracer.span("second", SpanKind.TOOL) as second:
                pass
    assert first.parent_span_id == parent.span_id
    assert second.parent_span_id == parent.span_id  # not first.span_id


def test_multiple_root_spans_allowed() -> None:
    with tracer.trace("t") as trace:
        with tracer.span("agent.run", SpanKind.AGENT):
            pass
        with tracer.span("judge", SpanKind.JUDGE):
            pass
    assert [s.parent_span_id for s in trace.spans] == [None, None]


def test_context_restored_after_each_nested_exit() -> None:
    with tracer.trace("t"):
        assert tracer.current_span() is None
        with tracer.span("outer", SpanKind.AGENT) as outer:
            with tracer.span("inner", SpanKind.LLM):
                pass
            assert tracer.current_span() is outer
        assert tracer.current_span() is None
    assert tracer.current_trace() is None
    assert tracer.current_span() is None


def test_spans_recorded_in_start_order_parents_first() -> None:
    with tracer.trace("t") as trace:
        with tracer.span("a", SpanKind.AGENT):
            with tracer.span("a.1", SpanKind.LLM):
                pass
            with tracer.span("a.2", SpanKind.TOOL):
                pass
        with tracer.span("b", SpanKind.JUDGE):
            pass
    assert [s.name for s in trace.spans] == ["a", "a.1", "a.2", "b"]


def test_successful_spans_and_trace_are_ok_with_utc_timing() -> None:
    with tracer.trace("t") as trace:
        with tracer.span("outer", SpanKind.AGENT):
            with tracer.span("inner", SpanKind.LLM):
                pass
    for record in [trace, *trace.spans]:
        assert record.status is ExecutionStatus.OK
        assert record.error is None
        assert_finished(record)


def test_input_and_attributes_recorded() -> None:
    with tracer.trace("t", attributes={"case": "c1"}) as trace:
        with tracer.span("chat", SpanKind.LLM, input={"q": "x"}, attributes={"k": 1}) as span:
            span.output = {"a": "y"}
    assert trace.attributes == {"case": "c1"}
    assert (span.input, span.output, span.attributes) == ({"q": "x"}, {"a": "y"}, {"k": 1})


def test_exception_recorded_on_every_enclosing_span_and_propagated() -> None:
    boom = ValueError("refund amount invalid")
    recorded: list[Trace] = []
    with pytest.raises(ValueError) as caught:
        with tracer.trace("t") as trace:
            recorded.append(trace)
            with tracer.span("outer", SpanKind.AGENT):
                with tracer.span("inner", SpanKind.TOOL):
                    raise boom
    assert caught.value is boom  # the original object, not a wrapper or copy
    # Read results back from the trace, the same way evaluation will consume them.
    (trace,) = recorded
    outer, inner = trace.spans
    for record in (inner, outer, trace):
        assert record.status is ExecutionStatus.ERROR
        assert record.error is not None
        assert record.error.type == "ValueError"
        assert record.error.message == "refund amount invalid"
        assert_finished(record)


def test_context_restored_after_exception() -> None:
    with tracer.trace("t"):
        with tracer.span("outer", SpanKind.AGENT) as outer:
            with pytest.raises(RuntimeError):
                with tracer.span("inner", SpanKind.TOOL):
                    raise RuntimeError("x")
            assert tracer.current_span() is outer
            with tracer.span("after", SpanKind.LLM) as after:
                pass
    assert after.parent_span_id == outer.span_id
    assert tracer.current_trace() is None and tracer.current_span() is None


def test_parent_that_handles_child_error_stays_ok() -> None:
    with tracer.trace("t") as trace:
        with tracer.span("outer", SpanKind.AGENT):
            try:
                with tracer.span("inner", SpanKind.TOOL):
                    raise KeyError("missing")
            except KeyError:
                pass
    outer, inner = trace.spans
    assert inner.status is ExecutionStatus.ERROR
    assert outer.status is ExecutionStatus.OK and outer.error is None
    assert trace.status is ExecutionStatus.OK


def test_base_exceptions_are_recorded_and_propagated() -> None:
    recorded: list[Trace] = []
    with pytest.raises(KeyboardInterrupt):
        with tracer.trace("t") as trace:
            recorded.append(trace)
            with tracer.span("s", SpanKind.AGENT):
                raise KeyboardInterrupt
    (trace,) = recorded
    (span,) = trace.spans
    assert span.status is ExecutionStatus.ERROR
    assert span.error is not None and span.error.type == "KeyboardInterrupt"
    assert trace.status is ExecutionStatus.ERROR
    assert tracer.current_trace() is None


def test_span_without_trace_raises() -> None:
    with pytest.raises(NoActiveTraceError):
        with tracer.span("orphan", SpanKind.TOOL):
            pass
    assert tracer.current_span() is None


def test_nested_trace_rejected_and_outer_trace_unaffected() -> None:
    with tracer.trace("outer") as trace:
        with pytest.raises(RuntimeError, match="already active"):
            with tracer.trace("inner"):
                pass
        assert tracer.current_trace() is trace
    assert trace.status is ExecutionStatus.OK


def test_scopes_are_single_use() -> None:
    scope = tracer.trace("t")
    with scope:
        pass
    with pytest.raises(RuntimeError, match="only be entered once"):
        with scope:
            pass


def test_unfinished_span_makes_trace_incomplete_without_fabricated_end() -> None:
    with tracer.trace("t") as trace:
        with tracer.span("finished", SpanKind.LLM) as finished:
            pass
        tracer.span("never closed", SpanKind.TOOL, input={"order": "A1"}).__enter__()
    _, unfinished = trace.spans
    assert unfinished.status is ExecutionStatus.INCOMPLETE
    # Evidence preserved; no completion invented.
    assert unfinished.input == {"order": "A1"}
    assert unfinished.start_time is not None
    assert unfinished.end_time is None and unfinished.duration_ms is None
    assert unfinished.error is None
    # The trace itself really did end, so it has real timing, but it is not OK.
    assert trace.status is ExecutionStatus.INCOMPLETE
    assert trace.error is None
    assert_finished(trace)
    # Spans that did finish keep their real outcome.
    assert finished.status is ExecutionStatus.OK
    # The trace exit still restored a clean context.
    assert tracer.current_trace() is None and tracer.current_span() is None


def test_trace_error_takes_precedence_over_incomplete() -> None:
    recorded: list[Trace] = []
    with pytest.raises(ValueError):
        with tracer.trace("t") as trace:
            recorded.append(trace)
            tracer.span("never closed", SpanKind.TOOL).__enter__()
            raise ValueError("harness broke")
    (trace,) = recorded
    (span,) = trace.spans
    assert span.status is ExecutionStatus.INCOMPLETE and span.end_time is None
    # status ERROR always comes with error info; the open span is still visible as incomplete.
    assert trace.status is ExecutionStatus.ERROR
    assert trace.error is not None and trace.error.message == "harness broke"


def test_incomplete_span_record_is_final_after_trace_closes() -> None:
    with tracer.trace("t") as trace:
        scope = tracer.span("late", SpanKind.TOOL)
        span = scope.__enter__()
    assert span.status is ExecutionStatus.INCOMPLETE
    scope.__exit__(None, None, None)  # e.g. a leaked task finishing after the trace closed
    assert span.status is ExecutionStatus.INCOMPLETE
    assert span.end_time is None and span.duration_ms is None
    assert trace.status is ExecutionStatus.INCOMPLETE


def test_trace_ids_differ_between_traces() -> None:
    with tracer.trace("a") as a:
        pass
    with tracer.trace("b") as b:
        pass
    assert a.trace_id != b.trace_id
