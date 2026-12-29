"""Pydantic-validated ADK tools with guided error recovery and HITL refund gating."""

from __future__ import annotations

from typing import Any

from google.adk.tools import FunctionTool, ToolContext
from pydantic import ValidationError

from omnicare_agent.config import get_settings
from omnicare_agent.data.synthetic_catalog import (
    RETURN_POLICIES,
    SYNTHETIC_ORDERS,
    SYNTHETIC_SHIPPING,
)
from omnicare_agent.pii import default_redactor
from omnicare_agent.schemas import (
    OrderLookupInput,
    OrderRecord,
    RefundEligibilityInput,
    RefundEligibilityResult,
    RefundEscalationInput,
    RefundEscalationResult,
    ReturnPolicyInput,
    ReturnPolicyResult,
    ShippingStatusInput,
    ShippingStatusResult,
    ToolErrorResponse,
)


def _validation_error(error_code: str, exc: ValidationError, recovery: str) -> dict[str, Any]:
    """Convert a Pydantic ValidationError into an LLM-friendly guided recovery payload."""
    issues = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in exc.errors())
    return ToolErrorResponse(
        error_code=error_code,
        message=f"Input validation failed: {issues}",
        recovery_instruction=recovery,
    ).model_dump()


def lookup_synthetic_order(order_id: str) -> dict[str, Any]:
    """Look up a synthetic customer order record by its order identifier.

    Retrieves verified item details, original purchase amount, product category,
    and account risk tier from the synthetic order catalog while automatically
    masking customer email addresses to prevent PII exposure.

    Args:
        order_id: Synthetic order ID in strict format `ORD-XXXXXX` (e.g., `ORD-100101`).

    Returns:
        A JSON-serializable dictionary conforming to `OrderRecord` on success, or
        `ToolErrorResponse` with a `recovery_instruction` if the ID is malformed or not found.
    """
    try:
        validated = OrderLookupInput(order_id=order_id.strip().upper())
    except ValidationError as exc:
        return _validation_error(
            "INVALID_ORDER_ID_FORMAT",
            exc,
            "Ask the customer to confirm their 6-digit order number formatted as ORD-XXXXXX "
            "(for example, ORD-100101) before retrying lookup_synthetic_order.",
        )

    raw = SYNTHETIC_ORDERS.get(validated.order_id)
    if raw is None:
        return ToolErrorResponse(
            error_code="ORDER_NOT_FOUND",
            message=f"No synthetic order was found matching '{validated.order_id}'.",
            recovery_instruction=(
                "Inform the customer that the order ID was not found in the catalog and ask "
                "them to verify the digits (available demo IDs: ORD-100101 through ORD-100106)."
            ),
        ).model_dump()

    record = OrderRecord(
        order_id=raw["order_id"],
        customer_id=raw["customer_id"],
        customer_name=raw["customer_name"],
        customer_email_masked=default_redactor.redact_text(raw["customer_email"]),
        item_name=raw["item_name"],
        category=raw["category"],
        amount_usd=raw["amount_usd"],
        purchase_date=raw["purchase_date"],
        account_risk_tier=raw["account_risk_tier"],
        prior_refund_count_90d=raw["prior_refund_count_90d"],
    )
    return record.model_dump()


def check_shipping_delivery_status(order_id: str) -> dict[str, Any]:
    """Check synthetic carrier tracking and delivery timing for an order.

    Used alongside `lookup_synthetic_order` to determine how many days have elapsed
    since delivery and whether the carrier recorded transit damage.

    Args:
        order_id: Synthetic order ID in strict format `ORD-XXXXXX`.

    Returns:
        A JSON-serializable dictionary conforming to `ShippingStatusResult` on success,
        or `ToolErrorResponse` with recovery steps on invalid or missing orders.
    """
    try:
        validated = ShippingStatusInput(order_id=order_id.strip().upper())
    except ValidationError as exc:
        return _validation_error(
            "INVALID_SHIPPING_ORDER_ID",
            exc,
            "Request a valid order ID formatted as ORD-XXXXXX and retry "
            "check_shipping_delivery_status.",
        )

    shipment = SYNTHETIC_SHIPPING.get(validated.order_id)
    if shipment is None:
        return ToolErrorResponse(
            error_code="SHIPPING_RECORD_NOT_FOUND",
            message=f"No carrier shipment log exists for '{validated.order_id}'.",
            recovery_instruction=(
                "Verify the order exists via lookup_synthetic_order first; if newly placed, "
                "advise the customer that tracking activates within 24 hours."
            ),
        ).model_dump()

    return ShippingStatusResult(**shipment).model_dump()


