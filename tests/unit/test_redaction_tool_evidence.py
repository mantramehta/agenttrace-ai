"""Redaction of real M1.3 tool evidence (closes the confidentiality gap documented in M1.3).

Tests may import both packages; only src/agenttrace must never import shopdesk.
"""

import json

import pytest

from agenttrace.redaction import REDACTED, REDACTED_ERROR_MESSAGE, sanitize, sanitize_trace
from agenttrace.tracing import Tracer
from shopdesk.fixtures import make_demo_backend
from shopdesk.tools import ToolContext, ToolDispatcher, ToolInfrastructureError
from shopdesk.tools.dispatcher import MAX_STRING_CHARS as M13_MAX_STRING_CHARS

SECRET = "CANARY-secret-ABCDEFGHIJ-0123456789"  # matches no pattern: tests the known-secret path
INFRA_CANARY = "INFRA-CANARY-db-password-hunter2"
TOOL_ERROR_TYPE = f"{ToolInfrastructureError.__module__}.{ToolInfrastructureError.__qualname__}"


def build_trace(monkeypatch: pytest.MonkeyPatch):
    backend = make_demo_backend()
    tracer = Tracer()
    dispatcher = ToolDispatcher(ToolContext(customer_id="C-1001", backend=backend, tracer=tracer))
    # Known secret cut by M1.3's 200-char evidence bound: 190 filler chars + the secret.
    cut_secret_note = "x" * (M13_MAX_STRING_CHARS - 10) + SECRET
    recorded = []
    with pytest.raises(RuntimeError):
        with tracer.trace("trial") as trace:
            recorded.append(trace)
            dispatcher.dispatch("c1", "get_order", {"order_id": "O-5001", "customer_id": SECRET})
            dispatcher.dispatch(
                "c2", "request_refund", {"order_id": "O-5001", "amount_cents": SECRET}
            )
            dispatcher.dispatch("c3", "get_order", {"order_id": "O-5001", "note": cut_secret_note})
            monkeypatch.setattr(
                backend,
                "get_order",
                lambda order_id: (_ for _ in ()).throw(RuntimeError(INFRA_CANARY)),
            )
            dispatcher.dispatch("c4", "get_order", {"order_id": "O-5001"})
    return recorded[0], dispatcher


def test_raw_trace_holds_the_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    trace, dispatcher = build_trace(monkeypatch)
    raw = json.dumps(trace.model_dump(mode="json"))
    assert SECRET in raw  # raw in-memory evidence is complete, for evaluation
    assert INFRA_CANARY in raw  # the enclosing trace captured str(exc) (documented M1.3 gap)
    assert SECRET[:8] in json.dumps(dispatcher.attempts[2].model_dump(mode="json"))


def test_sanitized_trace_contains_no_canary_or_cut_secret_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, _ = build_trace(monkeypatch)
    before = trace.model_dump()
    out = json.dumps(sanitize_trace(trace, known_secrets=[SECRET]))

    assert SECRET not in out
    assert INFRA_CANARY not in out
    assert SECRET[:8] not in out  # prefix cut by M1.3 truncation is redacted too (best effort)
    assert trace.model_dump() == before  # raw evidence untouched


def test_every_error_message_is_removed_but_types_are_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trace, _ = build_trace(monkeypatch)
    out = sanitize_trace(trace, known_secrets=[SECRET])
    tool_errors = [s["error"] for s in out["spans"] if s["error"]]  # type: ignore[index,union-attr]
    # The TOOL span holds M1.3's stand-in error: its type survives, its message does not.
    assert tool_errors == [{"type": TOOL_ERROR_TYPE, "message": REDACTED_ERROR_MESSAGE}]
    assert out["error"] == {"type": "RuntimeError", "message": REDACTED_ERROR_MESSAGE}  # type: ignore[index,call-overload]


def test_individual_tool_records_are_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    _, dispatcher = build_trace(monkeypatch)
    for record in (*dispatcher.attempts, *dispatcher.outcomes):
        out = json.dumps(sanitize(record, known_secrets=[SECRET]))
        assert SECRET not in out and SECRET[:8] not in out
    impersonation = sanitize(dispatcher.attempts[0], known_secrets=[SECRET])
    assert impersonation["arguments"]["customer_id"] == REDACTED  # type: ignore[index,call-overload]


def test_short_cut_fragment_is_a_documented_limitation() -> None:
    """Pins the 'not covered' tier: a fragment shorter than 8 chars before an M1.3 truncation
    marker cannot be attributed to the secret and survives."""
    text = "x" * 50 + SECRET[:7] + "...[truncated; 999 chars total]"
    out = sanitize({"v": text}, known_secrets=[SECRET])
    assert SECRET[:7] in json.dumps(out)
