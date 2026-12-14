+++
doc_id = "refund-decision-order"
version = 1
title = "How refund decisions are reported"
tags = ["refunds", "policy"]
+++
## Order of checks

A request with an amount of zero or less is rejected as invalid before anything else. Then the order is
looked up (R1). If the order is found and belongs to the customer, the remaining rules are checked in this
order: final sale (R5), delivery window (R2), refundable amount (R3), and large-refund escalation (R4).
Every rule that fails is recorded, and the first one is the main reason given to the customer.

## Escalation only when it can help

Escalation to a human is suggested only when the large-refund rule (R4) is the single problem. If the order
is also final sale, outside the 30-day window, or over its refundable amount, a human reviewer cannot fix
that, so the request is simply denied.

## What the agent may say

The agent reports the decision the refund system returned. It does not approve a refund itself and does not
say a refund is approved until the system has confirmed it.
