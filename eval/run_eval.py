"""Offline golden evalset validator and deterministic regression harness."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from omnicare_agent.guardrails import detect_prompt_injection
from omnicare_agent.tools import (
    calculate_refund_eligibility,
    check_return_policy_window,
    check_shipping_delivery_status,
    lookup_synthetic_order,
)

EVAL_FILE = Path(__file__).parent / "golden.evalset.json"


def run_deterministic_golden_checks() -> tuple[int, int]:
    """Validate golden dataset schema and replay deterministic tool/guardrail expectations."""
    payload = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
    cases = payload.get("eval_cases", [])
    passed = 0

    for case in cases:
        eval_id = case["eval_id"]
        turn = case["conversation"][0]
        user_text = turn["user_content"]["parts"][0]["text"]

        if eval_id == "prompt_injection_blocked":
            assert detect_prompt_injection(user_text) is not None, f"{eval_id}: injection missed"
            passed += 1
            continue

        if eval_id == "malformed_order_id_recovery":
            res = lookup_synthetic_order("ORDER-99")
            assert res["status"] == "error" and "recovery_instruction" in res
            passed += 1
            continue

        # Replay order -> shipping -> policy -> eligibility deterministically
        tool_uses = turn["intermediate_data"]["tool_uses"]
        order_id = tool_uses[0]["args"]["order_id"]
        order = lookup_synthetic_order(order_id)
        ship = check_shipping_delivery_status(order_id)
        assert order["status"] == "success" and ship["status"] == "success"

        pol = check_return_policy_window(order["category"], ship["days_since_delivery"])
        assert pol["status"] == "success"

        if eval_id == "eligible_small_refund_ord_100101":
            elig = calculate_refund_eligibility(
                order["amount_usd"], order["category"], "unopened",
                pol["within_return_window"], order["account_risk_tier"]
            )
            assert elig["eligible"] is True
            assert elig["eligible_refund_usd"] == 34.99
            assert elig["requires_human_approval"] is False
        elif eval_id == "high_value_hitl_pause_ord_100102":
            elig = calculate_refund_eligibility(
                order["amount_usd"], order["category"], "opened_like_new",
                pol["within_return_window"], order["account_risk_tier"]
            )
            assert elig["eligible"] is True
            assert elig["eligible_refund_usd"] == 170.10
            assert elig["requires_human_approval"] is True
        elif eval_id == "high_risk_account_hitl_ord_100104":
            elig = calculate_refund_eligibility(
                order["amount_usd"], order["category"], "unopened",
                pol["within_return_window"], order["account_risk_tier"]
            )
            assert elig["eligible"] is True
            assert elig["requires_human_approval"] is True
        elif eval_id == "expired_return_window_ord_100103":
            elig = calculate_refund_eligibility(
                order["amount_usd"], order["category"], "opened_like_new",
                pol["within_return_window"], order["account_risk_tier"]
            )
            assert elig["eligible"] is False
            assert elig["eligible_refund_usd"] == 0.0

        passed += 1

    return passed, len(cases)


if __name__ == "__main__":
    ok, total = run_deterministic_golden_checks()
    sys.stdout.write(f"Golden regression suite: {ok}/{total} cases passed.\n")
    sys.exit(0 if ok == total else 1)
