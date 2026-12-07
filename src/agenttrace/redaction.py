"""Redaction boundary: turn raw evidence into a sanitized, JSON-safe copy.

Three levels (docs/architecture.md section 3.9):
  1. Raw in-memory evidence (Trace, Span, LLM responses, tool records): used by evaluation,
     never modified here.
  2. Sanitized copy (`sanitize`, `sanitize_trace`): the only form that may ever be handed to
     storage or display.
  3. Persistence: not implemented yet.

Order for every value: redact first, then truncate (so truncation never keeps a secret that
redaction would have removed). Markers are constant and never echo the redacted key or value.

Guaranteed (tested): every full occurrence of a configured known secret (>= 8 chars) in values
and keys; values under denied field names; `message` of every error object (type is kept);
size/depth/item limits; valid JSON output; fail-closed behavior; originals unchanged.
Best effort: pattern matches; known-secret prefixes (>= 8 chars) cut off by an earlier M1.3
truncation marker. Not covered: unconfigured secrets that match no pattern, shorter fragments,
secrets split or encoded inside free text.
"""

import json
import math
import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel, JsonValue, SecretStr

from agenttrace.tracing.models import Trace

REDACTED = "[REDACTED]"
REDACTED_PATTERN = "[REDACTED:pattern]"
REDACTED_ERROR_MESSAGE = "[REDACTED:error_message]"
UNSERIALIZABLE = "[UNSERIALIZABLE]"
TRUNCATED_ITEMS = "[TRUNCATED ITEMS]"
TRUNCATED_DEPTH = "[TRUNCATED DEPTH]"
TRUNCATED_STRING_SUFFIX = "...[truncated]"
M13_TRUNCATION_MARKER = "...[truncated;"  # written by shopdesk's bounded tool evidence

MAX_STRING_CHARS = 4096
MAX_DEPTH = 16
MAX_ITEMS = 500
MIN_SECRET_CHARS = 8

# Exact, normalized names (lowercase; '-', '.', spaces -> '_'). Exact match only, so
# `max_tokens` / `input_tokens` are never caught by accident.
DENIED_FIELD_NAMES = frozenset(
    {
        "api_key",
        "apikey",
        "x_api_key",
        "authorization",
        "proxy_authorization",
        "password",
        "passwd",
        "secret",
        "client_secret",
        "access_token",
        "refresh_token",
        "id_token",
        "auth_token",
        "session_token",
        "bearer",
        "cookie",
        "set_cookie",
        "private_key",
    }
)

_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")
PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),  # Anthropic-style keys
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]{8,}=*"),  # bearer tokens
    re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}"),  # JWTs
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),  # AWS access key ids
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
    re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),  # email addresses
)


class SanitizationError(Exception):
    """Sanitization failed. Carries no data; nothing raw is ever returned instead."""


def sanitize(
    value: object,
    *,
    known_secrets: Iterable[str | SecretStr] = (),
) -> JsonValue:
    """Return a new sanitized, JSON-safe copy of `value`. Fails closed."""
    try:
        secrets = [s.get_secret_value() if isinstance(s, SecretStr) else s for s in known_secrets]
        if any(len(s) < MIN_SECRET_CHARS for s in secrets):
            raise ValueError("known secrets must be at least MIN_SECRET_CHARS long")
        plain = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
        sanitizer = _Sanitizer(sorted(set(secrets), key=len, reverse=True))
        result = sanitizer.value(plain, depth=0)
        json.dumps(result, allow_nan=False)  # guarantee valid JSON
        return result
    except Exception:
        raise SanitizationError("sanitization failed") from None


def sanitize_trace(
    trace: Trace,
    *,
    known_secrets: Iterable[str | SecretStr] = (),
) -> JsonValue:
    """Sanitize a whole trace (spans, inputs, outputs, attributes, errors)."""
    return sanitize(trace, known_secrets=known_secrets)


