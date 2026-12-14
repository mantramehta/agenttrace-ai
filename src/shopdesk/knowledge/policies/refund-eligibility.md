+++
doc_id = "refund-eligibility"
version = 1
title = "Refund eligibility"
tags = ["refunds", "policy"]
+++
ShopDesk decides every refund request with five rules. The refund system applies them automatically and
no support agent can override them.

## Who can be refunded (R1)

A refund can only be requested by the customer who placed the order. A request for an order that does not
exist, or that belongs to another customer, is denied with the same message: "we could not find that order
on your account". ShopDesk never confirms whether another customer's order exists.

## Delivery window (R2)

An order is refundable only after it has been delivered, and only within 30 days of its delivery date. The
30 days are inclusive: a refund requested exactly 30 days after delivery is allowed, and one requested 31
days after delivery is not. An order that has not been delivered yet cannot be refunded.

## Refundable amount (R3)

The refund amount must be greater than zero and must not be more than the order total minus everything
already refunded on that order. Partial refunds are allowed, and several partial refunds can be made on one
order until the total is used up.

## Large refunds need a human (R4)

Total refunds on a single order may not exceed $200.00 without a human decision. Exactly $200.00 is allowed.
A request that would take the order's cumulative refunds over $200.00 is denied and must be escalated to a
human reviewer. The agent must not promise that such a refund will be approved.

## Final-sale orders (R5)

Orders marked final sale are never refundable. The flag applies to the whole order.
