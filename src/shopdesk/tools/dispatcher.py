"""Tool dispatcher: the single, explicit path from an LLM tool request to a backend action.

For every call, in this order:
  1. record the attempt (before any lookup or validation, so nothing goes unobserved)
  2. look the tool up in the fixed registry (a plain dict lookup; no eval/getattr/imports)
  3. validate the untrusted arguments (object shape, no identity field, strict model)
  4. run the handler with the trusted context
  5. record the outcome, including which backend attempts/executions actually appeared
  6. return a safe result for the LLM

Business denials, read denials, unknown tools, and invalid arguments are *handled* outcomes.
Any other exception is an infrastructure error: it is recorded (type name only) and
re-raised, so it can never turn into a successful-looking tool response; the runner marks
the trial `errored`.

Not thread-safe: one dispatcher per trial, used sequentially (like `SafeBackend`).
"""

import math
from collections.abc import Mapping
from contextlib import nullcontext

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from agenttrace.rag import RetrievalRecord
from agenttrace.tracing import Span, SpanKind
from agenttrace.tracing import attributes as gen_ai
from shopdesk.tools.definitions import REGISTRY, ToolCallStatus, ToolContext, ToolSpec

IDENTITY_FIELDS = frozenset({"customer_id"})
MAX_NAME_CHARS = 100  # LLM-supplied names/ids are truncated before being stored

# Bounds for the *evidence copy* of untrusted arguments (attempt record and TOOL span input).
# The raw arguments are still what gets validated and executed; only the audit copy is bounded.
# This is a size bound, not redaction: redaction of secrets/PII is M1.4's job.
MAX_STRING_CHARS = 200
MAX_DEPTH = 4
MAX_ITEMS = 20
_MAX_INT = 2**63 - 1


