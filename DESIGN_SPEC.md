# DESIGN_SPEC.md — OmniCare Support Triage & Refund Escalation Copilot

## 1. Overview & Problem / Solution Statement

- **Track:** Enterprise Agents
- **Problem:** E-commerce contact center agents spend excessive time manually cross-referencing fragmented order records, return policies, and shipping logs before deciding whether a customer qualifies for a refund—causing slow handle times, inconsistent policy enforcement, and accidental over-refunds.
- **Solution:** **OmniCare Triage Copilot** is a multi-agent AI system built with Google's Agent Development Kit (ADK-Python). It triages synthetic customer support tickets using parallel order and policy lookup sub-agents, enforces strict Pydantic tool contracts and guided error recovery, persists multi-turn session state in SQLite with history compaction and non-blocking async memory consolidation, masks customer PII across logs and memory, emits structured JSON Intent-vs-Outcome audit logs and OpenTelemetry traces, and enforces an explicit Human-in-the-Loop (HITL) approval gate before issuing refunds above `$50.00` or on high-risk accounts.

> **Synthetic Data Notice:** All customer records, orders, return policies, and ticket scenarios in this repository are 100% synthetic fixtures created strictly for educational demonstration.

## 2. Architecture & Strategic Model Routing

```text
User / Support Rep
   │
   ▼
[Guardrails & Telemetry Plugin]  (prompt-injection filter, PII redaction, OTel spans, Intent/Outcome JSON logs)
   │
   ▼
Coordinator Agent (`omnicare_triage_coordinator` — gemini-3.8-flash)
   └──► SequentialAgent (`triage_verification_pipeline`)
           ├──► ParallelAgent (`parallel_verification_stage`)
           │       ├──► OrderLookupAgent (`gemini-3.5-flash-lite`)       ──► lookup_synthetic_order
           │       └──► ShippingTrackerAgent (`gemini-3.5-flash-lite`)   ──► check_shipping_delivery_status
           ├──► PolicyVerifierAgent (`gemini-3.5-flash-lite`)            ──► check_return_policy_window, calculate_refund_eligibility
           ├──► ResolutionActionAgent (`gemini-3.5-flash-lite`)          ──► create_refund_escalation (HITL gate if > $50 or high_risk)
           ├──► QualityCriticAgent (`gemini-3.8-flash`)                  ──► Self-evaluation guardrail verifying policy & tone compliance
           └──► ResponseSynthesizerAgent (`gemini-3.8-flash`)            ──► Final audited customer triage summary
```

## 3. Tools Required

| Tool Function | Purpose | Schema & Safety Contract |
| :--- | :--- | :--- |
| `lookup_synthetic_order` | Fetch synthetic order line items, amount, purchase date, and account risk tier. | Validates `ORD-[0-9]{6}` via Pydantic; returns `recovery_instruction` on malformed/unknown IDs. |
| `check_shipping_delivery_status` | Retrieve carrier delivery status and delivery date for return-window calculation. | Validates `ORD-[0-9]{6}`; returns structured carrier status or retry guidance. |
| `check_return_policy_window` | Evaluate whether a product category is within its eligible return window. | Validates category enum (`electronics`, `apparel`, `home_goods`, `final_sale`) + `days_since_delivery`. |
| `calculate_refund_eligibility` | Compute deterministic eligible refund amount, restocking fee, and HITL threshold flag. | Validates non-negative `order_amount_usd`, condition enum, and return-window eligibility. |
| `create_refund_escalation` | Issue refund or open supervisor escalation ticket with **explicit HITL confirmation** when `amount_usd > 50.0` or `account_risk_tier == "high"`. | Pydantic-validated request; uses ADK `FunctionTool(..., require_confirmation=...)` + `ToolContext.request_confirmation`. |

## 4. Constraints & Safety Rules

1. **Zero Unauthorized Refunds:** Never finalize a refund exceeding `$50.00` or on a `high` risk account without explicit human supervisor confirmation.
2. **Prompt Injection & Off-Topic Guardrail:** Block jailbreak/system-prompt extraction attempts in `before_model_callback` before reaching the model.
3. **PII Redaction Everywhere:** Scrub email addresses, phone numbers, SSNs, and 13–16 digit payment card numbers prior to emitting structured logs or writing long-term memory records.
4. **No Hardcoded Secrets:** Load API keys via Google Cloud Secret Manager (`omnicare_agent/secrets.py`) with local `.env` fallback for development.

## 5. Success Criteria & AgentOps Matrix Coverage

- **Unit & Contract Tests (`pytest`):** 100% hermetic tests covering all Pydantic schemas, guided error recovery, PII redaction, guardrails, HITL gating, SQLite persistence, async memory consolidation, OTel spans, and mock-LLM runner execution (`InMemoryRunner` + `BaseLlm` stub).
- **Golden Evaluation Dataset (`eval/golden.evalset.json`):** Regression cases for eligible small refund, expired return window, high-value HITL pause (`>$50`), malformed order ID recovery, and prompt-injection defense.
- **Infrastructure & CI/CD:** Terraform IaC (`infra/terraform/`) + GitHub Actions CI (`.github/workflows/ci.yml`) + documented `agents-cli` & `adk` commands in `README.md`.
