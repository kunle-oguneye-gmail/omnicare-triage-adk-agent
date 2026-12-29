"""Persistent SQLite Runner entrypoint for interactive multi-turn OmniCare sessions."""

from __future__ import annotations

import asyncio
import sys
import uuid

from google.adk.runners import Runner
from google.genai import types as genai_types

from omnicare_agent.agent import build_omnicare_app
from omnicare_agent.config import get_settings
from omnicare_agent.memory import AsyncMemoryConsolidator, create_persistent_session_service
from omnicare_agent.telemetry import get_logger

logger = get_logger(__name__)


async def run_single_turn(
    prompt: str,
    *,
    user_id: str = "demo_support_rep",
    session_id: str | None = None,
) -> str:
    """Execute one triage turn backed by ADK DatabaseSessionService and async memory."""
    settings = get_settings()
    consolidator = AsyncMemoryConsolidator()
    app = build_omnicare_app(settings=settings, memory_consolidator=consolidator)
    session_service = create_persistent_session_service(settings)
    resolved_session_id = session_id or f"sess-{uuid.uuid4().hex[:8]}"

    existing = await session_service.get_session(
        app_name=settings.app_name,
        user_id=user_id,
        session_id=resolved_session_id,
    )
    if existing is None:
        await session_service.create_session(
            app_name=settings.app_name,
            user_id=user_id,
            session_id=resolved_session_id,
        )

    runner = Runner(app=app, session_service=session_service)
    final_text = ""
    pending_confirmations: list[str] = []
    async for event in runner.run_async(
        user_id=user_id,
        session_id=resolved_session_id,
        new_message=genai_types.Content(
            role="user",
            parts=[genai_types.Part.from_text(text=prompt)],
        ),
    ):
        actions = getattr(event, "actions", None)
        requested = getattr(actions, "requested_tool_confirmations", None) if actions else None
        if requested:
            for conf in requested.values():
                hint = getattr(conf, "hint", None) or "Supervisor approval required."
                pending_confirmations.append(hint)
        if event.is_final_response() and event.content and event.content.parts:
            text_parts = [p.text for p in event.content.parts if p.text]
            if text_parts:
                final_text = "".join(text_parts)

    if not final_text and pending_confirmations:
        final_text = (
            "[PENDING HUMAN-IN-THE-LOOP APPROVAL]\n" + "\n".join(pending_confirmations)
        )

    await consolidator.flush()
    logger.info(
        "runner_turn_complete",
        session_id=resolved_session_id,
        output_len=len(final_text),
        hitl_pending=bool(pending_confirmations),
    )
    return final_text


def main() -> None:
    """CLI entrypoint: `python -m omnicare_agent.runner "Check refund for ORD-100101"`."""
    prompt = " ".join(sys.argv[1:]).strip() or (
        "Customer wants to return unopened order ORD-100101. Check eligibility and process."
    )
    reply = asyncio.run(run_single_turn(prompt))
    sys.stdout.write(reply + "\n")


if __name__ == "__main__":
    main()
