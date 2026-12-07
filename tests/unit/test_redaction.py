"""Redaction boundary: guaranteed behavior, best-effort patterns, limits, fail-closed."""

import json

import pytest
from pydantic import SecretStr

from agenttrace import redaction
from agenttrace.redaction import (
    MAX_DEPTH,
    MAX_ITEMS,
    MAX_STRING_CHARS,
    REDACTED,
    REDACTED_ERROR_MESSAGE,
    REDACTED_PATTERN,
    TRUNCATED_DEPTH,
    TRUNCATED_ITEMS,
    SanitizationError,
    sanitize,
    sanitize_trace,
)
from agenttrace.tracing import ExecutionStatus, SpanKind, Tracer

SECRET = "CANARY-known-secret-0123456789"  # deliberately matches no pattern


def dumped(value: object) -> str:
    return json.dumps(value)


# --- guaranteed: known secrets ----------------------------------------------------------------


def test_known_secret_removed_everywhere_including_keys() -> None:
    raw = {
        "a": [{"b": f"prefix {SECRET} suffix"}, SECRET],
        f"key-{SECRET}": "value",
        "attributes": {"note": f"x{SECRET}y"},
    }
    out = sanitize(raw, known_secrets=[SECRET])
    assert SECRET not in dumped(out)
    assert out["a"][0]["b"] == f"prefix {REDACTED} suffix"  # type: ignore[index,call-overload]
    assert f"key-{REDACTED}" in out  # type: ignore[operator]


def test_secretstr_accepted_and_longest_secret_first() -> None:
    long_secret = SECRET + "-EXTENDED"
    out = sanitize({"v": long_secret}, known_secrets=[SecretStr(SECRET), long_secret])
    assert out == {"v": REDACTED}  # not "[REDACTED]-EXTENDED"


def test_short_known_secret_fails_closed() -> None:
    with pytest.raises(SanitizationError):
        sanitize({"v": "x"}, known_secrets=["short"])


# --- guaranteed: denied field names ---------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "X-Api-Key",
        "Authorization",
        "client.secret",
        "Set-Cookie",
        "http.header.authorization",
        "PASSWORD",
        "refresh token",
    ],
)
def test_denied_field_names_after_normalization(key: str) -> None:
    out = sanitize({key: "hunter2-value", "nested": {key: {"deep": "x"}}})
    assert out[key] == REDACTED  # type: ignore[index,call-overload]
    assert out["nested"][key] == REDACTED  # type: ignore[index,call-overload]
    assert "hunter2-value" not in dumped(out)


@pytest.mark.parametrize(
    "key", ["max_tokens", "input_tokens", "gen_ai.usage.output_tokens", "token_count"]
)
def test_similar_but_allowed_names_are_kept(key: str) -> None:
    assert sanitize({key: 12}) == {key: 12}


def test_markers_are_constant_and_do_not_echo_input() -> None:
    out = sanitize({"password": "hunter2-value", "note": f"{SECRET}"}, known_secrets=[SECRET])
    assert out == {"password": REDACTED, "note": REDACTED}


def test_keys_that_collide_after_redaction_are_kept_apart() -> None:
    other = SECRET + "-2"
    out = sanitize({SECRET: 1, other: 2}, known_secrets=[SECRET, other])
    assert out == {REDACTED: 1, f"{REDACTED}#2": 2}


# --- guaranteed: error objects ------------------------------------------------------------------


def test_unsafe_error_message_is_removed_and_type_kept() -> None:
    out = sanitize(
        {"error": {"type": "RuntimeError", "message": "db password=hunter2", "code": SECRET}},
        known_secrets=[SECRET],
    )
    assert out == {
        "error": {"type": "RuntimeError", "message": REDACTED_ERROR_MESSAGE, "code": REDACTED}
    }


@pytest.mark.parametrize(
    "claimed_type",
    [
        "agenttrace.llm.errors.LLMRequestRejected",  # what used to be allowlisted
        "agenttrace.config.LLMConfigurationError",
        "RuntimeError",
        "",
    ],
)
def test_error_message_is_removed_whatever_type_the_payload_claims(claimed_type: str) -> None:
    """An error's type is just a string any untrusted payload can set (spoofing), so no type
    may vouch for its message. Only the type is kept; the message always goes."""
    spoofed = {"error": {"type": claimed_type, "message": f"spoofed message {SECRET} hunter2"}}
    out = sanitize(spoofed, known_secrets=[SECRET])
    assert out == {"error": {"type": claimed_type, "message": REDACTED_ERROR_MESSAGE}}
    assert SECRET not in dumped(out) and "hunter2" not in dumped(out)


