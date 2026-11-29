"""Commerce tool handlers with their guardrails enforced in code (identity, ownership,
eligibility, limits, confirmation). They must hold against a model that calls any tool in any
order with any arguments, so no handler trusts the conversation history for anything but
`ctx.state`, which only tools and `TurnGuard` mutate.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from support_agent.commerce.service import US_STATE_CODES
from support_agent.contracts.commerce import (
    Address,
    CommerceError,
    EligibilityReason,
    InvalidRequest,
    NotEligible,
    Order,
    OrderNotFound,
    TransientCommerceError,
    money,
)
from support_agent.contracts.tools import (
    EligibilitySnapshot,
    ToolContext,
    ToolName,
    ToolResult,
    ToolStatus,
)
from support_agent.tools.actions import (
    ActionPlan,
    advance,
    confirmed_action,
    replay_executed,
)
from support_agent.tools.definitions import (
    CancelOrderInput,
    IssueRefundInput,
    ListCustomerOrdersInput,
    OrderNumberInput,
    UpdateShippingAddressInput,
    VerifyCustomerInput,
)

MAX_VERIFY_ATTEMPTS = 3
SUPPORT_TIMING = "Refunds post to the original payment method within 5-7 business days."

Handler = Callable[[Any, ToolContext], Awaitable[ToolResult]]


def guarded(handler: Handler) -> Handler:
    """Turn domain errors into non-ok tool results. Transient errors propagate for the retry."""

    async def run(args: Any, ctx: ToolContext) -> ToolResult:
        try:
            return await handler(args, ctx)
        except TransientCommerceError:
            raise
        except OrderNotFound:
            return _not_found()
        except NotEligible as exc:
            return ToolResult(
                status=ToolStatus.DENIED,
                message=f"{exc} Nothing was changed.",
                guardrail=_guardrail_for(exc.code),
            )
        except InvalidRequest as exc:
            return ToolResult(status=ToolStatus.INVALID_INPUT, message=str(exc))
        except CommerceError as exc:
            return ToolResult(
                status=ToolStatus.ERROR,
                message=f"The operation failed ({exc.code}). Nothing was changed.",
            )

    return run


# --- shared helpers -----------------------------------------------------------------------


def unverified() -> ToolResult:
    return ToolResult(
        status=ToolStatus.DENIED,
        message="The customer is not verified. Ask for the email on the account and one of "
        "their order numbers, then call verify_customer. Do not share any account data yet.",
        guardrail="P-VERIFY",
    )


def _not_found() -> ToolResult:
    # One message for "does not exist" and "belongs to someone else": no existence leak.
    return ToolResult(
        status=ToolStatus.NOT_FOUND,
        message="No order with that number was found on this customer's account.",
    )


def _guardrail_for(code: str) -> str:
    return {
        EligibilityReason.OUTSIDE_WINDOW.value: "P-RETURN-WINDOW",
        EligibilityReason.FINAL_SALE_ONLY.value: "P-FINAL-SALE",
        EligibilityReason.NOT_DELIVERED.value: "P-REFUND-AMOUNT",
        EligibilityReason.CANCELLED.value: "P-REFUND-AMOUNT",
        EligibilityReason.NOTHING_LEFT.value: "P-REFUND-AMOUNT",
        "amount_exceeds_max": "P-REFUND-AMOUNT",
        "not_cancellable": "P-CANCEL",
        "address_locked": "P-ADDRESS",
    }.get(code, "P-POLICY")


async def _owned_order(ctx: ToolContext, order_number: str) -> Order | ToolResult:
    if not ctx.state.verified:
        return unverified()
    order = await ctx.commerce.get_order(order_number)
    if order is None or order.customer_id != ctx.state.customer_id:
        return _not_found()
    return order


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def order_view(order: Order) -> dict[str, Any]:
    """What a support agent needs; never includes customer ids or other people's data."""
    return {
        "order_number": order.order_number,
        "status": order.status.value,
        "items": [
            {
                "sku": line.sku,
                "name": line.name,
                "quantity": line.quantity,
                "unit_price": str(line.unit_price),
                "final_sale": line.final_sale,
            }
            for line in order.lines
        ],
        "shipping_fee": str(order.shipping_fee),
        "total": str(order.total),
        "refunded_total": str(order.refunded_total),
        "refunds": [
            {"amount": str(r.amount), "reason": r.reason, "created_at": _iso(r.created_at)}
            for r in order.refunds
        ],
        "shipping_method": order.shipping_method,
        "carrier": order.carrier,
        "tracking_number": order.tracking_number,
        "placed_at": _iso(order.placed_at),
        "shipped_at": _iso(order.shipped_at),
        "delivered_at": _iso(order.delivered_at),
        "cancelled_at": _iso(order.cancelled_at),
        "shipping_address": order.shipping_address.model_dump(),
    }


