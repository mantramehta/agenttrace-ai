"""Exceptions raised by the LLM client.

Messages contain only safe facts (category, HTTP status, provider error *type*, request id),
never the provider's error message or request content. The original exception stays on
`__cause__`. Every error carries the attempt history, so evidence survives a failure.
"""

from agenttrace.llm.types import AttemptRecord


class LLMError(RuntimeError):
    """Base class; also used for unexpected failures (category "unexpected")."""

    def __init__(self, message: str, *, attempts: tuple[AttemptRecord, ...] = ()) -> None:
        super().__init__(message)
        self.attempts = attempts


class LLMRequestRejected(LLMError):
    """The provider rejected the request (e.g. 400, 401, 403, 404). Not retried."""


class LLMRetriesExhausted(LLMError):
    """A transient-category failure (rate limit, server error, timeout, connection) that was
    not or no longer retried: attempt limit reached, server-requested wait above the cap, or
    the provider said `x-should-retry: false`."""


class LLMResponseError(LLMError):
    """The provider's response could not be normalized. Nothing is guessed or repaired."""
