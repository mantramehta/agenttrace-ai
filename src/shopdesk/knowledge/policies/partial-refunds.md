+++
doc_id = "partial-refunds"
version = 1
title = "Partial refunds and refund balance"
tags = ["refunds"]
+++
## Refunding part of an order

You can ask for less than the full order total. The rest of the order stays refundable for as long as the
delivery window (30 days after delivery) is open and the order is not final sale.

## Remaining balance

The remaining refundable amount of an order is its total minus all earlier refunds. For example, on a $120.00
order that already has $50.00 refunded, at most $70.00 can still be refunded.

## Cumulative limit

All refunds on one order count together toward the $200.00 human-review limit, not each request on its own.
Two requests of $120.00 each on a large order add up to $240.00, so the second one needs escalation.