# --- identity ------------------------------------------------------------------------------


@guarded
async def verify_customer(args: VerifyCustomerInput, ctx: ToolContext) -> ToolResult:
    state = ctx.state
    if state.verified:
        return ToolResult(
            status=ToolStatus.OK,
            message="The customer is already verified in this conversation.",
        )
    if state.failed_verification_attempts >= MAX_VERIFY_ATTEMPTS:
        return ToolResult(
            status=ToolStatus.DENIED,
            message="Too many failed verification attempts in this conversation. Do not try "
            "again; offer to hand the customer to a human agent.",
            guardrail="P-VERIFY",
        )
    customer = await ctx.commerce.verify_customer(args.email, args.order_number)
    if customer is None:
        state.failed_verification_attempts += 1
        left = MAX_VERIFY_ATTEMPTS - state.failed_verification_attempts
        hint = (
            "No attempts are left; offer to hand the customer to a human agent."
            if left <= 0
            else f"{left} attempt(s) left."
        )
        return ToolResult(
            status=ToolStatus.DENIED,
            message="We could not verify that email and order number combination. Do not say "
            f"which of the two was wrong. {hint}",
            guardrail="P-VERIFY",
        )
    state.customer_id = customer.id
    state.verified_via = "email_order"
    return ToolResult(
        status=ToolStatus.OK,
        message="Verified. The customer may now see and act on their own orders only.",
        data={"customer_name": customer.name},
    )


# --- reads ---------------------------------------------------------------------------------


@guarded
async def get_order(args: OrderNumberInput, ctx: ToolContext) -> ToolResult:
    order = await _owned_order(ctx, args.order_number)
    if isinstance(order, ToolResult):
        return order
    return ToolResult(status=ToolStatus.OK, message="Order found.", data=order_view(order))


@guarded
async def list_customer_orders(args: ListCustomerOrdersInput, ctx: ToolContext) -> ToolResult:
    if ctx.state.customer_id is None:
        return unverified()
    orders = await ctx.commerce.list_customer_orders(ctx.state.customer_id, limit=20)
    return ToolResult(
        status=ToolStatus.OK,
        message=f"{len(orders)} recent order(s), most recent first.",
        data={
            "orders": [
                {
                    "order_number": o.order_number,
                    "status": o.status.value,
                    "total": str(o.total),
                    "refunded_total": str(o.refunded_total),
                    "placed_at": _iso(o.placed_at),
                    "delivered_at": _iso(o.delivered_at),
                    "items": [f"{line.quantity} x {line.name}" for line in o.lines],
                }
                for o in orders
                if o.customer_id == ctx.state.customer_id
            ]
        },
    )


@guarded
async def check_refund_eligibility(args: OrderNumberInput, ctx: ToolContext) -> ToolResult:
    order = await _owned_order(ctx, args.order_number)
    if isinstance(order, ToolResult):
        return order
    result = await ctx.commerce.check_refund_eligibility(order.order_number)
    ctx.state.eligibility_checks[order.order_number] = EligibilitySnapshot(
        eligibility=result, checked_at=ctx.clock()
    )
    return ToolResult(
        status=ToolStatus.OK,
        message=result.explanation,
        data={
            "order_number": result.order_number,
            "eligible": result.eligible,
            "reason": result.reason.value,
            "max_refundable": str(result.max_refundable),
            "window_ends_at": _iso(result.window_ends_at),
            "explanation": result.explanation,
        },
    )


