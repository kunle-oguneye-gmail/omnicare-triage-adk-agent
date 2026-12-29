"""Multi-agent ADK orchestration and App entrypoint for OmniCare Triage Copilot."""

from __future__ import annotations

from google.adk.agents import LlmAgent, ParallelAgent, SequentialAgent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps import App
from google.adk.models import BaseLlm
from google.genai import types as genai_types

from omnicare_agent.config import OmniCareSettings, get_settings
from omnicare_agent.guardrails import OmniCareGovernancePlugin
from omnicare_agent.memory import AsyncMemoryConsolidator, create_compaction_config
from omnicare_agent.prompts import (
    COORDINATOR_CONSTITUTION,
    ORDER_LOOKUP_INSTRUCTION,
    POLICY_VERIFIER_INSTRUCTION,
    QUALITY_CRITIC_INSTRUCTION,
    RESOLUTION_ACTION_INSTRUCTION,
    RESPONSE_SYNTHESIZER_INSTRUCTION,
    SHIPPING_TRACKER_INSTRUCTION,
)
from omnicare_agent.schemas import QualityCritiqueOutput
from omnicare_agent.secrets import SecretManagerProvider
from omnicare_agent.telemetry import configure_observability
from omnicare_agent.tools import (
    lookup_order_tool,
    refund_eligibility_tool,
    refund_escalation_tool,
    return_policy_tool,
    shipping_status_tool,
)


def create_order_lookup_agent(model: str | BaseLlm) -> LlmAgent:
    """Fast-tier specialist retrieving synthetic order details."""
    return LlmAgent(
        name="order_lookup_agent",
        model=model,
        description="Retrieves verified synthetic order details by order ID.",
        instruction=ORDER_LOOKUP_INSTRUCTION,
        tools=[lookup_order_tool],
        output_key="temp:order_context",
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
    )


def create_shipping_tracker_agent(model: str | BaseLlm) -> LlmAgent:
    """Fast-tier specialist retrieving carrier delivery status in parallel with order lookup."""
    return LlmAgent(
        name="shipping_tracker_agent",
        model=model,
        description="Retrieves synthetic carrier tracking and days since delivery.",
        instruction=SHIPPING_TRACKER_INSTRUCTION,
        tools=[shipping_status_tool],
        output_key="temp:shipping_context",
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
    )


def create_policy_verifier_agent(model: str | BaseLlm) -> LlmAgent:
    """Fast-tier specialist checking return-window rules and refund math."""
    return LlmAgent(
        name="policy_verifier_agent",
        model=model,
        description=(
            "Checks category return-window policies and calculates exact refund eligibility."
        ),
        instruction=POLICY_VERIFIER_INSTRUCTION,
        tools=[return_policy_tool, refund_eligibility_tool],
        output_key="temp:policy_context",
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
    )


def create_resolution_action_agent(model: str | BaseLlm) -> LlmAgent:
    """Fast-tier action specialist executing eligible refunds behind the HITL gate."""
    return LlmAgent(
        name="resolution_action_agent",
        model=model,
        description="Executes eligible refunds or opens HITL supervisor escalations when required.",
        instruction=RESOLUTION_ACTION_INSTRUCTION,
        tools=[refund_escalation_tool],
        output_key="temp:resolution_draft",
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.1),
    )


def create_quality_critic_agent(model: str | BaseLlm) -> LlmAgent:
    """High-reasoning critic verifying policy accuracy, PII safety, and HITL compliance."""
    return LlmAgent(
        name="quality_critic_agent",
        model=model,
        description=(
            "Audits proposed resolutions for policy accuracy, PII hygiene, and HITL compliance."
        ),
        instruction=QUALITY_CRITIC_INSTRUCTION,
        output_schema=QualityCritiqueOutput,
        output_key="temp:quality_critique",
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.0),
    )


def create_response_synthesizer_agent(model: str | BaseLlm) -> LlmAgent:
    """High-reasoning synthesizer formatting the audited customer triage response."""
    return LlmAgent(
        name="response_synthesizer_agent",
        model=model,
        description="Synthesizes verified order, policy, resolution, and critic audit outputs.",
        instruction=RESPONSE_SYNTHESIZER_INSTRUCTION,
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.2),
    )


def build_omnicare_root_agent(
    *,
    settings: OmniCareSettings | None = None,
    fast_model: str | BaseLlm | None = None,
    pro_model: str | BaseLlm | None = None,
) -> LlmAgent:
    """Compose the full OmniCare multi-agent hierarchy with strategic two-tier routing.

    Args:
        settings: Optional runtime settings override.
        fast_model: Optional fast-tier model override (supports BaseLlm mock in hermetic tests).
        pro_model: Optional reasoning-tier model override (supports BaseLlm mock in hermetic tests).

    Returns:
        Configured root Coordinator `LlmAgent`.
    """
    cfg = settings or get_settings()
    resolved_fast: str | BaseLlm = fast_model if fast_model is not None else cfg.fast_model
    resolved_pro: str | BaseLlm = pro_model if pro_model is not None else cfg.pro_model

    parallel_verification = ParallelAgent(
        name="parallel_verification_stage",
        description=(
            "Concurrently retrieves synthetic order details and carrier delivery status."
        ),
        sub_agents=[
            create_order_lookup_agent(resolved_fast),
            create_shipping_tracker_agent(resolved_fast),
        ],
    )

    verification_and_resolution_pipeline = SequentialAgent(
        name="triage_verification_pipeline",
        description=(
            "Runs parallel order+shipping lookup, deterministic policy verification, "
            "HITL-gated refund execution, quality critique, and final response synthesis."
        ),
        sub_agents=[
            parallel_verification,
            create_policy_verifier_agent(resolved_fast),
            create_resolution_action_agent(resolved_fast),
            create_quality_critic_agent(resolved_pro),
            create_response_synthesizer_agent(resolved_pro),
        ],
    )

    return LlmAgent(
        name="omnicare_triage_coordinator",
        model=resolved_pro,
        description="Root OmniCare support triage coordinator orchestrating specialist sub-agents.",
        instruction=COORDINATOR_CONSTITUTION,
        sub_agents=[verification_and_resolution_pipeline],
        generate_content_config=genai_types.GenerateContentConfig(temperature=0.2),
    )


def build_omnicare_app(
    *,
    settings: OmniCareSettings | None = None,
    fast_model: str | BaseLlm | None = None,
    pro_model: str | BaseLlm | None = None,
    memory_consolidator: AsyncMemoryConsolidator | None = None,
) -> App:
    """Create the ADK `App` with root_agent, governance plugin, compaction, and context cache."""
    cfg = settings or get_settings()
    configure_observability()
    SecretManagerProvider(cfg).ensure_gemini_api_key()

    coordinator = build_omnicare_root_agent(
        settings=cfg,
        fast_model=fast_model,
        pro_model=pro_model,
    )
    governance_plugin = OmniCareGovernancePlugin(memory_consolidator=memory_consolidator)

    return App(
        name=cfg.app_name,
        root_agent=coordinator,
        plugins=[governance_plugin],
        events_compaction_config=create_compaction_config(cfg),
        context_cache_config=ContextCacheConfig(
            min_tokens=2048,
            ttl_seconds=1800,
            cache_intervals=10,
        ),
    )


# Default ADK discovery exports (`adk run omnicare_agent`, `agents-cli run`, `adk eval`).
app = build_omnicare_app()
root_agent = app.root_agent
