"""Commerce domain: customers, orders, refunds and the operations tools call.

Business rules live in docs/domain.md. The `CommerceService` enforces data
integrity rules itself (an order cannot be cancelled once shipped, a refund can
never exceed what is refundable) so that a buggy caller cannot corrupt state.
Conversation-level guardrails (identity, confirmation, auto-approval limit)
live in the tool layer, see `contracts.tools`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, Field

CENT = Decimal("0.01")


def money(value: Decimal | int | float | str) -> Decimal:
    """Quantize to cents. Use for every monetary value crossing a boundary."""
    return Decimal(str(value)).quantize(CENT)


class OrderStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"


CANCELLABLE_STATUSES = frozenset({OrderStatus.PENDING, OrderStatus.PROCESSING})
ADDRESS_CHANGEABLE_STATUSES = frozenset({OrderStatus.PENDING, OrderStatus.PROCESSING})


class Address(BaseModel):
    line1: str = Field(min_length=3, max_length=120)
    line2: str | None = Field(default=None, max_length=120)
    city: str = Field(min_length=2, max_length=60)
    state: str = Field(pattern=r"^[A-Z]{2}$", description="Two-letter US state code")
    postal_code: str = Field(pattern=r"^\d{5}$", description="5-digit US ZIP code")
    country: Literal["US"] = "US"


class Customer(BaseModel):
    id: int
    name: str
    email: str
    created_at: datetime


class Product(BaseModel):
    sku: str
    name: str
    category: str
    price: Decimal
    final_sale: bool = False
    warranty_months: int = 12
    quillmoor_brand: bool = False


class OrderLine(BaseModel):
    sku: str
    name: str
    quantity: int = Field(ge=1)
    unit_price: Decimal
    final_sale: bool = False

    @property
    def line_total(self) -> Decimal:
        return money(self.unit_price * self.quantity)


RefundActor = Literal["assistant", "human", "system"]


class Refund(BaseModel):
    id: int
    order_number: str
    amount: Decimal
    reason: str
    created_by: RefundActor
    created_at: datetime


class Order(BaseModel):
    order_number: str
    customer_id: int
    status: OrderStatus
    lines: list[OrderLine]
    shipping_method: Literal["standard", "expedited"] = "standard"
    shipping_fee: Decimal
    total: Decimal
    refunded_total: Decimal = Decimal("0.00")
    shipping_address: Address
    carrier: str | None = None
    tracking_number: str | None = None
    placed_at: datetime
    shipped_at: datetime | None = None
    delivered_at: datetime | None = None
    cancelled_at: datetime | None = None
    refunds: list[Refund] = Field(default_factory=list)


class EligibilityReason(StrEnum):
    ELIGIBLE = "eligible"
    NOT_DELIVERED = "not_delivered"
    CANCELLED = "cancelled"
    OUTSIDE_WINDOW = "outside_return_window"
    FINAL_SALE_ONLY = "final_sale_only"
    NOTHING_LEFT = "already_refunded"


class RefundEligibility(BaseModel):
    order_number: str
    eligible: bool
    reason: EligibilityReason
    max_refundable: Decimal = Field(description="0.00 when not eligible")
    window_ends_at: datetime | None = None
    explanation: str = Field(description="Plain-language reason, safe to show the customer")
    checked_at: datetime


class ActionCheck(BaseModel):
    """Whether a cancel or address change is allowed right now."""

    order_number: str
    allowed: bool
    reason: str


# --- errors ----------------------------------------------------------------


class CommerceError(Exception):
    """Base class. `code` is stable and machine-readable."""

    code: str = "commerce_error"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class OrderNotFound(CommerceError):
    code = "order_not_found"


class NotEligible(CommerceError):
    code = "not_eligible"


class InvalidRequest(CommerceError):
    code = "invalid_request"


class TransientCommerceError(CommerceError):
    """A retryable failure (timeout, connection drop). The tool layer retries once."""

    code = "transient_error"


# --- service ---------------------------------------------------------------


class CommerceService(Protocol):
    """Order, customer and refund operations. Every write is idempotent on `idempotency_key`."""

    async def verify_customer(self, email: str, order_number: str) -> Customer | None:
        """Return the customer iff `order_number` belongs to the customer with `email`."""
        ...

    async def get_customer(self, customer_id: int) -> Customer | None: ...

    async def get_order(self, order_number: str) -> Order | None: ...

    async def list_customer_orders(self, customer_id: int, limit: int = 20) -> list[Order]:
        """Most recent first."""
        ...

    async def check_refund_eligibility(self, order_number: str) -> RefundEligibility:
        """Raises OrderNotFound."""
        ...

    async def check_cancellation(self, order_number: str) -> ActionCheck: ...

    async def check_address_change(self, order_number: str) -> ActionCheck: ...

    async def issue_refund(
        self,
        order_number: str,
        amount: Decimal,
        reason: str,
        *,
        created_by: RefundActor,
        idempotency_key: str,
    ) -> Refund:
        """Raises OrderNotFound, NotEligible (incl. amount above max_refundable)."""
        ...

    async def cancel_order(self, order_number: str, *, idempotency_key: str) -> Order:
        """Cancels and records the full refund. Raises OrderNotFound, NotEligible."""
        ...

    async def update_shipping_address(
        self, order_number: str, address: Address, *, idempotency_key: str
    ) -> Order:
        """Raises OrderNotFound, NotEligible, InvalidRequest."""
        ...
