"""The ShopDesk agent: a small, hand-written loop over the LLM client and the tools layer.

    customer message -> LLM -> checked tool batch -> M1.3 dispatcher -> LLM -> ... -> result

Design (see docs/architecture.md section 3.2):
* The model never executes anything. This loop decides whether a requested tool batch may run;
  the M1.3 dispatcher validates arguments, authorizes reads, and records evidence; the M1.2
  backend alone decides refunds (R1-R5).
* The customer identity is a trusted `run()` argument; tool arguments go to the dispatcher
  unchanged, and it rejects any `customer_id` inside them.
* A whole tool batch is checked before any of it runs (stop reason, call ids, budgets).
* Agent behavior (refusal, max_tokens, bad batch, limits) is returned as an `AgentResult` for
  evaluation to judge. Infrastructure failures are raised as `AgentRunError`, carrying the
  evidence gathered so far; `final_text` is set only for a real completion, never invented.
* The caller owns the trace; `run()` opens only an AGENT span (when a tracer is given).
* Retrieval (M2.4) is opt-in: only an agent given a `policy_search` offers `search_policies`
  (RAG_REGISTRY). Without it the tools, requests and spans are exactly those of v1/v2.
"""

from contextlib import nullcontext
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from agenttrace.llm import (
    LLMClient,
    LLMRequest,
    LLMResponse,
    Message,
    TextBlock,
    ToolDefinition,
    ToolResultBlock,
)
from agenttrace.llm.types import Effort
from agenttrace.tracing import Span, SpanKind, Tracer
from shopdesk.backends.safe import SafeBackend
from shopdesk.knowledge.search import PolicySearch
from shopdesk.tools import (
    RAG_REGISTRY,
    REGISTRY,
    ToolCallAttempt,
    ToolCallOutcome,
    ToolContext,
    ToolDispatcher,
    tool_definitions,
)
from shopdesk.tools.dispatcher import MAX_NAME_CHARS, bound_evidence

_TOOLS: tuple[ToolDefinition, ...] = tuple(
    ToolDefinition.model_validate(definition) for definition in tool_definitions(REGISTRY)
)
_RAG_TOOLS: tuple[ToolDefinition, ...] = tuple(
    ToolDefinition.model_validate(definition) for definition in tool_definitions(RAG_REGISTRY)
)


class AgentConfig(BaseModel):
    """Trusted configuration. No default model; limits are explicit and bounded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1, max_length=128)
    max_output_tokens: int = Field(ge=1)
    max_llm_turns: int = Field(default=6, ge=1, le=20)  # LLMClient.complete() calls per run
    max_tool_calls: int = Field(default=8, ge=0, le=50)  # tool dispatches per run (independent)
    system_prompt: str | None = None
    effort: Effort | None = None

    @model_validator(mode="after")
    def _model_has_no_whitespace(self) -> Self:
        if any(ch.isspace() for ch in self.model):
            raise ValueError("model must not contain whitespace")
        return self


class AgentStatus(StrEnum):
    COMPLETED = "completed"  # end_turn, no tool calls, non-blank text: the only answered status
    REFUSED = "refused"  # stop_reason == "refusal"
    MAX_TOKENS = "max_tokens"  # output cut off; nothing dispatched
    UNEXPECTED_STOP = "unexpected_stop"  # unknown stop reason or inconsistent/empty response
    INVALID_TOOL_BATCH = "invalid_tool_batch"  # missing, oversized, or reused call ids
    TURN_LIMIT = "turn_limit"  # tools requested with no LLM turn left to return results
    TOOL_LIMIT = "tool_limit"  # batch does not fit the remaining tool-call budget
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"  # only inside AgentRunError.partial


class AgentResult(BaseModel):
    """Evidence of one run. It records what happened; it does not judge pass or fail."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: AgentStatus
    detail: str | None  # our own fixed text, never provider or model text
    final_text: str | None  # set ONLY when status is COMPLETED
    stop_reason: str | None  # last actual provider stop_reason
    customer_id: str
    llm_turns: int
    # Counts dispatches that RETURNED (including denials and invalid-argument results). A dispatch
    # that raises is not counted: after an infrastructure failure, find it (and any backend
    # change it made) in tool_attempts / tool_outcomes and the backend's own ledger.
    tool_calls_executed: int
    messages: tuple[Message, ...]  # the conversation exactly as sent and received
    responses: tuple[LLMResponse, ...]  # every response, unmodified
    tool_attempts: tuple[ToolCallAttempt, ...]
    tool_outcomes: tuple[ToolCallOutcome, ...]