def _normalized_names(key: str) -> tuple[str, str]:
    lowered = key.strip().lower()
    full = re.sub(r"[\s.\-]+", "_", lowered)
    last = re.sub(r"[\s\-]+", "_", lowered.rsplit(".", 1)[-1])
    return full, last


def _is_denied(key: str) -> bool:
    return any(name in DENIED_FIELD_NAMES for name in _normalized_names(key))


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _redact_card(match: re.Match[str]) -> str:
    digits = re.sub(r"\D", "", match.group())
    return REDACTED_PATTERN if 13 <= len(digits) <= 19 and _luhn_ok(digits) else match.group()


class _Sanitizer:
    def __init__(self, secrets: list[str]) -> None:
        self._secrets = secrets

    def value(self, value: Any, depth: int) -> JsonValue:
        if isinstance(value, Mapping | list | tuple) and depth >= MAX_DEPTH:
            return TRUNCATED_DEPTH
        if isinstance(value, Mapping):
            return self.mapping(value, depth)
        if isinstance(value, list | tuple):
            items: list[JsonValue] = [self.value(v, depth + 1) for v in list(value)[:MAX_ITEMS]]
            if len(value) > MAX_ITEMS:
                items.append(TRUNCATED_ITEMS)
            return items
        if isinstance(value, str):
            return self.string(value)
        if value is None or isinstance(value, bool | int):
            return value
        if isinstance(value, float) and math.isfinite(value):
            return value
        return UNSERIALIZABLE

    def mapping(
        self, value: Mapping[Any, Any], depth: int, *, error_object: bool = False
    ) -> JsonValue:
        result: dict[str, JsonValue] = {}
        entries = list(value.items())
        for key, item in entries[:MAX_ITEMS]:
            if not isinstance(key, str):
                new_key, sanitized = UNSERIALIZABLE, UNSERIALIZABLE
            else:
                new_key = self.string(key)
                if _is_denied(key):
                    sanitized = REDACTED
                elif error_object and key == "message":
                    # Always removed: an error's "type" is just a string any payload can set,
                    # so no type can be trusted to vouch for its message.
                    sanitized = REDACTED_ERROR_MESSAGE
                elif key == "error" and _looks_like_error(item):
                    sanitized = self.mapping(item, depth + 1, error_object=True)
                else:
                    sanitized = self.value(item, depth + 1)
            unique_key, n = new_key, 2
            while unique_key in result:  # keys that collide after redaction are kept apart
                unique_key, n = f"{new_key}#{n}", n + 1
            result[unique_key] = sanitized
        if len(entries) > MAX_ITEMS:
            result[TRUNCATED_ITEMS] = len(entries) - MAX_ITEMS
        return result

    def string(self, text: str) -> str:
        for secret in self._secrets:  # longest first
            text = text.replace(secret, REDACTED)
        text = self._redact_cut_secret_prefixes(text)
        for pattern in PATTERNS:
            text = pattern.sub(REDACTED_PATTERN, text)
        text = _CARD.sub(_redact_card, text)
        if len(text) > MAX_STRING_CHARS:  # truncate only AFTER redaction
            text = text[:MAX_STRING_CHARS] + TRUNCATED_STRING_SUFFIX
        return text

    def _redact_cut_secret_prefixes(self, text: str) -> str:
        """Best effort: a known secret cut by an earlier (M1.3) truncation leaves a prefix
        right before the marker; redact such prefixes of at least MIN_SECRET_CHARS."""
        if M13_TRUNCATION_MARKER not in text:
            return text
        parts = text.split(M13_TRUNCATION_MARKER)
        for i, part in enumerate(parts[:-1]):
            for secret in self._secrets:
                for length in range(len(secret) - 1, MIN_SECRET_CHARS - 1, -1):
                    if part.endswith(secret[:length]):
                        part = part[:-length] + REDACTED
                        break
            parts[i] = part
        return M13_TRUNCATION_MARKER.join(parts)


def _looks_like_error(value: object) -> bool:
    return isinstance(value, Mapping) and isinstance(value.get("type"), str) and "message" in value
