"""Hermetic tests for SQLite sessions, compaction, async memory, JSON logs, and OpenTelemetry."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from omnicare_agent.config import OmniCareSettings
from omnicare_agent.guardrails import OmniCareGovernancePlugin
from omnicare_agent.memory import (
    AsyncMemoryConsolidator,
    HistoryCompactor,
    PersistentMemoryStore,
    create_persistent_session_service,
)
from omnicare_agent.telemetry import configure_observability, get_logger


@pytest.mark.asyncio
async def test_database_session_service_persists_across_reads(tmp_path: Path) -> None:
    db_file = tmp_path / "sessions.db"
    settings = OmniCareSettings(session_db_url=f"sqlite+aiosqlite:///{db_file}")
    service = create_persistent_session_service(settings)

    created = await service.create_session(
        app_name="omnicare_agent",
        user_id="user-1",
        session_id="sess-persist-1",
        state={"user:preferred_channel": "chat"},
    )
    assert created.id == "sess-persist-1"
    assert db_file.exists()

    fetched = await service.get_session(
        app_name="omnicare_agent",
        user_id="user-1",
        session_id="sess-persist-1",
    )
    assert fetched is not None
    assert fetched.state["user:preferred_channel"] == "chat"


def test_history_compactor_preserves_recent_turns_within_budget() -> None:
    compactor = HistoryCompactor(max_chars=300, keep_recent=2)
    turns = [f"Turn {i}: customer checked order ORD-10010{i}" for i in range(1, 8)]
    compacted = compactor.compact(turns)
    assert "[Compacted 5 earlier turns:" in compacted
    assert "Turn 7" in compacted
    assert len(compacted) <= 300


@pytest.mark.asyncio
async def test_async_memory_consolidator_redacts_pii_and_persists(tmp_path: Path) -> None:
    store = PersistentMemoryStore(db_path=tmp_path / "memory.db")
    consolidator = AsyncMemoryConsolidator(store=store)

    task = consolidator.schedule_consolidation(
        user_id="cust-9001",
        session_id="sess-async-1",
        turns=[
            "Customer email is secret.buyer@example.com with phone 555-867-5309.",
            "Approved $34.99 refund for ORD-100101.",
        ],
    )
    assert task is not None
    await consolidator.flush()

    memories = store.fetch_recent_memories("cust-9001")
    assert len(memories) == 1
    assert "secret.buyer@example.com" not in memories[0]["summary"]
    assert "555-867-5309" not in memories[0]["summary"]
    assert "[REDACTED_EMAIL]" in memories[0]["summary"]
    assert "[REDACTED_PHONE]" in memories[0]["summary"]


@pytest.mark.asyncio
async def test_governance_plugin_emits_intent_outcome_json_logs_and_otel_spans(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    exporter = InMemorySpanExporter()
    configure_observability(span_exporter=exporter, force=True)

    store = PersistentMemoryStore(db_path=tmp_path / "mem_obs.db")
    plugin = OmniCareGovernancePlugin(memory_consolidator=AsyncMemoryConsolidator(store=store))

    stub_tool = SimpleNamespace(name="lookup_synthetic_order")
    stub_ctx = SimpleNamespace(invocation_id="inv-obs-1", agent_name="order_lookup_agent")

    await plugin.before_tool_callback(
        tool=stub_tool,  # type: ignore[arg-type]
        tool_args={"order_id": "ORD-100101", "email": "leak@example.com"},
        tool_context=stub_ctx,  # type: ignore[arg-type]
    )
    await plugin.after_tool_callback(
        tool=stub_tool,  # type: ignore[arg-type]
        tool_args={"order_id": "ORD-100101"},
        tool_context=stub_ctx,  # type: ignore[arg-type]
        result={"status": "success", "order_id": "ORD-100101"},
    )

    # Verify OpenTelemetry span recorded tool name & latency
    spans = exporter.get_finished_spans()
    assert any(s.name == "omnicare.tool.lookup_synthetic_order" for s in spans)

    # Verify structured JSON logs recorded both tool_intent & tool_outcome with PII scrubbed
    out_lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip().startswith("{")]
    parsed = [json.loads(ln) for ln in out_lines]
    events = {entry.get("event") for entry in parsed}
    assert "tool_intent" in events
    assert "tool_outcome" in events
    assert all("leak@example.com" not in json.dumps(entry) for entry in parsed)


def test_structured_json_logger_never_emits_raw_pii(capsys: pytest.CaptureFixture[str]) -> None:
    configure_observability(force=True)
    log = get_logger("test_pii_logger")
    log.info("customer_note", raw="Email bob@example.org SSN 999-88-7777")
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip().startswith("{")]
    assert len(lines) >= 1
    payload = json.loads(lines[-1])
    assert "bob@example.org" not in payload["raw"]
    assert "999-88-7777" not in payload["raw"]