def test_spoofed_error_nested_in_tool_output_is_redacted() -> None:
    payload = {"output": {"result": [{"error": {"type": "LLMError", "message": "CANARY-spoof"}}]}}
    assert "CANARY-spoof" not in dumped(sanitize(payload))


def test_sanitize_no_longer_accepts_an_error_type_allowlist() -> None:
    with pytest.raises(TypeError):
        sanitize({}, safe_error_types={"x"})  # type: ignore[call-arg]


def test_error_messages_in_a_real_trace_are_redacted() -> None:
    tracer = Tracer()
    recorded = []
    with pytest.raises(RuntimeError):
        with tracer.trace("t") as trace:
            recorded.append(trace)
            with tracer.span("s", SpanKind.TOOL):
                raise RuntimeError("connection string postgres://u:hunter2@db")
    out = sanitize_trace(recorded[0])
    assert "hunter2" not in dumped(out)
    assert out["error"] == {"type": "RuntimeError", "message": REDACTED_ERROR_MESSAGE}  # type: ignore[index,call-overload]
    assert out["spans"][0]["error"]["message"] == REDACTED_ERROR_MESSAGE  # type: ignore[index,call-overload]
    assert recorded[0].status is ExecutionStatus.ERROR


# --- best effort: patterns -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "key sk-ant-api03-AbCdEf0123456789",
        "Authorization: Bearer abc.DEF-123_456~xyz",
        (
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
        ),
        "aws AKIAIOSFODNN7EXAMPLE here",
        "-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----",
        "mail avery@example.com now",
        "card 4111 1111 1111 1111 ok",
    ],
)
def test_patterns_redact_best_effort(text: str) -> None:
    out = sanitize({"v": text})
    assert REDACTED_PATTERN in out["v"]  # type: ignore[index,call-overload,operator]


def test_luhn_check_keeps_order_numbers() -> None:
    assert sanitize({"v": "order 1234567890123456"}) == {"v": "order 1234567890123456"}


# --- limits, and redaction before truncation ---------------------------------------------------


def test_secret_straddling_the_string_limit_is_fully_removed() -> None:
    text = "A" * (MAX_STRING_CHARS - 5) + SECRET + "B" * 100
    out = sanitize({"v": text}, known_secrets=[SECRET])
    rendered = dumped(out)
    assert SECRET not in rendered and SECRET[:5] not in rendered
    assert out["v"].endswith("...[truncated]")  # type: ignore[index,call-overload,union-attr]


def test_depth_and_item_limits() -> None:
    deep: object = "leaf"
    for _ in range(MAX_DEPTH + 5):
        deep = {"k": deep}
    out = sanitize(
        {
            "deep": deep,
            "items": list(range(MAX_ITEMS + 7)),
            "wide": {f"k{i}": i for i in range(MAX_ITEMS + 3)},
        }
    )
    assert TRUNCATED_DEPTH in dumped(out)
    assert out["items"][-1] == TRUNCATED_ITEMS and len(out["items"]) == MAX_ITEMS + 1  # type: ignore[index,call-overload,arg-type]
    assert out["wide"][TRUNCATED_ITEMS] == 3  # type: ignore[index,call-overload]


def test_non_json_values_become_markers() -> None:
    out = sanitize({"nan": float("nan"), "obj": object(), 1: "int key"})
    assert out == {
        "nan": "[UNSERIALIZABLE]",
        "obj": "[UNSERIALIZABLE]",
        "[UNSERIALIZABLE]": "[UNSERIALIZABLE]",
    }


# --- determinism, originals untouched, fail closed -----------------------------------------------


def test_deterministic_and_originals_unchanged() -> None:
    tracer = Tracer()
    with tracer.trace("t", attributes={"note": SECRET}) as trace:
        with tracer.span("s", SpanKind.LLM, input={"password": "hunter2", "m": SECRET}):
            pass
    before = trace.model_dump()
    first = sanitize_trace(trace, known_secrets=[SECRET])
    second = sanitize_trace(trace, known_secrets=[SECRET])
    assert first == second
    assert trace.model_dump() == before  # raw evidence untouched
    assert SECRET in json.dumps(trace.model_dump(mode="json"))  # raw still has it
    assert SECRET not in dumped(first) and "hunter2" not in dumped(first)


def test_fails_closed_without_returning_data(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(self: object, text: str) -> str:
        raise RuntimeError(f"internal failure while handling {text}")

    monkeypatch.setattr(redaction._Sanitizer, "string", boom)
    with pytest.raises(SanitizationError) as caught:
        sanitize({"v": SECRET}, known_secrets=[SECRET])
    assert str(caught.value) == "sanitization failed"
    assert caught.value.__cause__ is None and caught.value.__suppress_context__
    assert SECRET not in repr(caught.value)