def check_return_policy_window(category: str, days_since_delivery: int) -> dict[str, Any]:
    """Evaluate store return-window rules for a given product category and delivery age.

    Args:
        category: Product category (`electronics`, `apparel`, `home_goods`, or `final_sale`).
        days_since_delivery: Non-negative integer count of days since carrier delivery.

    Returns:
        A JSON-serializable dictionary conforming to `ReturnPolicyResult` detailing
        the return window, restocking fee percentage, and eligibility status, or a
        `ToolErrorResponse` guiding the agent to pass a supported category.
    """
    try:
        validated = ReturnPolicyInput(
            category=category.strip().lower(),  # type: ignore[arg-type]
            days_since_delivery=days_since_delivery,
        )
    except ValidationError as exc:
        return _validation_error(
            "INVALID_POLICY_QUERY",
            exc,
            "Use one of the supported product categories (electronics, apparel, home_goods, "
            "final_sale) obtained from lookup_synthetic_order and a non-negative integer for "
            "days_since_delivery from check_shipping_delivery_status.",
        )

    policy = RETURN_POLICIES[validated.category]
    window = policy["return_window_days"]
    within_window = window > 0 and validated.days_since_delivery <= window
    return ReturnPolicyResult(
        category=validated.category,
        return_window_days=window,
        within_return_window=within_window,
        restocking_fee_pct=policy["restocking_fee_pct"],
        policy_summary=policy["policy_summary"],
    ).model_dump()


def calculate_refund_eligibility(
    order_amount_usd: float,
    category: str,
    item_condition: str,
    within_return_window: bool,
    account_risk_tier: str,
) -> dict[str, Any]:
    """Deterministically calculate refund eligibility, restocking fees, and HITL flags.

    Args:
        order_amount_usd: Original synthetic item price in USD (positive, <= 10000).
        category: Product category (`electronics`, `apparel`, `home_goods`, `final_sale`).
        item_condition: Reported condition (`unopened`, `opened_like_new`,
            `damaged_in_transit`, or `used`).
        within_return_window: Boolean result from `check_return_policy_window`.
        account_risk_tier: Customer risk classification (`standard`, `vip`, or `high`).

    Returns:
        A JSON-serializable dictionary conforming to `RefundEligibilityResult` with exact
        net refund USD, restocking fee USD, and whether supervisor HITL confirmation is required.
    """
    try:
        validated = RefundEligibilityInput(
            order_amount_usd=order_amount_usd,
            category=category.strip().lower(),  # type: ignore[arg-type]
            item_condition=item_condition.strip().lower(),  # type: ignore[arg-type]
            within_return_window=within_return_window,
            account_risk_tier=account_risk_tier.strip().lower(),  # type: ignore[arg-type]
        )
    except ValidationError as exc:
        return _validation_error(
            "INVALID_ELIGIBILITY_INPUT",
            exc,
            "Verify order_amount_usd (>0), category, item_condition (unopened, opened_like_new, "
            "damaged_in_transit, used), and account_risk_tier (standard, vip, high).",
        )

    settings = get_settings()
    policy = RETURN_POLICIES[validated.category]

    # Damaged-in-transit overrides final_sale restriction and waives restocking fees.
    if validated.item_condition == "damaged_in_transit":
        eligible = True
        restocking_fee = 0.0
        reason = "Full refund eligible: item arrived damaged in transit (restocking fee waived)."
    elif validated.category == "final_sale":
        eligible = False
        restocking_fee = 0.0
        reason = (
            "Ineligible: final_sale clearance items are non-refundable unless damaged in transit."
        )
    elif not validated.within_return_window:
        eligible = False
        restocking_fee = 0.0
        reason = (
            f"Ineligible: delivery exceeded the {policy['return_window_days']}-day return window "
            f"for {validated.category}."
        )
    elif validated.item_condition == "used":
        eligible = False
        restocking_fee = 0.0
        reason = "Ineligible: heavily used items are not eligible for standard refunds."
    else:
        eligible = True
        fee_pct = 0.0 if validated.item_condition == "unopened" else policy["restocking_fee_pct"]
        restocking_fee = round(validated.order_amount_usd * fee_pct, 2)
        reason = (
            f"Eligible under {validated.category} return policy "
            f"(restocking fee: {int(fee_pct * 100)}%)."
        )

    net_refund = round(validated.order_amount_usd - restocking_fee, 2) if eligible else 0.0
    requires_hitl = eligible and (
        net_refund > settings.hitl_refund_threshold_usd or validated.account_risk_tier == "high"
    )

    return RefundEligibilityResult(
        eligible=eligible,
        eligible_refund_usd=net_refund,
        restocking_fee_usd=restocking_fee,
        requires_human_approval=requires_hitl,
        decision_reason=reason,
    ).model_dump()


