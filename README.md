# OmniCare Support Triage & Refund Escalation Copilot

[![CI](https://github.com/kunle-oguneye-gmail/omnicare-triage-adk-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/kunle-oguneye-gmail/omnicare-triage-adk-agent/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

> **Track:** Enterprise Agents | **Framework:** Google Agent Development Kit (ADK-Python)  
> **Synthetic Data Notice:** All orders (`ORD-100101`–`ORD-100106`), carrier tracking logs, and store policies are 100% fictional fixtures created solely for demonstration and automated evaluation.

---

## Problem & Solution

- **Problem:** E-commerce contact center agents spend excessive time manually cross-referencing fragmented order histories, shipping logs, and category return policies before deciding whether a customer qualifies for a refund—causing slow handle times, inconsistent policy enforcement, and accidental over-refunds.
- **Solution:** **OmniCare Triage Copilot** is a production-structured multi-agent system built with Google ADK-Python. It runs concurrent order and policy verification sub-agents, enforces strict Pydantic tool schemas with guided error recovery, maintains persistent SQLite sessions with history compaction and non-blocking async memory consolidation, scrubs customer PII prior to logging or persistence, emits structured JSON Intent-vs-Outcome audit logs and OpenTelemetry traces, and enforces an explicit **Human-in-the-Loop (HITL)** supervisor approval stop before authorizing any refund over `$50.00` or on a `high` risk account.

---

## Multi-Agent Architecture & Model Routing

```text
User / Support Rep
   │
   ▼
[OmniCareGovernancePlugin]
   • before_model_callback : Prompt-injection & policy-bypass guardrail
   • after_model_callback  : PII output scrubber
   • before/after_tool     : Structured JSON Intent vs. Outcome logs + OpenTelemetry spans
   • after_agent_callback  : Non-blocking asyncio background memory consolidation
   │
   ▼
omnicare_triage_coordinator  (gemini-3.8-flash — Strategic Reasoning & Routing)
   └──► triage_verification_pipeline  (SequentialAgent)
           ├──► parallel_verification_stage  (ParallelAgent)
           │       ├──► order_lookup_agent      (gemini-3.5-flash-lite) -> lookup_synthetic_order
           │       └──► shipping_tracker_agent  (gemini-3.5-flash-lite) -> check_shipping_delivery_status
           ├──► policy_verifier_agent           (gemini-3.5-flash-lite) -> check_return_policy_window, calculate_refund_eligibility
           ├──► resolution_action_agent         (gemini-3.5-flash-lite) -> create_refund_escalation [HITL > $50 or high-risk]
           ├──► quality_critic_agent            (gemini-3.8-flash)      -> QualityCritiqueOutput self-evaluation guardrail
           └──► response_synthesizer_agent      (gemini-3.8-flash)      -> Final audited customer triage summary
```

---

## AgentOps Code Review Matrix Traceability (19 Criteria)

| Category | Criterion | Implementation Evidence |
| :--- | :--- | :--- |
| **1. Tool & Interface Design** | Comprehensive Tool Docstrings | Google-style docstrings (`Args`, `Returns`) on all 5 tools in [`omnicare_agent/tools.py`](omnicare_agent/tools.py) |
| | Descriptive Naming | Domain-specific names (`lookup_synthetic_order`, `check_shipping_delivery_status`, `check_return_policy_window`, `calculate_refund_eligibility`, `create_refund_escalation`) |
| | Explicit JSON Schemas | Strict Pydantic v2 input/output models (`OrderLookupInput`, `RefundEscalationInput`, `QualityCritiqueOutput`, etc.) in [`omnicare_agent/schemas.py`](omnicare_agent/schemas.py) |
| | Guided Error Handling | All tools catch validation/lookup errors and return `ToolErrorResponse` with actionable `recovery_instruction` |
| **2. Context & Memory** | Robust System Instructions | Structured agent constitution covering role, workflow, HITL rules, and privacy constraints in [`omnicare_agent/prompts.py`](omnicare_agent/prompts.py) |
| | History Compaction | ADK `EventsCompactionConfig` + `ContextCacheConfig` in [`omnicare_agent/agent.py`](omnicare_agent/agent.py) and `HistoryCompactor` in [`omnicare_agent/memory.py`](omnicare_agent/memory.py) |
| | Persistent Session State | ADK `DatabaseSessionService` (`sqlite+aiosqlite`) wired in [`omnicare_agent/memory.py`](omnicare_agent/memory.py) and [`omnicare_agent/runner.py`](omnicare_agent/runner.py) plus `PersistentMemoryStore` |
| | Async Memory Operations | Non-blocking `asyncio.create_task` consolidation in `AsyncMemoryConsolidator` triggered from `after_agent_callback` |
| **3. Orchestration & Logic** | Multi-Agent Patterns | Root Coordinator + `SequentialAgent` + `ParallelAgent` + specialist sub-agents in [`omnicare_agent/agent.py`](omnicare_agent/agent.py) |
| | Strategic Model Routing | `gemini-3.5-flash-lite` for fast lookup/action sub-agents; `gemini-3.8-flash` for coordinator planning and quality critique ([`omnicare_agent/config.py`](omnicare_agent/config.py)) |
| | Guardrails & Policy Plugins | `OmniCareGovernancePlugin` (`BasePlugin`) blocking prompt injections + `quality_critic_agent` self-evaluation ([`omnicare_agent/guardrails.py`](omnicare_agent/guardrails.py)) |
| | Human-in-the-Loop Hooks | Dual-layer HITL stop: `FunctionTool(..., require_confirmation=needs_supervisor_approval)` + `tool_context.request_confirmation(...)` for refunds > `$50` or `high` risk accounts |
| **4. Observability & Tracing** | Structured JSON Logging | `structlog` JSON renderer with ISO timestamps, log level, and trace context in [`omnicare_agent/telemetry.py`](omnicare_agent/telemetry.py) (zero raw `print()`) |
| | Intent vs. Outcome Capture | `before_tool_callback` logs `event="tool_intent"`; `after_tool_callback` logs `event="tool_outcome"` with `latency_ms` |
| | Distributed Tracing | OpenTelemetry `TracerProvider` linking guardrail and tool spans with trace/span IDs injected into JSON logs |
| | PII Redaction | `PIIRedactor` (regex + optional Cloud DLP hook) scrubbing emails, phones, SSNs, cards, and keys across logs, model output, and SQLite memory ([`omnicare_agent/pii.py`](omnicare_agent/pii.py)) |
| **5. Infrastructure & CI/CD** | Automated Evaluation Suites | Golden regression suite in [`eval/golden.evalset.json`](eval/golden.evalset.json) + [`eval/run_eval.py`](eval/run_eval.py), hermetic `pytest` + `BaseLlm` mock tests in [`tests/`](tests/), and [`.github/workflows/ci.yml`](.github/workflows/ci.yml) |
| | Infrastructure as Code | Terraform provisioning GCP APIs, least-privilege SA, Secret Manager, Artifact Registry, and Cloud Run v2 in [`infra/terraform/`](infra/terraform/) + `agents-cli` workflows documented below |
| | Secure Secret Management | `SecretManagerProvider` fetching credentials from Google Cloud Secret Manager with local `.env` fallback ([`omnicare_agent/secrets.py`](omnicare_agent/secrets.py)); zero hardcoded keys |

---

## Quick Start

### 1. Local Installation

```bash
git clone https://github.com/kunle-oguneye-gmail/omnicare-triage-adk-agent.git
cd omnicare-triage-adk-agent
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure Environment Variables (Never Commit `.env`)

```bash
cp .env.example .env
# Option A (Local Gemini API): set GOOGLE_GENAI_USE_VERTEXAI=FALSE and GOOGLE_API_KEY=<your-key>
# Option B (Vertex AI / GCP): set GOOGLE_GENAI_USE_VERTEXAI=TRUE and GOOGLE_CLOUD_PROJECT=<project-id>
```

### 3. Run Locally with `agents-cli`, `adk`, or the Persistent SQLite Runner

```bash
# Inspect project configuration with Google Agents CLI
agents-cli info

# One-off prompt smoke test via Agents CLI
agents-cli run "Check refund eligibility for unopened order ORD-100101"

# Launch interactive ADK web playground
agents-cli playground
# (Or directly via ADK CLI: `adk web .` / `adk run omnicare_agent`)

# Run persistent multi-turn SQLite DatabaseSessionService runner
python -m omnicare_agent.runner "Process a refund for opened_like_new order ORD-100102"
```

---

## Testing & Evaluation

All unit and orchestration tests run 100% hermetically (using `DeterministicMockLlm`, temporary SQLite databases, and OpenTelemetry `InMemorySpanExporter`) with zero API calls:

```bash
# Static lint
ruff check omnicare_agent tests eval

# Hermetic unit + orchestration + guardrail + telemetry tests
pytest -v

# Deterministic golden dataset regression check
python -m eval.run_eval

# Optional live LLM-as-judge ADK evaluation (requires GOOGLE_API_KEY or Vertex AI credentials)
adk eval omnicare_agent eval/golden.evalset.json --config_file_path eval/eval_config.json
# Or via Agents CLI:
agents-cli eval run --evalset eval/golden.evalset.json
```

---

## Infrastructure as Code (Terraform) & Deployment

[`infra/terraform/`](infra/terraform/) provisions the required Google Cloud APIs, a dedicated least-privilege runtime service account, a Google Cloud Secret Manager container (`omnicare-gemini-api-key`), an Artifact Registry repository, and a Cloud Run v2 service referencing the secret dynamically:

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# Edit terraform.tfvars with your GCP project ID and container image URI

terraform init
terraform plan
terraform apply
```

For managed Agent Runtime deployment with `google-agents-cli`:

```bash
# Enhance or deploy directly to Vertex AI Agent Runtime
agents-cli deploy
```

---

## Synthetic Demo Scenarios

| Order ID | Item & Amount | Scenario Demonstrated |
| :--- | :--- | :--- |
| `ORD-100101` | Merino Travel Hoodie (`$34.99`, apparel) | Eligible within 45-day window, under `$50` -> approved directly |
| `ORD-100102` | Studio Headphones (`$189.00`, electronics) | Eligible after 10% restocking fee (`$170.10`) -> **pauses at HITL supervisor gate (`>$50`)** |
| `ORD-100103` | 4K Desk Webcam (`$129.00`, electronics) | Delivered 83 days ago (> 30-day window) -> ineligible |
| `ORD-100104` | Pour-Over Kettle (`$42.50`, high-risk acct) | Eligible under `$50` but `high` risk tier -> **pauses at HITL supervisor gate** |
| `ORD-100105` | Clearance Graphic Tee (`$19.00`, final_sale) | Non-refundable unless `damaged_in_transit` |
| `ORD-100106` | Smart Espresso Scale (`$78.00`, damaged) | Damaged in transit -> fee waived (`$78.00`) -> **pauses at HITL supervisor gate** |
