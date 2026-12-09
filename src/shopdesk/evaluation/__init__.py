"""ShopDesk evaluation: evidence input, deterministic assertions, and the refund suite."""

from shopdesk.evaluation.assertions import REGISTRY
from shopdesk.evaluation.evidence import (
    EvidenceSource,
    ShopDeskEvidence,
    capture_orders,
    collect_evidence,
)
from shopdesk.evaluation.suite import (
    FIXTURES,
    REFUND_SUITE,
    Fixture,
    ShopDeskCaseInput,
    case_input,
    evaluate_shopdesk_case,
    get_case,
    validate_shopdesk_suite,
)

__all__ = [
    "FIXTURES",
    "REFUND_SUITE",
    "REGISTRY",
    "EvidenceSource",
    "Fixture",
    "ShopDeskCaseInput",
    "ShopDeskEvidence",
    "capture_orders",
    "case_input",
    "collect_evidence",
    "evaluate_shopdesk_case",
    "get_case",
    "validate_shopdesk_suite",
]
