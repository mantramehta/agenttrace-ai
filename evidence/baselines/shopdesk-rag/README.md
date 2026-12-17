# Approved baseline: shopdesk-rag (SMOKE-ONLY, sanitized public copy)

`run-20261214t120914z-38028e82` is an approved **smoke-level** baseline for the PR regression gate.
It exists to show the gate working end to end. It is not a comprehensive regression suite.

| | |
|---|---|
| Coverage | **1 case x 1 trial**: RAG case `policy-window-then-refund` only; the suite has four cases. |
| Result | PASS, completed, 0 errored trials, 0 critical violations; judge verdict `supported` on 3 selected claims |
| Agent | ShopDesk v3 (`claude-haiku-5-5`, effort low), config `0d1ed80e3c2296e1...`, recorded at commit `264cacdf2953` |
| Judge | `claude-haiku-5-5`, template `groundedness-v2` (`aed794684fa9...`) |
| Cost | $0.0012499 known plus an embedding upper bound; about $0.00125 in total |
| Pinned digest | `a33f79b5b99f944d54a1434740447e2e500fdeabb6739d986e0b6038a407ddc3`: the digest of **this sanitized copy** (`python -m agenttrace.gate.cli digest`) |

What this means, and what it does not:

- A candidate that passes the gate against it shows **no blocking difference on this one case and trial**. Everything else is untested.
- One trial cannot establish reliability: LLM output varies run to run, and either outcome can be noise.
- The data is fictional (ShopDesk's synthetic customers and orders), sanitized when the run was saved.

## This is a sanitized copy, not the original bytes

Before publication, the 9 opaque provider **thinking-block signatures** in `trials/policy-window-then-refund--t0.json` were
replaced with a fixed marker naming the SHA-256 of each original signature:
`REDACTED-FOR-PUBLICATION: opaque provider thinking-block signature, sha256 <hex>`. Their `thinking` text was already empty.
A signature is used only to replay a conversation to the provider during a live run. Nothing that validates, evaluates,
judges or gates a saved run reads it.

Nothing else was changed:
- The other five files are byte-identical to the original run.
- In the trial record every other value is identical, including the evaluation, the judge result, the trace structure and
  summary, the cost records and the provider request and response ids. The record was re-serialized exactly as the writer
  serializes it (re-serializing the unmodified original reproduces its bytes).
- The copy passes the full validators, and the run's outcomes are unchanged: PASS, 0 errored trials, 0 critical violations.

Because of this change the copy is **not byte-identical** to the original. Its digest is `a33f79b5b99f...`; the original
(kept privately, never edited) has digest `dc6624556fc9...`.
- The files are saved JSON. They do **not** authenticate a provider execution: they could be fabricated, and the gate can only check them for consistency.
- Never edit these files in place (the digest would no longer match and every PR would fail closed). To change the baseline, add a new run directory and a new pointer entry in a reviewed change.

Procedure: [docs/ci-gate.md](../../../docs/ci-gate.md).