def needs_supervisor_approval(
    order_id: str,
    amount_usd: float,
    account_risk_tier: str,
    reason: str,
    tool_context: ToolContext | None = None,
) -> bool:
    """Conditional ADK HITL predicate requiring human approval on high-stakes refunds."""
    del order_id, reason, tool_context
    threshold = get_settings().hitl_refund_threshold_usd
    return float(amount_usd) > threshold or str(account_risk_tier).strip().lower() == "high"


def create_refund_escalation(
    order_id: str,
    amount_usd: float,
    account_risk_tier: str,
    reason: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Execute an approved small refund or pause for supervisor Human-in-the-Loop approval.

    Enforces a strict programmatic HITL stop whenever `amount_usd > $50.00` or
    `account_risk_tier == "high"`, preventing autonomous payout without explicit
    human supervisor confirmation.

    Args:
        order_id: Verified synthetic order ID (`ORD-XXXXXX`).
        amount_usd: Net eligible refund amount in USD (> 0 and <= 5000).
        account_risk_tier: Account risk tier (`standard`, `vip`, or `high`).
        reason: Concise policy justification (>= 10 characters).

    Returns:
        A JSON-serializable `RefundEscalationResult` dictionary with status
        `approved` or `pending_human_confirmation`, or `ToolErrorResponse` on invalid input.
    """
    try:
        validated = RefundEscalationInput(
            order_id=order_id.strip().upper(),
            amount_usd=amount_usd,
            account_risk_tier=account_risk_tier.strip().lower(),  # type: ignore[arg-type]
            reason=reason.strip(),
        )
    except ValidationError as exc:
        return _validation_error(
            "INVALID_REFUND_ESCALATION_INPUT",
            exc,
            "Ensure order_id matches ORD-XXXXXX, amount_usd is between 0.01 and 5000, "
            "account_risk_tier is standard/vip/high, and reason has at least 10 characters.",
        )

    settings = get_settings()
    high_stakes = (
        validated.amount_usd > settings.hitl_refund_threshold_usd
        or validated.account_risk_tier == "high"
    )
    escalation_id = f"ESC-{validated.order_id}"

    # Check both ADK native tool_confirmation and explicit session approval flag.
    confirmed_via_adk = bool(
        getattr(tool_context, "tool_confirmation", None)
        and getattr(tool_context.tool_confirmation, "confirmed", False)
    )
    confirmed_via_state = bool(tool_context.state.get("supervisor_approved_refund", False))

    if high_stakes and not (confirmed_via_adk or confirmed_via_state):
        hint = (
            f"Supervisor approval required before issuing ${validated.amount_usd:.2f} refund "
            f"for {validated.order_id} (risk tier: {validated.account_risk_tier})."
        )
        tool_context.request_confirmation(hint=hint, payload=validated.model_dump())
        tool_context.state["pending_refund_escalation"] = validated.model_dump()
        return RefundEscalationResult(
            status="pending_human_confirmation",
            escalation_id=escalation_id,
            order_id=validated.order_id,
            amount_usd=validated.amount_usd,
            requires_human_approval=True,
            message=(
                f"Refund of ${validated.amount_usd:.2f} for {validated.order_id} is paused "
                f"pending explicit human supervisor confirmation."
            ),
        ).model_dump()

    tool_context.state["last_approved_escalation"] = escalation_id
    return RefundEscalationResult(
        status="approved",
        escalation_id=escalation_id,
        order_id=validated.order_id,
        amount_usd=validated.amount_usd,
        requires_human_approval=high_stakes,
        message=(
            f"Synthetic refund {escalation_id} for ${validated.amount_usd:.2f} on "
            f"{validated.order_id} has been recorded."
        ),
    ).model_dump()


# Wrapped ADK FunctionTool instances with conditional confirmation on high-stakes refunds.
lookup_order_tool = FunctionTool(func=lookup_synthetic_order)
shipping_status_tool = FunctionTool(func=check_shipping_delivery_status)
return_policy_tool = FunctionTool(func=check_return_policy_window)
refund_eligibility_tool = FunctionTool(func=calculate_refund_eligibility)
refund_escalation_tool = FunctionTool(
    func=create_refund_escalation,
    require_confirmation=needs_supervisor_approval,
)
