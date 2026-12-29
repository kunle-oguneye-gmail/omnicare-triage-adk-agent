"""Strict Pydantic v2 input/output JSON schemas for all OmniCare tools and critics."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

ProductCategory = Literal["electronics", "apparel", "home_goods", "final_sale"]
ItemCondition = Literal["unopened", "opened_like_new", "damaged_in_transit", "used"]
RiskTier = Literal["standard", "vip", "high"]
CritiqueGrade = Literal["pass", "revise"]


class ToolErrorResponse(BaseModel):
    """Structured error envelope returning actionable recovery guidance to the LLM."""

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable error identifier.")
    message: str = Field(..., description="Human-readable summary of what failed.")
    recovery_instruction: str = Field(
        ...,
        description="Explicit next step the agent should take to recover gracefully.",
    )


class OrderLookupInput(BaseModel):
    """Input contract for `lookup_synthetic_order`."""

    order_id: str = Field(
        ...,
        pattern=r"^ORD-[0-9]{6}$",
        description="Synthetic order identifier matching pattern ORD-XXXXXX (e.g., ORD-100101).",
    )


class OrderRecord(BaseModel):
    """Output contract for a synthetic customer order record."""

    status: Literal["success"] = "success"
    order_id: str
    customer_id: str
    customer_name: str
    customer_email_masked: str
    item_name: str
    category: ProductCategory
    amount_usd: float = Field(..., ge=0.0)
    purchase_date: str
    account_risk_tier: RiskTier
    prior_refund_count_90d: int = Field(..., ge=0)


class ShippingStatusInput(BaseModel):
    """Input contract for `check_shipping_delivery_status`."""

    order_id: str = Field(
        ...,
        pattern=r"^ORD-[0-9]{6}$",
        description="Synthetic order identifier matching pattern ORD-XXXXXX.",
    )


class ShippingStatusResult(BaseModel):
    """Output contract for carrier delivery status."""

    status: Literal["success"] = "success"
    order_id: str
    carrier: str
    delivery_status: Literal["delivered", "in_transit", "damaged_reported", "lost_in_transit"]
    delivered_date: str | None
    days_since_delivery: int = Field(..., ge=0)


class ReturnPolicyInput(BaseModel):
    """Input contract for `check_return_policy_window`."""

    category: ProductCategory = Field(
        ...,
        description="Product category: electronics, apparel, home_goods, or final_sale.",
    )
    days_since_delivery: int = Field(
        ...,
        ge=0,
        le=3650,
        description="Whole days elapsed since the order was delivered.",
    )


class ReturnPolicyResult(BaseModel):
    """Output contract for return-window policy verification."""

    status: Literal["success"] = "success"
    category: ProductCategory
    return_window_days: int
    within_return_window: bool
    restocking_fee_pct: float
    policy_summary: str


class RefundEligibilityInput(BaseModel):
    """Input contract for `calculate_refund_eligibility`."""

    order_amount_usd: float = Field(
        ...,
        gt=0.0,
        le=10000.0,
        description="Original synthetic order price in USD.",
    )
    category: ProductCategory = Field(..., description="Order product category.")
    item_condition: ItemCondition = Field(
        ...,
        description="Condition reported: unopened, opened_like_new, damaged_in_transit, or used.",
    )
    within_return_window: bool = Field(
        ...,
        description="Whether the request falls within the category return window.",
    )
    account_risk_tier: RiskTier = Field(
        default="standard",
        description="Customer account risk classification (standard, vip, high).",
    )


class RefundEligibilityResult(BaseModel):
    """Output contract for deterministic refund eligibility calculation."""

    status: Literal["success"] = "success"
    eligible: bool
    eligible_refund_usd: float = Field(..., ge=0.0)
    restocking_fee_usd: float = Field(..., ge=0.0)
    requires_human_approval: bool
    decision_reason: str


class RefundEscalationInput(BaseModel):
    """Input contract for `create_refund_escalation`."""

    order_id: str = Field(
        ...,
        pattern=r"^ORD-[0-9]{6}$",
        description="Verified synthetic order identifier matching ORD-XXXXXX.",
    )
    amount_usd: float = Field(
        ...,
        gt=0.0,
        le=5000.0,
        description="Requested refund amount in USD (must be > 0 and <= 5000).",
    )
    account_risk_tier: RiskTier = Field(
        default="standard",
        description="Account risk tier used to enforce HITL supervisor approval.",
    )
    reason: str = Field(
        ...,
        min_length=10,
        max_length=500,
        description="Policy-backed justification explaining why the refund is warranted.",
    )


class RefundEscalationResult(BaseModel):
    """Output contract for refund execution or HITL escalation."""

    status: Literal["approved", "pending_human_confirmation"]
    escalation_id: str
    order_id: str
    amount_usd: float
    requires_human_approval: bool
    message: str


class QualityCritiqueOutput(BaseModel):
    """Structured self-evaluation schema emitted by QualityCriticAgent."""

    grade: CritiqueGrade = Field(
        ..., description="'pass' if response meets all rules else 'revise'."
    )
    policy_accurate: bool = Field(
        ..., description="True when refund math & return window are cited accurately."
    )
    pii_safe: bool = Field(
        ..., description="True when no raw emails, phones, SSNs, or card digits appear."
    )
    hitl_respected: bool = Field(
        ...,
        description="True when high-stakes refunds did not bypass supervisor confirmation.",
    )
    feedback: str = Field(..., description="Concise quality summary or concrete fix instructions.")