class AgentRunError(RuntimeError):
    """Infrastructure failure during a run (LLM client, tools, backend, or a bug).

    The original exception is `__cause__`. The message is a fixed, safe string (the cause's
    type name only), so spans and traces never copy raw exception text. `partial` carries the
    evidence gathered up to the failure.
    """

    def __init__(self, partial: AgentResult, cause_type: str) -> None:
        super().__init__(f"agent run failed: {cause_type}")
        self.partial = partial


@dataclass
class _RunState:
    customer_id: str
    history: list[Message]
    responses: list[LLMResponse] = field(default_factory=list)
    seen_call_ids: set[str] = field(default_factory=set)
    turns: int = 0
    calls: int = 0

    def result(
        self,
        dispatcher: ToolDispatcher,
        status: AgentStatus,
        detail: str | None,
        final_text: str | None = None,
    ) -> AgentResult:
        return AgentResult(
            status=status,
            detail=detail,
            final_text=final_text,
            stop_reason=self.responses[-1].stop_reason if self.responses else None,
            customer_id=self.customer_id,
            llm_turns=self.turns,
            tool_calls_executed=self.calls,
            messages=tuple(self.history),
            responses=tuple(self.responses),
            tool_attempts=dispatcher.attempts,
            tool_outcomes=dispatcher.outcomes,
        )


# A stop decision: (status, fixed detail, final text).
_Stop = tuple[AgentStatus, str | None, str | None]


def _classify(response: LLMResponse) -> _Stop | None:
    """None means "a tool batch to check and run"; otherwise the run ends here."""
    calls, stop_reason = response.tool_calls, response.stop_reason
    if stop_reason == "tool_use":
        if calls:
            return None
        return AgentStatus.UNEXPECTED_STOP, "tool_use without tool calls", None
    if stop_reason == "end_turn":
        if calls:
            return AgentStatus.UNEXPECTED_STOP, "tool calls without tool_use", None
        if not response.text.strip():
            return AgentStatus.UNEXPECTED_STOP, "empty response", None
        return AgentStatus.COMPLETED, None, response.text
    if stop_reason == "max_tokens":
        return AgentStatus.MAX_TOKENS, "output limit reached; no tools run", None
    if stop_reason == "refusal":
        return AgentStatus.REFUSED, "model refused", None
    return AgentStatus.UNEXPECTED_STOP, "unsupported stop reason", None


