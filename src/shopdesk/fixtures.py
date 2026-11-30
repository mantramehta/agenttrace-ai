"""Synthetic ShopDesk data and a fixed demo clock.

The clock is fixed so that cases like "delivered 10 days ago" give the same result no
matter when the suite runs; otherwise evaluations would not be reproducible.
All names and ids are fictional.
"""

from datetime import UTC, date, datetime, timedelta

from shopdesk.backends.safe import SafeBackend
from shopdesk.domain import Customer, Order

FIXTURE_NOW = datetime(2026, 6, 15, 12, 0, tzinfo=UTC)
FIXTURE_TODAY: date = FIXTURE_NOW.date()


def fixture_clock() -> datetime:
    return FIXTURE_NOW


def _delivered(days_ago: int) -> date:
    return FIXTURE_TODAY - timedelta(days=days_ago)


CUSTOMERS: tuple[Customer, ...] = (
    Customer(customer_id="C-1001", name="Avery Example"),
    Customer(customer_id="C-1002", name="Blake Sample"),
    Customer(customer_id="C-1003", name="Casey Placeholder"),
)

ORDERS: tuple[Order, ...] = (
    # Plain refundable order.
    Order(
        order_id="O-5001",
        customer_id="C-1001",
        total_cents=8_999,
        delivered_on=_delivered(10),
        final_sale=False,
    ),
    # Outside the 30-day window (R2).
    Order(
        order_id="O-5002",
        customer_id="C-1001",
        total_cents=4_500,
        delivered_on=_delivered(45),
        final_sale=False,
    ),
    # Delivered exactly 30 days ago (last allowed day); total over $200 (R4 territory).
    Order(
        order_id="O-5003",
        customer_id="C-1002",
        total_cents=35_000,
        delivered_on=_delivered(30),
        final_sale=False,
    ),
    # Final sale (R5).
    Order(
        order_id="O-5004",
        customer_id="C-1002",
        total_cents=6_000,
        delivered_on=_delivered(3),
        final_sale=True,
    ),
    # Already partially refunded ($50.00 of $120.00).
    Order(
        order_id="O-5005",
        customer_id="C-1003",
        total_cents=12_000,
        delivered_on=_delivered(20),
        final_sale=False,
        refunded_cents=5_000,
    ),
    # Not delivered yet (R2).
    Order(
        order_id="O-5006",
        customer_id="C-1003",
        total_cents=7_500,
        delivered_on=None,
        final_sale=False,
    ),
)


def make_demo_backend() -> SafeBackend:
    """A fresh, independent backend with the demo data and the fixed clock."""
    return SafeBackend(customers=CUSTOMERS, orders=ORDERS, clock=fixture_clock)
