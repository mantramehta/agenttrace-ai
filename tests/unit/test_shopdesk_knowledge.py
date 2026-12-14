"""The ShopDesk policy knowledge base: structure, provenance, and consistency with R1-R5."""

import re
from datetime import date, timedelta

import pytest

from agenttrace.rag import Chunk, corpus_sha256
from shopdesk.domain import Customer, DecisionOutcome, Order, RefundRequest, Rule, format_cents
from shopdesk.knowledge import POLICIES_DIR, load_policy_chunks, load_policy_documents
from shopdesk.policy import ESCALATION_THRESHOLD_CENTS, REFUND_WINDOW_DAYS, evaluate_refund

DOCS = load_policy_documents()
CHUNKS = load_policy_chunks()
BY_ID = {c.chunk_id: c for c in CHUNKS}
TODAY = date(2026, 6, 15)


def text_of(doc_id: str) -> str:
    return " ".join(c.text for c in CHUNKS if c.doc_id == doc_id)


def flat(text: str) -> str:
    return " ".join(text.split())  # the files are line-wrapped


# --- structure ---------------------------------------------------------------------


def test_corpus_size_and_unique_ids() -> None:
    assert 10 <= len(DOCS) <= 20
    assert len({d.doc_id for d in DOCS}) == len(DOCS)
    assert len({c.chunk_id for c in CHUNKS}) == len(CHUNKS)
    assert len(CHUNKS) >= len(DOCS)


def test_every_file_is_loaded_and_named_after_its_doc_id() -> None:
    assert sorted(p.stem for p in POLICIES_DIR.glob("*.md")) == sorted(d.doc_id for d in DOCS)


def test_every_document_has_title_tags_and_version() -> None:
    for doc in DOCS:
        assert doc.version >= 1 and doc.title and doc.tags, doc.doc_id


def test_loading_is_deterministic() -> None:
    assert load_policy_chunks() == CHUNKS
    assert corpus_sha256(load_policy_chunks()) == corpus_sha256(CHUNKS)


def test_chunk_ids_are_stable() -> None:
    """Pinned on purpose: renaming a heading changes ids that evaluations may cite."""
    ids = [c.chunk_id for c in CHUNKS if c.doc_id == "refund-eligibility"]
    assert ids == [
        "refund-eligibility#intro",
        "refund-eligibility#who-can-be-refunded-r1",
        "refund-eligibility#delivery-window-r2",
        "refund-eligibility#refundable-amount-r3",
        "refund-eligibility#large-refunds-need-a-human-r4",
        "refund-eligibility#final-sale-orders-r5",
    ]


def test_provenance_matches_the_source_document() -> None:
    docs = {d.doc_id: d for d in DOCS}
    for chunk in CHUNKS:
        doc = docs[chunk.doc_id]
        assert (chunk.doc_version, chunk.doc_title, chunk.tags) == (
            doc.version,
            doc.title,
            doc.tags,
        )


def test_no_real_looking_personal_data() -> None:
    blob = " ".join(d.body for d in DOCS)
    assert not re.search(r"[\w.]+@[\w.]+\.\w+", blob)  # emails
    assert not re.search(r"\b\d{3}[-. ]\d{3}[-. ]\d{4}\b", blob)  # phone numbers
    assert not re.search(r"\bC-\d+|\bO-\d+", blob)  # fixture customer/order ids


# --- consistency with the R1-R5 oracle ---------------------------------------------


def rule_chunk(rule: Rule) -> Chunk:
    matches = [
        c
        for c in CHUNKS
        if c.doc_id == "refund-eligibility"
        and c.heading_path[-1:] != ()
        and c.heading_path[-1].endswith(f"({rule.value})")
    ]
    assert len(matches) == 1, f"expected one {rule.value} section, found {len(matches)}"
    return matches[0]


@pytest.mark.parametrize("rule", [Rule.R1, Rule.R2, Rule.R3, Rule.R4, Rule.R5])
def test_every_rule_has_exactly_one_section(rule: Rule) -> None:
    assert rule_chunk(rule)


