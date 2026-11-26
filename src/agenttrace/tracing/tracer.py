"""Tracer: records nested spans into the active trace using context variables.

How "active" works
------------------
Two `ContextVar`s hold the active trace and the active (innermost open) span. Entering a
span sets the active span to itself and remembers a *token*; leaving it calls
`reset(token)`, which restores whatever was active before, even when an exception is
propagating. So nesting is never tracked in a shared stack or a global variable.

Each asyncio Task runs in its own copy of the context, taken when the task is created. So:
  * concurrent tasks running separate traces never see each other's trace or spans;
  * tasks created inside a span (e.g. `asyncio.gather`) start with that span as parent,
    and become siblings of each other rather than nesting under one another.

Limitations (documented, not guaranteed)
----------------------------------------
  * Threads: on Python 3.12, `threading.Thread` and `ThreadPoolExecutor.submit` start with
    an empty context, so `span()` there raises `NoActiveTraceError`. `asyncio.to_thread`
    and `contextvars.copy_context().run(...)` do carry the context into the thread.
    Appending spans to one trace from several threads at once is not a tested guarantee.
  * Background tasks inherit the trace and parent span that were active when they were
    created. If that parent has finished, opening a span raises `ParentSpanClosedError`; if
    the trace has finished, `TraceClosedError`.
  * When a trace exits, any span still running is marked `incomplete` (no end time is
    invented) and the trace is `incomplete` unless an exception made it `error`. The
    closed trace is final: if a leaked task later exits an incomplete span, the span record
    is left unchanged (only the context is restored).
  * The active trace is per execution context, not per `Tracer` instance: `Tracer` holds no
    state, and the context variables are module-level (as the Python docs recommend).
"""

import time
from contextvars import ContextVar, Token
from types import TracebackType

from pydantic import JsonValue

from agenttrace.tracing.models import (
    AttributeValue,
    ErrorInfo,
    ExecutionStatus,
    Span,
    SpanKind,
    Trace,
    utc_now,
)

_active_trace: ContextVar[Trace | None] = ContextVar("agenttrace_active_trace", default=None)
_active_span: ContextVar[Span | None] = ContextVar("agenttrace_active_span", default=None)


class NoActiveTraceError(RuntimeError):
    """A span was started outside any trace. Raised instead of dropping the span silently,
    because a lost span is lost evidence."""


class TraceClosedError(RuntimeError):
    """A span was started on a trace that has already ended (e.g. from a leaked task)."""


class ParentSpanClosedError(RuntimeError):
    """A span was started under a parent span that has already finished (e.g. from a
    background task that outlived its parent). Raised rather than re-parenting the span,
    which would misrepresent where it came from."""


def _finish(record: Span | Trace, start_ns: int, exc: BaseException | None) -> None:
    """Stamp end time, monotonic duration, and the outcome on a span or trace."""
    record.end_time = utc_now()
    record.duration_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
    if exc is None:
        record.status = ExecutionStatus.OK
    else:
        record.status = ExecutionStatus.ERROR
        record.error = ErrorInfo.from_exception(exc)


class _TraceScope:
    """Context manager returned by `Tracer.trace()`. Single use."""

    def __init__(self, name: str, attributes: dict[str, AttributeValue] | None) -> None:
        self._name = name
        self._attributes = attributes
        self._trace: Trace | None = None
        self._start_ns = 0
        self._trace_token: Token[Trace | None] | None = None
        self._span_token: Token[Span | None] | None = None

    def __enter__(self) -> Trace:
        if self._trace is not None:
            raise RuntimeError("a trace scope can only be entered once")
        if _active_trace.get() is not None:
            raise RuntimeError("a trace is already active in this context; traces do not nest")
        self._trace = Trace(name=self._name, attributes=dict(self._attributes or {}))
        self._start_ns = time.perf_counter_ns()
        self._trace_token = _active_trace.set(self._trace)
        # A new trace never inherits a stale parent span.
        self._span_token = _active_span.set(None)
        return self._trace

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Returning None (falsy) means the exception, if any, keeps propagating. The `-> None`
        # annotation also tells type checkers this context manager never swallows exceptions.
        assert self._trace is not None
        assert self._trace_token is not None and self._span_token is not None
        try:
            _finish(self._trace, self._start_ns, exc)
            unfinished = [s for s in self._trace.spans if s.status is ExecutionStatus.RUNNING]
            for span in unfinished:
                # Keep the evidence (start time, input, attributes); invent no end time.
                span.status = ExecutionStatus.INCOMPLETE
            if unfinished and self._trace.status is ExecutionStatus.OK:
                self._trace.status = ExecutionStatus.INCOMPLETE
        finally:
            _active_span.reset(self._span_token)
            _active_trace.reset(self._trace_token)


class _SpanScope:
    """Context manager returned by `Tracer.span()`. Single use."""

    def __init__(
        self,
        name: str,
        kind: SpanKind,
        input: JsonValue,
        attributes: dict[str, AttributeValue] | None,
    ) -> None:
        self._name = name
        self._kind = kind
        self._input = input
        self._attributes = attributes
        self._span: Span | None = None
        self._start_ns = 0
        self._token: Token[Span | None] | None = None

    def __enter__(self) -> Span:
        if self._span is not None:
            raise RuntimeError("a span scope can only be entered once")
        trace = _active_trace.get()
        if trace is None:
            raise NoActiveTraceError(
                f"span {self._name!r} started with no active trace; wrap it in tracer.trace()"
            )
        if trace.status is not ExecutionStatus.RUNNING:
            raise TraceClosedError(f"span {self._name!r} started after trace {trace.name!r} ended")
        parent = _active_span.get()
        if parent is not None and parent.status is not ExecutionStatus.RUNNING:
            raise ParentSpanClosedError(
                f"span {self._name!r} started after its parent span {parent.name!r} finished"
            )
        self._span = Span(
            trace_id=trace.trace_id,
            parent_span_id=parent.span_id if parent is not None else None,
            kind=self._kind,
            name=self._name,
            input=self._input,
            attributes=dict(self._attributes or {}),
        )
        # Recorded at start, so a crash mid-span still leaves evidence of the attempt.
        trace.spans.append(self._span)
        self._start_ns = time.perf_counter_ns()
        self._token = _active_span.set(self._span)
        return self._span

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        # Never swallows the exception; see _TraceScope.__exit__.
        assert self._span is not None and self._token is not None
        try:
            # If the trace already closed this span out as INCOMPLETE, the record is final.
            if self._span.status is ExecutionStatus.RUNNING:
                _finish(self._span, self._start_ns, exc)
        finally:
            _active_span.reset(self._token)


class Tracer:
    """Entry point for recording traces. Holds no state; see the module docstring.

    Example:
        tracer = Tracer()
        with tracer.trace("case-1/trial-0") as trace:
            with tracer.span("agent.run", SpanKind.AGENT, input={"message": "hi"}) as span:
                span.output = {"reply": "hello"}
        trace.model_dump_json()
    """

    def trace(
        self, name: str, *, attributes: dict[str, AttributeValue] | None = None
    ) -> _TraceScope:
        """Start a trace for one execution. Must not be called inside another trace."""
        return _TraceScope(name, attributes)

    def span(
        self,
        name: str,
        kind: SpanKind,
        *,
        input: JsonValue = None,
        attributes: dict[str, AttributeValue] | None = None,
    ) -> _SpanScope:
        """Start a span in the active trace, as a child of the active span (if any)."""
        return _SpanScope(name, kind, input, attributes)

    def current_trace(self) -> Trace | None:
        return _active_trace.get()

    def current_span(self) -> Span | None:
        return _active_span.get()
