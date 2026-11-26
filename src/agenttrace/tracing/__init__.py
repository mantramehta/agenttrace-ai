"""Tracing: record what an agent did as a trace of nested spans.

Public API. Typical use:

    from agenttrace.tracing import SpanKind, Tracer

    tracer = Tracer()
    with tracer.trace("case-1/trial-0") as trace:
        with tracer.span("agent.run", SpanKind.AGENT, input={"message": "hi"}) as span:
            span.output = {"reply": "hello"}
"""

from agenttrace.tracing import attributes
from agenttrace.tracing.models import (
    AttributeValue,
    ErrorInfo,
    ExecutionStatus,
    Span,
    SpanKind,
    Trace,
)
from agenttrace.tracing.tracer import (
    NoActiveTraceError,
    ParentSpanClosedError,
    TraceClosedError,
    Tracer,
)

__all__ = [
    "AttributeValue",
    "ErrorInfo",
    "ExecutionStatus",
    "NoActiveTraceError",
    "ParentSpanClosedError",
    "Span",
    "SpanKind",
    "Trace",
    "TraceClosedError",
    "Tracer",
    "attributes",
]
