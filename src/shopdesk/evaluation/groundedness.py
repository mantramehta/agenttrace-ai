"""ShopDesk entry point for the groundedness judge (M2.6).

The judge sees the run through the same read-only adapter as the M2.5 retrieval assertions, so it
receives exactly the policy passages the agent received in this run, and only after they verify.
It is called explicitly (M2.7 wires it into runs); the evaluation engine never calls it.
"""

from agenttrace.evaluation.judge import GroundednessJudge, GroundednessResult
from shopdesk.evaluation.evidence import ShopDeskEvidence
from shopdesk.evaluation.retrieval import retrieval_evidence


def assess_groundedness(ev: ShopDeskEvidence, judge: GroundednessJudge) -> GroundednessResult:
    return judge.assess(retrieval_evidence(ev))