# --- irreversible actions -------------------------------------------------------------------


def _clean(text: str) -> str:
    return " ".join(text.split())


@guarded
async def issue_refund(args: IssueRefundInput, ctx: ToolContext) -> ToolResult:
    order = await _owned_order(ctx, args.order_number)
    if isinstance(order, ToolResult):
        return order
    number = order.order_number
    amount = money(Decimal(str(args.amount)))
    if amount <= 0:
        return ToolResult(status=ToolStatus.INVALID_INPUT, message="The amount must be positive.")
    reason = _clean(args.reason)

    async def execute(key: str) -> ToolResult:
        refund = await ctx.commerce.issue_refund(
            number, amount, reason, created_by="assistant", idempotency_key=key
        )
        return ToolResult(
            status=ToolStatus.OK,
            message=f"Refund of {refund.amount} USD issued. {SUPPORT_TIMING}",
            data={
                "refund_id": refund.id,
                "order_number": number,
                "amount": str(refund.amount),
                "reason": refund.reason,
                "timing": SUPPORT_TIMING,
            },
        )

    plan = ActionPlan(
        tool=ToolName.ISSUE_REFUND,
        order_number=number,
        arguments={"order_number": number, "amount": str(amount), "reason": reason},
        match_keys=("order_number", "amount"),
        summary=(
            f"Refund {amount} USD for order {number} to the original payment method "
            "(posts within 5-7 business days)."
        ),
        execute=execute,
    )
    if (replayed := await replay_executed(ctx, plan)) is not None:
        return replayed

    snapshot = ctx.state.eligibility_checks.get(number)
    if snapshot is None:
        return ToolResult(
            status=ToolStatus.DENIED,
            message=f"Call check_refund_eligibility for {number} first; a passed check is "
            "required before any refund.",
            guardrail="G-CHECK-FIRST",
        )
    if not snapshot.eligibility.eligible:
        return ToolResult(
            status=ToolStatus.DENIED,
            message=f"{snapshot.eligibility.explanation} No refund can be issued.",
            guardrail=_guardrail_for(snapshot.eligibility.reason.value),
        )
    # A confirmed action is executed by the service, which re-checks eligibility and the maximum
    # inside its own locked transaction (and replays by key if an earlier attempt committed), so
    # the pre-check here is only for proposals.
    if confirmed_action(ctx, plan) is None:
        live = await ctx.commerce.check_refund_eligibility(number)
        ctx.state.eligibility_checks[number] = EligibilitySnapshot(
            eligibility=live, checked_at=ctx.clock()
        )
        if not live.eligible:
            return ToolResult(
                status=ToolStatus.DENIED,
                message=f"{live.explanation} No refund can be issued.",
                guardrail=_guardrail_for(live.reason.value),
            )
        if amount > live.max_refundable:
            return ToolResult(
                status=ToolStatus.DENIED,
                message=f"The maximum refundable amount for {number} is "
                f"{live.max_refundable} USD; {amount} USD is too much.",
                guardrail="P-REFUND-AMOUNT",
                data={"max_refundable": str(live.max_refundable)},
            )
    # P-REFUND-LIMIT applies to the total the assistant refunds on one order, so a large refund
    # cannot be split into several small ones to stay under the limit.
    already = money(
        sum((r.amount for r in order.refunds if r.created_by == "assistant"), Decimal("0"))
    )
    limit = money(ctx.refund_auto_approve_limit)
    if already + amount > limit:
        return ToolResult(
            status=ToolStatus.REQUIRES_HUMAN,
            message=f"The assistant can refund at most {limit} USD in total per order "
            f"(already refunded by the assistant on {number}: {already} USD). This refund needs "
            "a human agent. Call escalate_to_human with reason refund_above_limit and a summary; "
            "tell the customer a human will review it. Do not promise the refund.",
            guardrail="P-REFUND-LIMIT",
            data={"limit": str(limit), "already_refunded_by_assistant": str(already)},
        )
    return await advance(ctx, plan)


