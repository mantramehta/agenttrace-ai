"""Tracer behavior under asyncio concurrency, plus the documented thread limitation.

Async tests run via `asyncio.run()` so no pytest plugin is needed. Interleaving is forced
with `asyncio.Event`, not timing, so the tests are deterministic.
"""

import asyncio
import threading

import pytest

from agenttrace.tracing import (
    ExecutionStatus,
    NoActiveTraceError,
    ParentSpanClosedError,
    Span,
    SpanKind,
    Trace,
    TraceClosedError,
    Tracer,
)

tracer = Tracer()


def test_concurrent_executions_keep_separate_traces_and_parents() -> None:
    async def execution(name: str, mine: asyncio.Event, theirs: asyncio.Event) -> Trace:
        with tracer.trace(name) as trace:
            with tracer.span(f"{name}.outer", SpanKind.AGENT) as outer:
                mine.set()
                await theirs.wait()  # the other execution is now inside its own span
                assert tracer.current_trace() is trace
                assert tracer.current_span() is outer
                with tracer.span(f"{name}.inner", SpanKind.LLM) as inner:
                    await asyncio.sleep(0)  # yield while inner is open
                    assert tracer.current_span() is inner
                    assert inner.parent_span_id == outer.span_id
                assert tracer.current_span() is outer
        return trace

    async def main() -> tuple[Trace, Trace]:
        a_ready, b_ready = asyncio.Event(), asyncio.Event()
        return await asyncio.gather(
            execution("a", a_ready, b_ready), execution("b", b_ready, a_ready)
        )

    a, b = asyncio.run(main())
    assert a.trace_id != b.trace_id
    for trace, name in ((a, "a"), (b, "b")):
        assert [s.name for s in trace.spans] == [f"{name}.outer", f"{name}.inner"]
        assert {s.trace_id for s in trace.spans} == {trace.trace_id}
        outer, inner = trace.spans
        assert outer.parent_span_id is None
        assert inner.parent_span_id == outer.span_id
        assert trace.status is ExecutionStatus.OK


def test_tasks_gathered_inside_a_span_become_siblings() -> None:
    async def tool_call(i: int, started: asyncio.Event, other: asyncio.Event) -> Span:
        with tracer.span(f"execute_tool t{i}", SpanKind.TOOL) as span:
            started.set()
            await other.wait()  # both tool spans are open at the same time
            assert tracer.current_span() is span
        return span

    async def main() -> tuple[Trace, Span, Span, Span]:
        with tracer.trace("t") as trace:
            with tracer.span("agent.run", SpanKind.AGENT) as outer:
                e1, e2 = asyncio.Event(), asyncio.Event()
                s1, s2 = await asyncio.gather(tool_call(1, e1, e2), tool_call(2, e2, e1))
                assert tracer.current_span() is outer
            assert tracer.current_span() is None
        return trace, outer, s1, s2

    trace, outer, s1, s2 = asyncio.run(main())
    # With a shared global "current span", t2 would wrongly become a child of t1.
    assert s1.parent_span_id == outer.span_id
    assert s2.parent_span_id == outer.span_id
    assert len(trace.spans) == 3


def test_cancelled_task_marks_span_error_and_propagates() -> None:
    async def main() -> Trace:
        entered = asyncio.Event()

        async def slow() -> None:
            with tracer.trace("t") as trace:
                holder.append(trace)
                with tracer.span("llm", SpanKind.LLM):
                    entered.set()
                    await asyncio.Event().wait()  # never completes

        holder: list[Trace] = []
        task = asyncio.create_task(slow())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return holder[0]

    trace = asyncio.run(main())
    (span,) = trace.spans
    assert span.status is ExecutionStatus.ERROR
    assert span.error is not None and span.error.type == "asyncio.exceptions.CancelledError"
    assert trace.status is ExecutionStatus.ERROR


def test_background_task_outliving_trace_cannot_add_spans() -> None:
    async def main() -> tuple[Trace, asyncio.Task[None]]:
        release = asyncio.Event()

        async def late() -> None:
            await release.wait()
            with tracer.span("late", SpanKind.TOOL):
                pass

        with tracer.trace("t") as trace:
            task = asyncio.create_task(late())  # inherits the trace in its context copy
        release.set()
        with pytest.raises(TraceClosedError):
            await task
        return trace, task

    trace, _ = asyncio.run(main())
    assert trace.spans == []


def test_background_task_cannot_attach_child_to_finished_parent() -> None:
    async def main() -> tuple[Trace, Span]:
        release = asyncio.Event()

        async def late_child() -> None:
            await release.wait()  # runs only after the parent span has finished
            with tracer.span("late child", SpanKind.TOOL):
                pass

        with tracer.trace("t") as trace:
            with tracer.span("parent", SpanKind.AGENT) as parent:
                task = asyncio.create_task(late_child())  # inherits `parent` as active span
            # Parent is finished; the trace is still open.
            assert parent.status is ExecutionStatus.OK
            assert trace.status is ExecutionStatus.RUNNING
            release.set()
            with pytest.raises(ParentSpanClosedError):
                await task
            # The failed attempt did not disturb this task's context.
            assert tracer.current_span() is None
            assert tracer.current_trace() is trace
        return trace, parent

    trace, parent = asyncio.run(main())
    assert trace.spans == [parent]  # nothing attached to the finished parent
    assert trace.status is ExecutionStatus.OK


def test_plain_thread_does_not_inherit_trace() -> None:
    """Documented limitation (Python 3.12): new threads start with an empty context."""
    seen: dict[str, object] = {}

    def worker() -> None:
        seen["trace"] = tracer.current_trace()
        try:
            with tracer.span("in thread", SpanKind.TOOL):
                pass
        except NoActiveTraceError as exc:
            seen["error"] = exc

    with tracer.trace("t") as trace:
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
    assert seen["trace"] is None
    assert isinstance(seen["error"], NoActiveTraceError)
    assert trace.spans == []


def test_asyncio_to_thread_carries_context() -> None:
    def blocking_work() -> Span:
        with tracer.span("blocking", SpanKind.TOOL) as span:
            return span

    async def main() -> tuple[Trace, Span, Span]:
        with tracer.trace("t") as trace:
            with tracer.span("agent.run", SpanKind.AGENT) as outer:
                inner = await asyncio.to_thread(blocking_work)
        return trace, outer, inner

    trace, outer, inner = asyncio.run(main())
    assert inner.parent_span_id == outer.span_id
    assert inner.trace_id == trace.trace_id
