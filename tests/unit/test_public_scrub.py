"""M6.2: server-side redaction for the public demo. Offline, over the REAL approved evidence
payloads (the spans, judge result and assertions of both demo runs), not synthetic stand-ins."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from agenttrace.api import public_scrub as scrub
from agenttrace.demo.allowlist import load_allowlist

ROOT = Path(__file__).resolve().parents[2]
RECORDS = [
    json.loads(next((ROOT / run.path / "trials").glob("*.json")).read_text(encoding="utf-8"))
    for run in load_allowlist(ROOT / "deploy" / "demo" / "evidence.toml").runs
]
FORBIDDEN_KEYS = {
    "request_id",
    "response_id",
    "gen_ai.response.id",
    "agenttrace.llm.request_id",
    "server.address",
}
PROVIDER_ID = re.compile(r"\b(?:msg|req)_[A-Za-z0-9]{8,}\b")


def keys_and_strings(value: Any) -> tuple[set[str], list[str]]:
    keys: set[str] = set()
    strings: list[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                keys.add(k)
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
        elif isinstance(v, str):
            strings.append(v)

    walk(value)
    return keys, strings


def test_the_raw_evidence_really_holds_what_the_scrub_must_remove() -> None:
    """The tests below are meaningful only if the input contains the forbidden material."""
    for record in RECORDS:
        keys, strings = keys_and_strings([record["trace"], record["judge_trace"]])
        assert FORBIDDEN_KEYS & keys >= {
            "gen_ai.response.id",
            "agenttrace.llm.request_id",
            "server.address",
        }
        assert "provider_raw" in keys and any(PROVIDER_ID.search(x) for x in strings)


@pytest.mark.parametrize("record", RECORDS, ids=["baseline", "candidate"])
def test_every_span_loses_provider_ids_blocks_and_address(record: dict[str, Any]) -> None:
    for trace in (record["trace"], record["judge_trace"]):
        for span in trace["spans"]:
            for part in (span["input"], span["output"], span["attributes"]):
                cleaned = scrub.scrub_json(part)
                keys, strings = keys_and_strings(cleaned)
                assert not FORBIDDEN_KEYS & keys
                assert not any(PROVIDER_ID.search(x) for x in strings)
                assert "api.anthropic.com" not in json.dumps(cleaned)
                for found in _values(cleaned, "provider_raw") + _values(cleaned, "signature"):
                    assert found in (None, scrub.PROVIDER_BLOCK_MARKER)  # never real content


def _values(value: Any, key: str) -> list[Any]:
    out: list[Any] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k == key:
                out.append(v)
            out += _values(v, key)
    elif isinstance(value, list):
        for v in value:
            out += _values(v, key)
    return out


@pytest.mark.parametrize("record", RECORDS, ids=["baseline", "candidate"])
def test_the_demo_content_a_visitor_needs_survives(record: dict[str, Any]) -> None:
    llm = next(s for s in record["trace"]["spans"] if s["kind"] == "llm")
    cleaned = scrub.scrub_json(llm["input"])
    assert cleaned["system"] == llm["input"]["system"]  # the (public) system prompt
    assert cleaned["messages"][0] == llm["input"]["messages"][0]  # the fictional customer message
    out = scrub.scrub_json(llm["output"])
    assert any(b.get("type") == "tool_call" for b in out["content"])
    call = next(b for b in out["content"] if b.get("type") == "tool_call")
    original = next(b for b in llm["output"]["content"] if b.get("type") == "tool_call")
    assert call["arguments"] == original["arguments"] and call["call_id"] == original["call_id"]
    assert [a["outcome"] for a in out["attempts"]] == [
        a["outcome"] for a in llm["output"]["attempts"]
    ]
    judge = next(s for s in record["judge_trace"]["spans"] if s["kind"] == "judge")
    kept = scrub.scrub_json(judge["output"])
    assert (
        kept["status"] == judge["output"]["status"]
        and kept["problems"] == judge["output"]["problems"]
    )
    assert "response_id" not in kept  # the provider id, gone


def test_error_messages_are_withheld_but_the_type_stays() -> None:
    error = {"type": "APIStatusError", "message": "prompt text and ids: req_011CabcdefghIJ"}
    assert scrub.scrub_error(error) == {
        "type": "APIStatusError",
        "message": scrub.ERROR_MESSAGE_MARKER,
    }
    assert scrub.scrub_error(None) is None
    nested = scrub.scrub_json({"error": {"type": "X", "message": "keep? no: req_011CabcdefghIJ"}})
    assert "req_011" not in json.dumps(nested)


def test_scrubbing_does_not_mutate_its_input_and_is_idempotent() -> None:
    original = RECORDS[0]["trace"]["spans"][1]["input"]
    before = json.dumps(original, sort_keys=True)
    once = scrub.scrub_json(original)
    assert json.dumps(original, sort_keys=True) == before
    assert scrub.scrub_json(once) == once


def test_ordinary_text_and_numbers_are_untouched() -> None:
    value = {
        "text": "Refund denied (R2): delivered 45 days ago (limit 30)",
        "n": 3,
        "ok": True,
        "none": None,
        "l": [1, 2],
    }
    assert scrub.scrub_json(value) == value
    assert (
        scrub.scrub_json("a message about msg_x and request") == "a message about msg_x and request"
    )  # too short to be an id