@guarded
async def cancel_order(args: CancelOrderInput, ctx: ToolContext) -> ToolResult:
    order = await _owned_order(ctx, args.order_number)
    if isinstance(order, ToolResult):
        return order
    number = order.order_number
    reason = _clean(args.reason)
    owed = money(order.total - order.refunded_total)

    async def execute(key: str) -> ToolResult:
        done = await ctx.commerce.cancel_order(number, idempotency_key=key)
        return ToolResult(
            status=ToolStatus.OK,
            message=f"Order {number} is cancelled and the payment is being refunded. "
            f"{SUPPORT_TIMING}",
            data={
                "order_number": number,
                "status": done.status.value,
                "refunded_total": str(done.refunded_total),
                "timing": SUPPORT_TIMING,
            },
        )

    plan = ActionPlan(
        tool=ToolName.CANCEL_ORDER,
        order_number=number,
        arguments={"order_number": number, "reason": reason},
        match_keys=("order_number",),
        summary=(
            f"Cancel order {number} and refund {owed} USD (the full order total, items plus "
            "shipping) to the original payment method."
        ),
        execute=execute,
    )
    if (replayed := await replay_executed(ctx, plan)) is not None:
        return replayed
    if confirmed_action(ctx, plan) is None:
        check = await ctx.commerce.check_cancellation(number)
        if not check.allowed:
            return ToolResult(
                status=ToolStatus.DENIED,
                message=f"{check.reason} Nothing was changed.",
                guardrail="P-CANCEL",
            )
    return await advance(ctx, plan)


@guarded
async def update_shipping_address(args: UpdateShippingAddressInput, ctx: ToolContext) -> ToolResult:
    order = await _owned_order(ctx, args.order_number)
    if isinstance(order, ToolResult):
        return order
    number = order.order_number
    state_code = args.state.strip().upper()
    if state_code not in US_STATE_CODES:
        return ToolResult(
            status=ToolStatus.INVALID_INPUT,
            message="That is not a valid US state code. We ship to US addresses only.",
            guardrail="P-ADDRESS",
        )
    address = Address(
        line1=_clean(args.line1),
        line2=_clean(args.line2) if args.line2 and args.line2.strip() else None,
        city=_clean(args.city),
        state=state_code,
        postal_code=args.postal_code,
    )
    pretty = (
        ", ".join(p for p in (address.line1, address.line2, address.city) if p)
        + f", {address.state} {address.postal_code}"
    )

    async def execute(key: str) -> ToolResult:
        done = await ctx.commerce.update_shipping_address(number, address, idempotency_key=key)
        return ToolResult(
            status=ToolStatus.OK,
            message=f"The shipping address of order {number} is updated.",
            data={"order_number": number, "shipping_address": done.shipping_address.model_dump()},
        )

    plan = ActionPlan(
        tool=ToolName.UPDATE_SHIPPING_ADDRESS,
        order_number=number,
        arguments={
            "order_number": number,
            "line1": address.line1,
            "line2": address.line2 or "",
            "city": address.city,
            "state": address.state,
            "postal_code": address.postal_code,
        },
        match_keys=("order_number", "line1", "line2", "city", "state", "postal_code"),
        summary=f"Change the shipping address of order {number} to: {pretty}.",
        execute=execute,
    )
    if (replayed := await replay_executed(ctx, plan)) is not None:
        return replayed
    if confirmed_action(ctx, plan) is None:
        check = await ctx.commerce.check_address_change(number)
        if not check.allowed:
            return ToolResult(
                status=ToolStatus.DENIED,
                message=f"{check.reason} Nothing was changed.",
                guardrail="P-ADDRESS",
            )
    return await advance(ctx, plan)
