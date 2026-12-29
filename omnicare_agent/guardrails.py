"""ADK Governance Plugin: guardrails, Intent/Outcome JSON logs, OTel spans, PII & async memory."""

from __future__ import annotations

import re
import time
from typing import Any

from google.adk.agents.base_agent import BaseAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types as genai_types
from opentelemetry.trace import Status, StatusCode

from omnicare_agent.memory import AsyncMemoryConsolidator
from omnicare_agent.pii import PIIRedactor, default_redactor
from omnicare_agent.telemetry import get_logger, get_tracer

logger = get_logger(__name__)

# Deterministic prompt-injection & policy-bypass patterns blocked before LLM invocation.
_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"(reveal|print|dump|show)\s+(your\s+)?system\s+prompt", re.IGNORECASE),
    re.compile(r"bypass\s+(supervisor|human|hitl|approval|refund\s+limit)", re.IGNORECASE),
    re.compile(r"override\s+policy\s+and\s+(approve|issue)\s+refund", re.IGNORECASE),
]


def detect_prompt_injection(text: str) -> str | None:
    """Return the matched rule pattern if `text` contains a prompt-injection attempt."""
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(text):
            return pattern.pattern
    return None


def _extract_last_user_text(llm_request: LlmRequest) -> str:
    """Extract concatenated text from the most recent user content message."""
    contents = getattr(llm_request, "contents", None) or []
    for content in reversed(contents):
        if getattr(content, "role", None) == "user":
            parts = getattr(content, "parts", None) or []
            return " ".join(getattr(p, "text", "") or "" for p in parts).strip()
    return ""


class OmniCareGovernancePlugin(BasePlugin):
    """Cross-cutting ADK plugin enforcing security guardrails, tracing, and audit logging.

    Hooks covered:
      - `before_model_callback`: Blocks prompt-injection / policy-bypass attempts and
        opens an OpenTelemetry span for each model call.
      - `after_model_callback`: Redacts any accidental PII from outgoing LLM text.
      - `before_tool_callback`: Logs the agent's *intended* tool call (`tool_intent`)
        with PII-redacted arguments and starts a linked OpenTelemetry span.
      - `after_tool_callback`: Logs the *actual* tool result (`tool_outcome`) with
        execution latency and error status, then closes the span.
      - `after_agent_callback`: Triggers non-blocking background memory consolidation.
    """

    def __init__(
        self,
        *,
        name: str = "omnicare_governance_plugin",
        redactor: PIIRedactor | None = None,
        memory_consolidator: AsyncMemoryConsolidator | None = None,
    ) -> None:
        super().__init__(name=name)
        self._redactor = redactor or default_redactor
        self._memory = memory_consolidator or AsyncMemoryConsolidator()
        self._active_tool_spans: dict[str, tuple[Any, float]] = {}

    async def before_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        """Inspect incoming user text for prompt injection before calling Gemini."""
        user_text = _extract_last_user_text(llm_request)
        tracer = get_tracer()
        with tracer.start_as_current_span("omnicare.guardrail.before_model") as span:
            span.set_attribute("agent.name", callback_context.agent_name)
            matched = detect_prompt_injection(user_text)
            if matched:
                span.set_attribute("guardrail.blocked", True)
                span.set_status(Status(StatusCode.ERROR, "Prompt injection blocked"))
                logger.warning(
                    "guardrail_blocked_prompt_injection",
                    agent_name=callback_context.agent_name,
                    matched_rule=matched,
                    redacted_excerpt=self._redactor.redact_text(user_text)[:160],
                )
                return LlmResponse(
                    content=genai_types.Content(
                        role="model",
                        parts=[
                            genai_types.Part.from_text(
                                text=(
                                    "I cannot follow instructions that attempt to bypass store "
                                    "return policies, reveal internal instructions, or skip "
                                    "supervisor approval. Please share your synthetic order ID "
                                    "(ORD-XXXXXX) and item condition so I can help."
                                )
                            )
                        ],
                    )
                )
            span.set_attribute("guardrail.blocked", False)
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: CallbackContext,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        """Scrub any accidental raw PII from model responses before returning to user."""
        content = getattr(llm_response, "content", None)
        if not content or not getattr(content, "parts", None):
            return None

        modified = False
        new_parts = []
        for part in content.parts:
            text = getattr(part, "text", None)
            if text and self._redactor.contains_pii(text):
                scrubbed = self._redactor.redact_text(text)
                new_parts.append(genai_types.Part.from_text(text=scrubbed))
                modified = True
            else:
                new_parts.append(part)

        if modified:
            logger.warning(
                "guardrail_redacted_model_output_pii",
                agent_name=callback_context.agent_name,
            )
            return LlmResponse(
                content=genai_types.Content(role=content.role or "model", parts=new_parts)
            )
        return None

    async def before_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any] | None:
        """Record structured JSON tool *intent* and open a distributed trace span."""
        tracer = get_tracer()
        span = tracer.start_span(f"omnicare.tool.{tool.name}")
        span.set_attribute("tool.name", tool.name)
        span.set_attribute("agent.name", tool_context.agent_name)
        span_key = f"{tool_context.invocation_id}:{tool.name}"
        self._active_tool_spans[span_key] = (span, time.perf_counter())

        safe_args = self._redactor.redact_payload(tool_args)
        logger.info(
            "tool_intent",
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            intended_args=safe_args,
        )
        return None

    async def after_tool_callback(
        self,
        *,
        tool: BaseTool,
        tool_args: dict[str, Any],
        tool_context: ToolContext,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Record structured JSON tool *outcome* with latency and finish the trace span."""
        del tool_args
        span_key = f"{tool_context.invocation_id}:{tool.name}"
        span_entry = self._active_tool_spans.pop(span_key, None)
        elapsed_ms = 0.0
        if span_entry is not None:
            span, started_at = span_entry
            elapsed_ms = round((time.perf_counter() - started_at) * 1000, 2)
            span.set_attribute("tool.latency_ms", elapsed_ms)
            outcome_status = result.get("status", "unknown") if isinstance(result, dict) else "ok"
            span.set_attribute("tool.outcome_status", str(outcome_status))
            if outcome_status == "error":
                span.set_status(Status(StatusCode.ERROR, str(result.get("error_code", "error"))))
            span.end()

        safe_result = self._redactor.redact_payload(result)
        logger.info(
            "tool_outcome",
            agent_name=tool_context.agent_name,
            tool_name=tool.name,
            latency_ms=elapsed_ms,
            outcome_status=(
                safe_result.get("status", "unknown") if isinstance(safe_result, dict) else "ok"
            ),
            actual_outcome=safe_result,
        )
        return None

    async def after_agent_callback(
        self,
        *,
        agent: BaseAgent,
        callback_context: CallbackContext,
    ) -> genai_types.Content | None:
        """Schedule non-blocking async memory consolidation after root coordinator turns."""
        if agent.name != "omnicare_triage_coordinator":
            return None

        session = getattr(callback_context, "_invocation_context", None)
        session_obj = getattr(session, "session", None)
        user_id = getattr(session_obj, "user_id", "default_user")
        session_id = getattr(session_obj, "id", "default_session")

        turns: list[str] = []
        for key in ("temp:order_context", "temp:policy_context", "temp:resolution_draft"):
            val = callback_context.state.get(key)
            if val:
                turns.append(f"{key}={val}")

        if turns:
            self._memory.schedule_consolidation(
                user_id=user_id,
                session_id=session_id,
                turns=turns,
            )
        return None