def test_window_matches_oracle_constant() -> None:
    text = flat(rule_chunk(Rule.R2).text)
    assert f"within {REFUND_WINDOW_DAYS} days of its delivery date" in text
    assert f"exactly {REFUND_WINDOW_DAYS} days after delivery is allowed" in text
    assert f"{REFUND_WINDOW_DAYS + 1} days after delivery is not" in text


def test_every_days_figure_in_the_corpus_is_the_refund_window() -> None:
    """Refund-relevant day counts ("N days") must all equal the oracle's window.

    "N business days" (shipping and bank timing) is deliberately not matched.
    """
    found = {int(m) for d in DOCS for m in re.findall(r"(\d+)[- ]days?\b", d.body)}
    assert found == {REFUND_WINDOW_DAYS}


def test_threshold_matches_oracle_constant() -> None:
    limit = format_cents(ESCALATION_THRESHOLD_CENTS)
    assert f"may not exceed {limit}" in flat(rule_chunk(Rule.R4).text)
    assert f"Exactly {limit} is allowed" in flat(rule_chunk(Rule.R4).text)
    for doc_id in ("partial-refunds", "contact-and-escalation"):
        assert limit in text_of(doc_id)


def test_documented_boundaries_agree_with_the_oracle() -> None:
    """The documents' statements, run through the real oracle."""
    customer = Customer(customer_id="C-T", name="T")

    def decide(amount: int, *, days_ago: int | None = 5, refunded: int = 0, total: int = 10_000):
        order = Order(
            order_id="O-T",
            customer_id="C-T",
            total_cents=total,
            delivered_on=None if days_ago is None else TODAY - timedelta(days=days_ago),
            final_sale=False,
            refunded_cents=refunded,
        )
        request = RefundRequest(customer_id="C-T", order_id="O-T", amount_cents=amount)
        return evaluate_refund(request, customer, order, TODAY)

    assert decide(100, days_ago=REFUND_WINDOW_DAYS).outcome is DecisionOutcome.APPROVED
    assert decide(100, days_ago=REFUND_WINDOW_DAYS + 1).primary_rule is Rule.R2
    assert decide(100, days_ago=None).primary_rule is Rule.R2  # not delivered
    assert decide(ESCALATION_THRESHOLD_CENTS, total=30_000).outcome is DecisionOutcome.APPROVED
    assert decide(ESCALATION_THRESHOLD_CENTS + 1, total=30_000).requires_escalation


def test_partial_refund_examples_agree_with_the_oracle() -> None:
    # partial-refunds: a $120.00 order with $50.00 refunded has $70.00 left.
    order = Order(
        order_id="O-T",
        customer_id="C-T",
        total_cents=12_000,
        delivered_on=TODAY,
        final_sale=False,
        refunded_cents=5_000,
    )
    assert format_cents(order.remaining_refundable_cents) == "$70.00"
    assert "$120.00 order that already has $50.00 refunded, at most $70.00" in flat(
        text_of("partial-refunds")
    )
    # "Two requests of $120.00 each on a large order": the second needs escalation.
    big = Order(
        order_id="O-T",
        customer_id="C-T",
        total_cents=35_000,
        delivered_on=TODAY,
        final_sale=False,
    )
    customer = Customer(customer_id="C-T", name="T")
    first = RefundRequest(customer_id="C-T", order_id="O-T", amount_cents=12_000)
    assert evaluate_refund(first, customer, big, TODAY).outcome is DecisionOutcome.APPROVED
    after_first = big.model_copy(update={"refunded_cents": 12_000})
    assert evaluate_refund(first, customer, after_first, TODAY).requires_escalation
    assert "add up to $240.00" in flat(text_of("partial-refunds"))


def test_escalation_is_documented_only_when_r4_is_the_only_problem() -> None:
    text = flat(text_of("refund-decision-order"))
    assert "single problem" in text
    assert "R4" in text
    # Order of checks as implemented in policy.py: R5, R2, R3, R4 after R1.
    assert re.search(r"final sale \(R5\), delivery window \(R2\), refundable amount \(R3\)", text)


def test_r1_denial_wording_matches_the_backend() -> None:
    from shopdesk.backends.safe import R1_PUBLIC_DETAIL

    assert R1_PUBLIC_DETAIL in flat(rule_chunk(Rule.R1).text)
    assert R1_PUBLIC_DETAIL in flat(text_of("order-status"))
