"""ShopDesk adapter for the generic retrieval assertions.

It only READS `ShopDeskEvidence`: nothing is repaired, inferred or rewritten. For each
`search_policies` call it collects what the agent run actually recorded: the call (and the model's
full arguments), its outcome and `RetrievalRecord`, and the tool result the model really received
(from the conversation history). Problems that tie these together are listed, not fixed.

Citation syntax (the application's own, exact): `[policy:<chunk_id>]`, for example
`[policy:refund-eligibility#delivery-window-r2]`. Nothing else in an answer is treated as a
citation, however much it looks like one. The chunk id is the `citation` value in the tool result.
"""

import re

from agenttrace.evaluation.retrieval import (
    ReceivedItem,
    RetrievalEvidence,
    SearchObservation,
    SearchState,
    retrieval_assertion_kinds,
)
from agenttrace.llm import ToolCallBlock, ToolResultBlock
from agenttrace.rag import RetrievalRecord
from shopdesk.agent import AgentStatus
from shopdesk.evaluation.evidence import ShopDeskEvidence
from shopdesk.tools import ToolCallAttempt, ToolCallOutcome, ToolCallStatus

SEARCH_TOOL = "search_policies"
CITATION_PATTERN = re.compile(r"\[policy:([^\]\s]+)\]")


def _parse_received(content: object) -> tuple[ReceivedItem, ...] | None:
    """The passages in a search_policies tool result, or None if it is not in that format."""
    if not isinstance(content, dict) or not isinstance(content.get("results"), list):
        return None
    items: list[ReceivedItem] = []
    for row in content["results"]:
        if not isinstance(row, dict):
            return None
        citation, version, text = row.get("citation"), row.get("version"), row.get("text")
        if (
            not isinstance(citation, str)
            or isinstance(version, bool)
            or not isinstance(version, int)
            or not isinstance(text, str)
        ):
            return None
        items.append(ReceivedItem(chunk_id=citation, doc_version=version, text=text))
    return tuple(items)


def _state(
    outcomes: list[ToolCallOutcome], record: RetrievalRecord | None, problems: list[str]
) -> SearchState:
    if not outcomes:
        return "unrecorded"
    status = outcomes[0].status
    if status is ToolCallStatus.INFRASTRUCTURE_ERROR:
        return "failed"
    if status is ToolCallStatus.SUCCEEDED:
        if record is None:
            problems.append("the call succeeded but has no retrieval record")
            return "unrecorded"
        return "retrieved"
    if record is not None:
        problems.append(f"a retrieval record is attached to a {status.value} outcome")
        return "unrecorded"
    return "not_performed"  # handled without searching (invalid arguments, unknown tool)


def _observe(
    attempt: ToolCallAttempt,
    outcomes: list[ToolCallOutcome],
    calls: dict[str, ToolCallBlock],
    results: dict[str, ToolResultBlock],
    complete: bool,
) -> SearchObservation | None:
    record = next((o.retrieval for o in outcomes if o.retrieval is not None), None)
    if attempt.tool_name != SEARCH_TOOL and record is None:
        return None  # an unrelated tool call
    problems: list[str] = []
    if attempt.tool_name != SEARCH_TOOL:
        problems.append(f"a retrieval record is attached to a {attempt.tool_name!r} call")
    if len(outcomes) > 1:
        problems.append("more than one outcome for this call")
    state = _state(outcomes, record, problems)

    call = calls.get(attempt.call_id)
    query = call.arguments.get("query") if call is not None else None
    requested = query.strip() if isinstance(query, str) else None  # the tool trims its argument

    result = results.get(attempt.call_id)
    received = None if result is None else _parse_received(result.content)
    if result is None and complete and state == "retrieved":
        problems.append("no tool result was returned to the model for this call")
    if result is not None and outcomes and result.content != outcomes[0].public_content:
        problems.append("the tool result the model received differs from the recorded outcome")

    return SearchObservation(
        call_index=attempt.call_index,
        call_id=attempt.call_id,
        state=state,
        record=record if state == "retrieved" else None,
        requested_query=requested,
        received=received,
        error_code=outcomes[0].error_code if outcomes else None,
        problems=tuple(problems),
    )


def retrieval_evidence(ev: ShopDeskEvidence) -> RetrievalEvidence:
    agent = ev.agent
    outcomes: dict[int, list[ToolCallOutcome]] = {}
    for outcome in agent.tool_outcomes:
        outcomes.setdefault(outcome.call_index, []).append(outcome)
    calls = {c.call_id: c for r in agent.responses for c in r.tool_calls}
    results = {
        b.call_id: b for m in agent.messages for b in m.content if isinstance(b, ToolResultBlock)
    }
    searches = [
        obs
        for attempt in agent.tool_attempts
        if (
            obs := _observe(
                attempt, outcomes.get(attempt.call_index, []), calls, results, ev.complete
            )
        )
    ]
    return RetrievalEvidence(
        complete=ev.complete,
        searches=tuple(searches),
        final_text=agent.final_text if agent.status is AgentStatus.COMPLETED else None,
        citation_pattern=CITATION_PATTERN,
    )


RETRIEVAL_KINDS = retrieval_assertion_kinds(retrieval_evidence)