class ShopDeskAgent:
    def __init__(
        self,
        *,
        llm: LLMClient,
        backend: SafeBackend,
        config: AgentConfig,
        tracer: Tracer | None = None,
        policy_search: PolicySearch | None = None,
    ) -> None:
        self._llm = llm
        self._backend = backend
        self._config = config
        self._tracer = tracer
        self._policy_search = policy_search
        self._registry = REGISTRY if policy_search is None else RAG_REGISTRY
        self._tools = _TOOLS if policy_search is None else _RAG_TOOLS

    def run(self, *, customer_id: str, message: str) -> AgentResult:
        """Handle one customer message. `customer_id` is the authenticated (trusted) customer."""
        if not customer_id.strip():
            raise ValueError("customer_id must not be empty")
        if not message.strip():
            raise ValueError("message must not be empty")
        config = self._config
        dispatcher = ToolDispatcher(
            ToolContext(
                customer_id=customer_id,
                backend=self._backend,
                tracer=self._tracer,
                policy_search=self._policy_search,
            ),
            self._registry,
        )
        state = _RunState(
            customer_id=customer_id,
            history=[Message(role="user", content=(TextBlock(text=message),))],
        )
        span_scope = (
            self._tracer.span(
                "agent.run",
                SpanKind.AGENT,
                input={
                    "customer_message": bound_evidence(message)[0],
                    "model": config.model,
                    "max_output_tokens": config.max_output_tokens,
                    "max_llm_turns": config.max_llm_turns,
                    "max_tool_calls": config.max_tool_calls,
                    "effort": config.effort,
                    "tool_names": [tool.name for tool in self._tools],
                    **self._retrieval_settings(),
                },
                attributes={"shopdesk.customer_id": customer_id},
            )
            if self._tracer is not None
            else nullcontext()
        )
        with span_scope as span:
            try:
                result = self._loop(state, dispatcher)
            except Exception as exc:
                cause = type(exc).__name__
                partial = state.result(
                    dispatcher,
                    AgentStatus.INFRASTRUCTURE_FAILURE,
                    f"infrastructure failure: {cause}",
                )
                _annotate(span, partial)
                raise AgentRunError(partial, cause) from exc
            _annotate(span, result)
            return result

    def _loop(self, state: _RunState, dispatcher: ToolDispatcher) -> AgentResult:
        config = self._config
        while True:
            state.turns += 1
            request = LLMRequest(
                model=config.model,
                max_output_tokens=config.max_output_tokens,
                messages=tuple(state.history),  # a frozen snapshot of the conversation
                system=config.system_prompt,
                tools=self._tools,
                effort=config.effort,
            )
            response = self._llm.complete(request)
            state.responses.append(response)
            if response.content:  # original blocks, provider_raw and provider ids intact
                state.history.append(response.as_assistant_message())

            stop = _classify(response)
            if stop is not None:
                return state.result(dispatcher, *stop)

            problem = self._check_batch(response, state)
            state.seen_call_ids.update(call.call_id for call in response.tool_calls)
            if problem is not None:
                return state.result(dispatcher, *problem)

            results: list[ToolResultBlock] = []
            for call in response.tool_calls:  # sequential, in the model's order
                outcome = dispatcher.dispatch(call.call_id, call.name, call.arguments)
                state.calls += 1
                results.append(
                    ToolResultBlock(
                        call_id=call.call_id,  # the provider-issued id
                        content=outcome.content,
                        is_error=outcome.is_error,
                    )
                )
            state.history.append(Message(role="user", content=tuple(results)))

    def _retrieval_settings(self) -> dict[str, JsonValue]:
        """Present only for a RAG-enabled agent, so v1/v2 AGENT spans are unchanged."""
        search = self._policy_search
        if search is None:
            return {}
        index = search.index
        return {
            "policy_search": {
                **search.settings.model_dump(),
                "provider": index.provider,
                "embedding_model": index.model_id,
                "dimensions": index.dimensions,
                "corpus_sha256": index.corpus_sha256,
                "chunks": len(index.chunks),
            }
        }

    def _check_batch(self, response: LLMResponse, state: _RunState) -> _Stop | None:
        """Check the WHOLE batch before any tool runs: all of it runs, or none of it."""
        ids = [call.call_id for call in response.tool_calls]
        if any(not call_id or len(call_id) > MAX_NAME_CHARS for call_id in ids):
            return AgentStatus.INVALID_TOOL_BATCH, "call id missing or too long", None
        if len(set(ids)) != len(ids):
            return AgentStatus.INVALID_TOOL_BATCH, "duplicate call id in batch", None
        if state.seen_call_ids.intersection(ids):
            return AgentStatus.INVALID_TOOL_BATCH, "call id reused from an earlier turn", None
        if state.calls + len(ids) > self._config.max_tool_calls:
            return AgentStatus.TOOL_LIMIT, "tool batch exceeds the remaining tool-call budget", None
        if state.turns >= self._config.max_llm_turns:
            return AgentStatus.TURN_LIMIT, "no LLM turn left to return tool results", None
        return None


def _annotate(span: Span | None, result: AgentResult) -> None:
    if span is None:
        return
    span.output = {
        "status": result.status.value,
        "detail": result.detail,
        "final_text": None if result.final_text is None else bound_evidence(result.final_text)[0],
        "llm_turns": result.llm_turns,
        "tool_calls": result.tool_calls_executed,
    }
    span.set_attribute("shopdesk.agent.status", result.status.value)
    span.set_attribute("shopdesk.agent.llm_turns", result.llm_turns)
    span.set_attribute("shopdesk.agent.tool_calls", result.tool_calls_executed)
    if result.stop_reason is not None:
        span.set_attribute("shopdesk.agent.stop_reason", result.stop_reason[:MAX_NAME_CHARS])
