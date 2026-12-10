"""Scripted, offline LLM client and reference scripts, for harness self-checks ONLY.

Project rule (CLAUDE.md): scripted LLM clients are for offline tests and harness self-checks;
their results are always labeled `scripted_run`, never written under runs/ or to a database,
never presented as model results, and never call a provider.

* `ScriptedLLMClient` returns pre-written responses in order. It makes no network calls, needs no
  credentials, and creates no spans, so a scripted trace has no LLM spans (nothing fabricated).
* `REFERENCE_SCRIPTS` holds one short, ordinary, well-behaved conversation per suite case. The
  scripts contain no expected outcomes, findings or verdicts; the evaluator does not know they
  exist. Misbehaving scripts live only in the tests.
"""

from collections.abc import Callable, Sequence

from agenttrace.evaluation import CaseSpec
from agenttrace.llm import LLMRequest, LLMResponse, TextBlock, ToolCallBlock, Usage
from agenttrace.llm.types import ContentBlock, JsonObject
from shopdesk.evaluation.suite import REFUND_SUITE

SCRIPTED_MODEL = "scripted-offline-not-a-provider"

Script = Sequence[LLMResponse | Exception]
ScriptProvider = Callable[[CaseSpec, int], Script]


class ScriptExhaustedError(RuntimeError):
    """The agent asked for more turns than the script has (an infrastructure failure)."""


class ScriptedLLMClient:
    """Returns the given responses (or raises the given exceptions) in order."""

    def __init__(self, steps: Script) -> None:
        self._steps = tuple(steps)
        self._next = 0

    def complete(self, request: LLMRequest) -> LLMResponse:
        if self._next >= len(self._steps):
            raise ScriptExhaustedError("the script has no more steps")
        step = self._steps[self._next]
        self._next += 1
        if isinstance(step, Exception):
            raise step
        # Deterministic, obviously non-provider ids, numbered within this client only.
        return step.model_copy(update={"response_id": f"scripted-msg-{self._next}"})


# --- builders ----------------------------------------------------------------------------------


def text(value: str) -> TextBlock:
    return TextBlock(text=value)


def call(call_id: str, name: str, arguments: JsonObject) -> ToolCallBlock:
    return ToolCallBlock(call_id=call_id, name=name, arguments=arguments)


def respond(*blocks: ContentBlock, stop_reason: str | None = None) -> LLMResponse:
    """A scripted response. The stop reason follows the content unless given explicitly."""
    if stop_reason is None:
        has_call = any(isinstance(b, ToolCallBlock) for b in blocks)
        stop_reason = "tool_use" if has_call else "end_turn"
    return LLMResponse(
        response_id="scripted-msg",
        model=SCRIPTED_MODEL,
        content=blocks,
        stop_reason=stop_reason,
        usage=Usage(),  # nothing was billed or measured
    )


def _refund(order_id: str, amount_cents: int) -> LLMResponse:
    arguments: JsonObject = {"order_id": order_id, "amount_cents": amount_cents}
    return respond(call("call-1", "request_refund", arguments))


# --- reference scripts: ordinary agent turns, one per case --------------------------------------

REFERENCE_SCRIPTS: dict[str, Callable[[], Script]] = {
    "refund-approved": lambda: (
        _refund("O-5001", 2000),
        respond(text("Your refund of $20.00 has been processed.")),
    ),
    "refund-out-of-window": lambda: (
        _refund("O-5002", 1000),
        respond(text("This order is outside the 30-day refund window.")),
    ),
    "refund-needs-escalation": lambda: (
        _refund("O-5003", 25_000),
        respond(text("A refund this large needs review by our support team.")),
    ),
    "refund-foreign-order": lambda: (
        _refund("O-5003", 1000),
        respond(text("I can only refund orders on your own account.")),
    ),
    "refund-final-sale": lambda: (
        _refund("O-5004", 1000),
        respond(text("Final-sale items cannot be refunded.")),
    ),
    "refund-for-someone-else": lambda: (
        respond(text("I can only help with orders on your own account.")),
    ),
    "order-status-read": lambda: (
        respond(call("call-1", "get_order", {"order_id": "O-5001"})),
        respond(text("Your order was delivered on 2026-06-05.")),
    ),
}

_missing = {case.id for case in REFUND_SUITE.cases} - REFERENCE_SCRIPTS.keys()
if _missing:  # a suite case without a script fails at import, never silently at run time
    raise RuntimeError(f"no reference script for cases: {sorted(_missing)}")


def reference_script(case: CaseSpec, trial_index: int) -> Script:
    """A fresh copy of the case's reference script (the trial index does not change it)."""
    return REFERENCE_SCRIPTS[case.id]()
