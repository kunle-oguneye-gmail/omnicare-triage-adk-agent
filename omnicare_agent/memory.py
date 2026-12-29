"""Persistent SQLite session/memory storage, history compaction, and async consolidation."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.adk.apps.app import EventsCompactionConfig
from google.adk.sessions import DatabaseSessionService

from omnicare_agent.config import OmniCareSettings, get_settings
from omnicare_agent.pii import PIIRedactor, default_redactor
from omnicare_agent.telemetry import get_logger

logger = get_logger(__name__)


def create_persistent_session_service(
    settings: OmniCareSettings | None = None,
) -> DatabaseSessionService:
    """Create an ADK DatabaseSessionService backed by persistent SQLite/SQL storage.

    Ensures parent directories exist for local SQLite URLs so multi-turn state
    survives process restarts rather than relying solely on volatile in-memory state.
    """
    cfg = settings or get_settings()
    db_url = cfg.session_db_url
    if db_url.startswith("sqlite"):
        raw_path = db_url.split("///", maxsplit=1)[-1]
        if raw_path and raw_path != ":memory:":
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
    return DatabaseSessionService(db_url=db_url)


def create_compaction_config(
    settings: OmniCareSettings | None = None,
) -> EventsCompactionConfig:
    """Build ADK EventsCompactionConfig for sliding-window context bloat management."""
    cfg = settings or get_settings()
    return EventsCompactionConfig(
        compaction_interval=cfg.compaction_interval,
        overlap_size=cfg.compaction_overlap,
        token_threshold=4000,
        event_retention_size=4,
    )


class HistoryCompactor:
    """Deterministic sliding-window & token-budget history compactor.

    Complements ADK's `EventsCompactionConfig` when summarizing long ticket histories
    for persistent customer memory without exceeding context limits.
    """

    def __init__(self, max_chars: int = 1200, keep_recent: int = 4) -> None:
        self.max_chars = max_chars
        self.keep_recent = keep_recent

    def compact(self, turns: list[str]) -> str:
        """Compress older conversation turns while preserving the most recent `keep_recent`."""
        if not turns:
            return ""
        if len(turns) <= self.keep_recent:
            joined = " | ".join(t.strip() for t in turns if t.strip())
            return joined[: self.max_chars]

        older = turns[: -self.keep_recent]
        recent = turns[-self.keep_recent :]
        older_digest = f"[Compacted {len(older)} earlier turns: " + "; ".join(
            t.strip()[:80] for t in older if t.strip()
        )
        older_digest = older_digest[: self.max_chars // 2] + "]"
        recent_block = " | ".join(t.strip() for t in recent if t.strip())
        combined = f"{older_digest} || Recent: {recent_block}"
        return combined[: self.max_chars]


class PersistentMemoryStore:
    """SQLite-backed cross-session memory store with mandatory pre-write PII redaction."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        redactor: PIIRedactor | None = None,
    ) -> None:
        cfg = get_settings()
        self.db_path = Path(db_path or cfg.memory_db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._redactor = redactor or default_redactor
        self._init_schema()

    def _init_schema(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS customer_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_user ON customer_memories (user_id)"
            )

    def save_memory(self, *, user_id: str, session_id: str, summary: str) -> int:
        """Scrub PII and persist a consolidated memory record to SQLite."""
        sanitized = self._redactor.redact_text(summary)
        timestamp = datetime.now(UTC).isoformat()
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                """
                INSERT INTO customer_memories (user_id, session_id, summary, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, session_id, sanitized, timestamp),
            )
            row_id = int(cursor.lastrowid or 0)
        logger.info(
            "memory_persisted",
            user_id=user_id,
            session_id=session_id,
            memory_id=row_id,
            summary_len=len(sanitized),
        )
        return row_id

    def fetch_recent_memories(self, user_id: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Retrieve the most recent consolidated memories for `user_id`."""
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT id, user_id, session_id, summary, created_at
                FROM customer_memories
                WHERE user_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]


class AsyncMemoryConsolidator:
    """Schedules non-blocking background asyncio tasks to compact and store session memory.

    Prevents expensive summarization and DB I/O from blocking interactive agent turns.
    """

    def __init__(
        self,
        store: PersistentMemoryStore | None = None,
        compactor: HistoryCompactor | None = None,
    ) -> None:
        self.store = store or PersistentMemoryStore()
        self.compactor = compactor or HistoryCompactor()
        self._pending_tasks: set[asyncio.Task[Any]] = set()

    def schedule_consolidation(
        self,
        *,
        user_id: str,
        session_id: str,
        turns: list[str],
    ) -> asyncio.Task[int] | None:
        """Fire a non-blocking background asyncio Task to compact and persist memory."""
        if not turns:
            return None

        async def _worker() -> int:
            compacted = self.compactor.compact(turns)
            return await asyncio.to_thread(
                self.store.save_memory,
                user_id=user_id,
                session_id=session_id,
                summary=compacted,
            )

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Synchronous caller fallback without an active loop.
            compacted = self.compactor.compact(turns)
            self.store.save_memory(user_id=user_id, session_id=session_id, summary=compacted)
            return None

        task = loop.create_task(_worker(), name=f"memory-consolidate-{session_id}")
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        logger.info("async_memory_scheduled", user_id=user_id, session_id=session_id)
        return task

    async def flush(self) -> None:
        """Await all in-flight background memory tasks (for graceful shutdown or tests)."""
        if self._pending_tasks:
            await asyncio.gather(*list(self._pending_tasks), return_exceptions=True)
