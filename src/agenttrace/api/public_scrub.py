"""Server-side redaction for the PUBLIC demo (M6.2). Applied by the API only in public mode.

The browser receives whatever the API sends, so hiding fields in the UI is no boundary; these
rules run on the server, over the response models, before serialization:

  removed (key dropped)      provider request and response ids (`request_id`, `response_id`,
                             `gen_ai.response.id`, `agenttrace.llm.request_id`) and
                             `server.address`: account-linked identifiers, of no use to a visitor;
  replaced by a marker       every `provider_raw` block (the provider's exact opaque payload) and
                             every thinking-block `signature`;
  message withheld           the `message` of a span or trace `error` (exception text can quote
                             prompts or arguments); the error TYPE stays;
  string scrub               any remaining `msg_...` / `req_...` provider id inside a string.

Kept on purpose, because they are the demo: the fictional conversation, tool arguments and
results, retrieval queries and passages, citations, assertion findings, judge claims and
explanations, token counts, costs and timings. Tool-call ids (`toolu_...`) stay: they pair a call
with its result and carry no account information. Response shapes are unchanged.
"""

import re
from typing import Any

from agenttrace.api import schemas as s

PROVIDER_BLOCK_MARKER = "[removed in the public demo: provider-opaque data]"
ERROR_MESSAGE_MARKER = "[message withheld in the public demo]"
ID_MARKER = "[provider id removed]"

DROP_KEYS = frozenset(
    {
        "request_id",
        "response_id",
        "gen_ai.response.id",
        "agenttrace.llm.request_id",
        "server.address",
    }
)
BLOCK_KEYS = frozenset({"provider_raw", "signature"})
_PROVIDER_ID = re.compile(r"\b(?:msg|req)_[A-Za-z0-9]{8,}\b")


def scrub_json(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key in DROP_KEYS:
                continue
            blocked = key in BLOCK_KEYS and item is not None  # a null block holds nothing
            out[key] = PROVIDER_BLOCK_MARKER if blocked else scrub_json(item)
        return out
    if isinstance(value, list):
        return [scrub_json(item) for item in value]
    if isinstance(value, str):
        return _PROVIDER_ID.sub(ID_MARKER, value)
    return value


def scrub_error(error: dict[str, Any] | None) -> dict[str, Any] | None:
    if error is None:
        return None
    cleaned = scrub_json(error)
    if "message" in cleaned:
        cleaned["message"] = ERROR_MESSAGE_MARKER
    return cleaned


def _trace(trace: s.TraceView | None) -> s.TraceView | None:
    if trace is None:
        return None
    spans = [
        span.model_copy(
            update={
                "input": scrub_json(span.input),
                "output": scrub_json(span.output),
                "attributes": scrub_json(span.attributes),
                "error": scrub_error(span.error),
            }
        )
        for span in trace.spans
    ]
    return trace.model_copy(
        update={
            "attributes": scrub_json(trace.attributes),
            "error": scrub_error(trace.error),
            "spans": spans,
        }
    )


def scrub_traces(traces: s.TrialTraces) -> s.TrialTraces:
    return traces.model_copy(update={"agent": _trace(traces.agent), "judge": _trace(traces.judge)})


def scrub_judge(judge: s.TrialJudge) -> s.TrialJudge:
    results = [
        r.model_copy(
            update={
                "response_id": None,
                "reason": scrub_json(r.reason),
                "problems": scrub_json(r.problems),
                "passages": scrub_json(r.passages),
                "claims": scrub_json(r.claims),
            }
        )
        for r in judge.results
    ]
    return judge.model_copy(update={"results": results})


def scrub_assertions(assertions: s.TrialAssertions) -> s.TrialAssertions:
    rows = [
        a.model_copy(
            update={
                "explanation": scrub_json(a.explanation),
                "expected": scrub_json(a.expected),
                "actual": scrub_json(a.actual),
                "evidence": scrub_json(a.evidence),
            }
        )
        for a in assertions.assertions
    ]
    return assertions.model_copy(update={"assertions": rows})
