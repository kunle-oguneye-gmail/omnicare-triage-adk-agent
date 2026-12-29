"""Hermetic unit tests for Pydantic tool schemas, guided errors, HITL gating, PII, and secrets."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from omnicare_agent.config import OmniCareSettings
from omnicare_agent.pii import PIIRedactor
from omnicare_agent.secrets import SecretManagerProvider
from omnicare_agent.tools import (
    calculate_refund_eligibility,
    check_return_policy_window,
    check_shipping_delivery_status,
    create_refund_escalation,
    lookup_synthetic_order,
    needs_supervisor_approval,
    refund_escalation_tool,
)


class _StubToolContext:
    """Minimal ToolContext stub capturing HITL confirmation requests and state writes."""

    def __init__(self, *, state: dict | None = None, confirmed: bool = False) -> None:
        self.state: dict = state if state is not None else {}
        self.tool_confirmation = SimpleNamespace(confirmed=confirmed) if confirmed else None
        self.confirmation_requests: list[tuple[str | None, object]] = []

    def request_confirmation(self, *, hint: str | None = None, payload: object = None) -> None:
        self.confirmation_requests.append((hint, payload))


def test_lookup_synthetic_order_masks_email() -> None:
    result = lookup_synthetic_order("ORD-100101")
    assert result["status"] == "success"
    assert result["item_name"] == "Merino Travel Hoodie"
    assert result["customer_email_masked"] == "[REDACTED_EMAIL]"


def test_lookup_synthetic_order_guided_error_on_bad_format() -> None:
    result = lookup_synthetic_order("ORDER-99")
    assert result["status"] == "error"
    assert result["error_code"] == "INVALID_ORDER_ID_FORMAT"
    assert "ORD-XXXXXX" in result["recovery_instruction"]


def test_lookup_synthetic_order_guided_error_on_missing_id() -> None:
    result = lookup_synthetic_order("ORD-999999")
    assert result["status"] == "error"
    assert result["error_code"] == "ORDER_NOT_FOUND"
    assert "recovery_instruction" in result


def test_shipping_and_policy_window_calculations() -> None:
    ship = check_shipping_delivery_status("ORD-100103")
    assert ship["status"] == "success"
    assert ship["days_since_delivery"] == 83

    pol = check_return_policy_window("electronics", ship["days_since_delivery"])
    assert pol["status"] == "success"
    assert pol["within_return_window"] is False


def test_refund_eligibility_math_and_damaged_override() -> None:
    # Opened electronics within 30 days -> 10% restocking fee + HITL (> $50)
    opened = calculate_refund_eligibility(189.0, "electronics", "opened_like_new", True, "vip")
    assert opened["eligible"] is True
    assert opened["restocking_fee_usd"] == 18.90
    assert opened["eligible_refund_usd"] == 170.10
    assert opened["requires_human_approval"] is True

    # Final sale normally denied unless damaged_in_transit
    final_denied = calculate_refund_eligibility(19.0, "final_sale", "unopened", False, "standard")
    assert final_denied["eligible"] is False

    final_damaged = calculate_refund_eligibility(
        19.0, "final_sale", "damaged_in_transit", False, "standard"
    )
    assert final_damaged["eligible"] is True
    assert final_damaged["eligible_refund_usd"] == 19.0


def test_hitl_gate_pauses_over_threshold_and_high_risk() -> None:
    assert needs_supervisor_approval("ORD-100101", 34.99, "standard", "Unopened return") is False
    assert needs_supervisor_approval("ORD-100102", 170.10, "vip", "Opened electronics") is True
    assert needs_supervisor_approval("ORD-100104", 42.50, "high", "High-risk review") is True

    # Under threshold on standard account -> approved directly
    ctx_small = _StubToolContext()
    res_small = create_refund_escalation(
        "ORD-100101", 34.99, "standard", "Unopened apparel within 45 days.", ctx_small  # type: ignore[arg-type]
    )
    assert res_small["status"] == "approved"
    assert len(ctx_small.confirmation_requests) == 0

    # Over threshold without supervisor approval -> paused + request_confirmation called
    ctx_big = _StubToolContext()
    res_big = create_refund_escalation(
        "ORD-100102", 170.10, "vip", "Opened headphones within 30-day window.", ctx_big  # type: ignore[arg-type]
    )
    assert res_big["status"] == "pending_human_confirmation"
    assert res_big["requires_human_approval"] is True
    assert len(ctx_big.confirmation_requests) == 1

    # Once human confirmation is granted -> approved
    ctx_approved = _StubToolContext(confirmed=True)
    res_approved = create_refund_escalation(
        "ORD-100102", 170.10, "vip", "Supervisor approved refund.", ctx_approved  # type: ignore[arg-type]
    )
    assert res_approved["status"] == "approved"


@pytest.mark.asyncio
async def test_adk_function_tool_check_require_confirmation_accepts_tool_context() -> None:
    """Regression test: ADK FunctionTool passes tool_context into require_confirmation callable."""
    ctx = _StubToolContext()
    small_needs = await refund_escalation_tool.check_require_confirmation(
        {
            "order_id": "ORD-100101",
            "amount_usd": 34.99,
            "account_risk_tier": "standard",
            "reason": "Unopened apparel within 45-day window.",
        },
        ctx,  # type: ignore[arg-type]
    )
    assert small_needs is False

    high_needs = await refund_escalation_tool.check_require_confirmation(
        {
            "order_id": "ORD-100102",
            "amount_usd": 170.10,
            "account_risk_tier": "vip",
            "reason": "Opened electronics within 30-day window.",
        },
        ctx,  # type: ignore[arg-type]
    )
    assert high_needs is True


def test_pii_redactor_scrubs_all_sensitive_patterns() -> None:
    redactor = PIIRedactor()
    synthetic_token = "AIza" + "SyFakeExampleKeyValue1234567890"
    sample = (
        "Contact jane.doe@example.com or 555-234-5678, SSN 123-45-6789, "
        f"card 4111-2222-3333-4444, token {synthetic_token}."
    )
    cleaned = redactor.redact_text(sample)
    assert "jane.doe@example.com" not in cleaned
    assert "555-234-5678" not in cleaned
    assert "123-45-6789" not in cleaned
    assert "4111-2222-3333-4444" not in cleaned
    assert synthetic_token not in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_SSN]" in cleaned
    assert "[REDACTED_CARD]" in cleaned
    assert "[REDACTED_SECRET]" in cleaned


def test_secret_manager_provider_prefers_gcp_then_env(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_client = MagicMock()
    mock_client.access_secret_version.return_value = SimpleNamespace(
        payload=SimpleNamespace(data=b"mock-gcp-secret-value")
    )
    settings = OmniCareSettings(gcp_secret_project_id="synthetic-demo-proj")
    provider = SecretManagerProvider(settings=settings, client=mock_client)

    resolved = provider.get_secret("omnicare-gemini-api-key", env_var="GOOGLE_API_KEY")
    assert resolved == "mock-gcp-secret-value"
    mock_client.access_secret_version.assert_called_once()

    # Env fallback when no GCP secret project is set
    monkeypatch.setenv("GOOGLE_API_KEY", "local-synthetic-test-key")
    local_provider = SecretManagerProvider(settings=OmniCareSettings(gcp_secret_project_id=None))
    assert (
        local_provider.get_secret("omnicare-gemini-api-key", env_var="GOOGLE_API_KEY")
        == "local-synthetic-test-key"
    )
