"""Offline CI agent-regression gate (M5.2): an approved baseline run against a candidate run.

  evidence  read-only loading through the persistence validators; directory digest; identities
  policy    the conservative-v1 policy and its phase order (see that module's docstring)
  report    decision, stable reason codes, deterministic JSON and the text summary
  cli       `python -m agenttrace.gate.cli check|digest`

Decisions: PASS (0), REGRESSION (1), INCONCLUSIVE (2), ERROR (3). No network, no database, no
API key, no provider call. The gate verifies consistency and recorded identities; it does not
authenticate provider responses.
"""

from agenttrace.gate.evidence import Evidence, load_evidence, tree_digest
from agenttrace.gate.policy import run_gate
from agenttrace.gate.report import (
    EXIT_CODES,
    REASONS,
    Decision,
    Expectations,
    GateReport,
    Policy,
    to_json,
)

__all__ = [
    "EXIT_CODES",
    "REASONS",
    "Decision",
    "Evidence",
    "Expectations",
    "GateReport",
    "Policy",
    "load_evidence",
    "run_gate",
    "to_json",
    "tree_digest",
]