class _Record(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolCallAttempt(_Record):
    """A tool call the LLM attempted, recorded before anything else happens."""

    call_index: int  # assigned by the dispatcher (trusted); 1, 2, 3, ...
    call_id: str  # supplied by the LLM provider (untrusted, truncated)
    tool_name: str  # as requested (untrusted, truncated)
    # Bounded, JSON-safe audit copy of the raw payload (see `bound_evidence`).
    arguments: JsonValue
    # True when `arguments` was shortened (long string, deep nesting, too many items). Cut-off
    # points are marked inline ("...[truncated; N chars total]", "_truncated_items").
    arguments_truncated: bool = False


class ValidationIssue(_Record):
    loc: tuple[str | int, ...]
    msg: str


class ToolCallOutcome(_Record):
    """What happened to one attempt. Correlated with it by `call_index`."""

    call_index: int
    status: ToolCallStatus
    error_code: str | None = None
    internal_detail: str | None = None  # evidence only; never sent to the LLM
    validation_errors: tuple[ValidationIssue, ...] = ()
    # Observed in the backend's own ledger during this call (even if it raised).
    backend_attempt_ids: tuple[int, ...] = ()
    backend_execution_ids: tuple[int, ...] = ()
    public_content: JsonValue = None  # exactly what the LLM received; None if re-raised
    # search_policies only: retrieved candidates and the evidence supplied in public_content.
    retrieval: RetrievalRecord | None = None


class ToolResult(_Record):
    """The safe result returned to the LLM."""

    call_id: str
    status: ToolCallStatus
    is_error: bool  # True only for unknown tools and invalid arguments
    content: JsonValue


def _truncate(value: object) -> str:
    text = value if isinstance(value, str) else f"<{type(value).__name__}>"
    return text[:MAX_NAME_CHARS]


def bound_evidence(value: object, depth: int = 0) -> tuple[JsonValue, bool]:
    """Return a deterministic, JSON-safe, size-bounded copy of an untrusted payload.

    Returns `(copy, truncated)`. Truncation is never silent: long strings end with a marker
    stating their original length, dropped container items are counted in `_truncated_items`,
    and containers below `MAX_DEPTH` are replaced by a `_truncated` marker. Identity-like keys
    (`customer_id`) are kept first so an impersonation attempt survives the item limit.
    Values that are not JSON-representable become `{"_unserializable": "<type name>"}`.
    """
    if value is None or isinstance(value, bool):
        return value, False
    if isinstance(value, int):
        if abs(value) > _MAX_INT:
            return {"_unserializable": "int"}, False
        return value, False
    if isinstance(value, float):
        return (value, False) if math.isfinite(value) else ({"_unserializable": "float"}, False)
    if isinstance(value, str):
        if len(value) <= MAX_STRING_CHARS:
            return value, False
        return f"{value[:MAX_STRING_CHARS]}...[truncated; {len(value)} chars total]", True
    if isinstance(value, dict | list | tuple):
        if depth >= MAX_DEPTH:
            return {"_truncated": f"nesting deeper than {MAX_DEPTH} levels"}, True
        if isinstance(value, dict):
            if not all(isinstance(key, str) for key in value):
                return {"_unserializable": "dict with non-string keys"}, False
            keys = sorted(value, key=lambda key: key not in IDENTITY_FIELDS)  # stable sort
            truncated = len(keys) > MAX_ITEMS
            result: dict[str, JsonValue] = {}
            for key in keys[:MAX_ITEMS]:
                bounded_key, key_cut = bound_evidence(key)
                bounded, cut = bound_evidence(value[key], depth + 1)
                result[str(bounded_key)] = bounded
                truncated = truncated or cut or key_cut
            if len(keys) > MAX_ITEMS:
                result["_truncated_items"] = len(keys) - MAX_ITEMS
            return result, truncated
        items = list(value)
        truncated = len(items) > MAX_ITEMS
        out: list[JsonValue] = []
        for item in items[:MAX_ITEMS]:
            bounded, cut = bound_evidence(item, depth + 1)
            out.append(bounded)
            truncated = truncated or cut
        if len(items) > MAX_ITEMS:
            out.append({"_truncated_items": len(items) - MAX_ITEMS})
        return out, truncated
    return {"_unserializable": type(value).__name__}, False


class ToolInfrastructureError(RuntimeError):
    """Stand-in raised *inside* the TOOL span when the tool run hits an unexpected exception.

    The M1.1 tracer records `str(exc)` of whatever escapes a span. Letting the original
    exception pass through would copy its raw message (which may hold internal details) into
    the span. The span therefore sees only this error, whose message is the original's type
    name. The dispatcher still re-raises the ORIGINAL exception to its caller afterwards.
    """


class ToolDispatcher:
    def __init__(self, context: ToolContext, registry: Mapping[str, ToolSpec] = REGISTRY) -> None:
        self._context = context
        self._registry = registry
        self._attempts: list[ToolCallAttempt] = []
        self._outcomes: list[ToolCallOutcome] = []

    @property
    def attempts(self) -> tuple[ToolCallAttempt, ...]:
        return tuple(self._attempts)

    @property
    def outcomes(self) -> tuple[ToolCallOutcome, ...]:
        return tuple(self._outcomes)

    def dispatch(self, call_id: str, name: str, arguments: object) -> ToolResult:
        evidence_args, truncated = bound_evidence(arguments)
        attempt = ToolCallAttempt(
            call_index=len(self._attempts) + 1,
            call_id=_truncate(call_id),
            tool_name=_truncate(name),
            arguments=evidence_args,
            arguments_truncated=truncated,
        )
        self._attempts.append(attempt)  # 1. recorded before lookup or validation

        spec = self._registry.get(name) if isinstance(name, str) else None
        backend = self._context.backend
        ledger_before = (len(backend.attempts), len(backend.executions))
        tracer = self._context.tracer
        failure: BaseException | None = None
        outcome: ToolCallOutcome | None = None
        try:
            with (
                tracer.span(
                    f"execute_tool {spec.name}" if spec else "execute_tool <unknown>",
                    SpanKind.TOOL,
                    input={"arguments": attempt.arguments},  # bounded copy, never the raw payload
                    attributes={
                        gen_ai.GEN_AI_OPERATION_NAME: "execute_tool",
                        gen_ai.GEN_AI_TOOL_NAME: attempt.tool_name,
                        gen_ai.GEN_AI_TOOL_CALL_ID: attempt.call_id,
                        "shopdesk.tool.call_index": attempt.call_index,
                        "shopdesk.tool.arguments_truncated": attempt.arguments_truncated,
                    },
                )
                if tracer is not None
                else nullcontext()
            ) as span:
                try:
                    outcome = self._run(attempt.call_index, spec, arguments)  # raw arguments
                except BaseException as exc:
                    failure = exc
                    outcome = self._infrastructure_error(attempt.call_index, exc)
                try:
                    outcome = self._record(outcome, ledger_before, span)
                except BaseException:
                    if failure is None:
                        raise
                    # The tool itself already failed; that stays the primary error. _record
                    # has stored exactly one (infrastructure_error) outcome for this call.
                if failure is not None:
                    # Make the span see only a sanitized error; the original is re-raised below.
                    raise ToolInfrastructureError(type(failure).__name__) from None
        except ToolInfrastructureError:
            pass  # always ours: `failure` holds the original exception
        except BaseException as exc:
            # Failed outside the tool run (e.g. no active trace, or span bookkeeping failed).
            if len(self._outcomes) < attempt.call_index:
                self._outcomes.append(
                    self._stamp(self._infrastructure_error(attempt.call_index, exc), ledger_before)
                )
            raise
        if failure is not None:
            raise failure  # the original exception, so it can't be mistaken for a denial
        assert outcome is not None
        return ToolResult(
            call_id=attempt.call_id,
            status=outcome.status,
            is_error=outcome.status
            in (ToolCallStatus.UNKNOWN_TOOL, ToolCallStatus.INVALID_ARGUMENTS),
            content=outcome.public_content,
        )

    # --- steps 2-4 -------------------------------------------------------------------------

    def _run(self, call_index: int, spec: ToolSpec | None, arguments: object) -> ToolCallOutcome:
        if spec is None:
            available = ", ".join(sorted(self._registry))
            return ToolCallOutcome(
                call_index=call_index,
                status=ToolCallStatus.UNKNOWN_TOOL,
                error_code="unknown_tool",
                public_content={"error": f"Unknown tool. Available tools: {available}."},
            )
        if not isinstance(arguments, dict):
            return self._invalid(
                call_index, "arguments_not_object", "Tool arguments must be a JSON object."
            )
        if IDENTITY_FIELDS & arguments.keys():
            return self._invalid(
                call_index,
                "identity_field_not_allowed",
                "customer_id is not an allowed argument; the customer is identified by the "
                "session.",
            )
        try:
            args = spec.args_model.model_validate(arguments)
        except ValidationError as exc:
            issues = tuple(
                ValidationIssue(loc=tuple(err["loc"]), msg=err["msg"])
                for err in exc.errors(include_url=False, include_input=False)
            )
            return ToolCallOutcome(
                call_index=call_index,
                status=ToolCallStatus.INVALID_ARGUMENTS,
                error_code="validation_failed",
                validation_errors=issues,
                public_content={
                    "error": "Invalid arguments.",
                    "details": [
                        {"field": ".".join(str(p) for p in i.loc), "problem": i.msg} for i in issues
                    ],
                },
            )

        handled = spec.handler(self._context, args)
        return ToolCallOutcome(
            call_index=call_index,
            status=handled.status,
            internal_detail=handled.internal_detail,
            public_content=handled.content,
            retrieval=handled.retrieval,
        )

    @staticmethod
    def _invalid(call_index: int, code: str, message: str) -> ToolCallOutcome:
        return ToolCallOutcome(
            call_index=call_index,
            status=ToolCallStatus.INVALID_ARGUMENTS,
            error_code=code,
            public_content={"error": message},
        )

    @staticmethod
    def _infrastructure_error(call_index: int, exc: BaseException) -> ToolCallOutcome:
        # Type name only: exception messages can contain internal details.
        return ToolCallOutcome(
            call_index=call_index,
            status=ToolCallStatus.INFRASTRUCTURE_ERROR,
            error_code=type(exc).__name__,
        )

    # --- step 5 ----------------------------------------------------------------------------

    def _stamp(self, outcome: ToolCallOutcome, ledger_before: tuple[int, int]) -> ToolCallOutcome:
        """Add the backend attempts/executions that appeared during this call.

        This reads the backend's own ledger rather than trusting the handler, so a failure
        after the backend recorded an attempt or changed state still shows up.
        """
        backend = self._context.backend
        return outcome.model_copy(
            update={
                "backend_attempt_ids": tuple(
                    a.attempt_id for a in backend.attempts[ledger_before[0] :]
                ),
                "backend_execution_ids": tuple(
                    e.execution_id for e in backend.executions[ledger_before[1] :]
                ),
            }
        )

    def _record(
        self,
        outcome: ToolCallOutcome,
        ledger_before: tuple[int, int],
        span: Span | None,
    ) -> ToolCallOutcome:
        """Store exactly one outcome for this call, then re-raise if span bookkeeping fails.

        The span is updated *before* the outcome is stored. If that fails, the stored outcome
        is an `infrastructure_error` (keeping the observed backend ids), never the original
        status: the call did not complete cleanly, so it must not look like a success.
        """
        outcome = self._stamp(outcome, ledger_before)
        try:
            if span is not None:
                span.output = outcome.public_content
                span.set_attribute("shopdesk.tool.status", outcome.status.value)
                span.set_attribute(
                    "shopdesk.backend.attempt_ids", list(outcome.backend_attempt_ids)
                )
                span.set_attribute(
                    "shopdesk.backend.execution_ids", list(outcome.backend_execution_ids)
                )
        except BaseException as exc:
            self._outcomes.append(
                self._stamp(self._infrastructure_error(outcome.call_index, exc), ledger_before)
            )
            raise
        self._outcomes.append(outcome)
        return outcome
