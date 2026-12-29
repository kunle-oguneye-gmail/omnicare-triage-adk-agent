"""Runtime configuration and strategic model routing settings for OmniCare."""

from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel, Field

load_dotenv()


class OmniCareSettings(BaseModel):
    """Typed runtime settings loaded from environment variables."""

    app_name: str = Field(default="omnicare_agent", description="ADK App directory name.")
    fast_model: str = Field(
        default_factory=lambda: os.getenv("OMNICARE_FAST_MODEL", "gemini-3.5-flash-lite"),
        description="Low-latency Gemini Flash-Lite model for intake, lookups, and tool calls.",
    )
    pro_model: str = Field(
        default_factory=lambda: os.getenv("OMNICARE_PRO_MODEL", "gemini-3.8-flash"),
        description="High-reasoning Gemini model for coordination, planning, and critique.",
    )
    session_db_url: str = Field(
        default_factory=lambda: os.getenv(
            "OMNICARE_SESSION_DB_URL",
            "sqlite+aiosqlite:///./data/omnicare_sessions.db",
        ),
        description="SQLAlchemy database URL for ADK DatabaseSessionService.",
    )
    memory_db_path: str = Field(
        default_factory=lambda: os.getenv(
            "OMNICARE_MEMORY_DB_PATH",
            "./data/omnicare_memory.db",
        ),
        description="SQLite path for persistent cross-session customer memory.",
    )
    hitl_refund_threshold_usd: float = Field(
        default=50.0,
        ge=0.0,
        description="Refunds above this USD threshold require explicit human supervisor approval.",
    )
    compaction_interval: int = Field(
        default=6,
        ge=2,
        description="Number of turns/events before ADK history compaction triggers.",
    )
    compaction_overlap: int = Field(
        default=2,
        ge=1,
        description="Recent events preserved across compacted windows for continuity.",
    )
    gcp_secret_project_id: str | None = Field(
        default_factory=lambda: os.getenv("GCP_SECRET_PROJECT_ID") or None,
        description="Optional GCP project hosting Secret Manager secrets.",
    )
    gemini_api_key_secret_name: str = Field(
        default_factory=lambda: os.getenv(
            "GEMINI_API_KEY_SECRET_NAME",
            "omnicare-gemini-api-key",
        ),
        description="Secret Manager secret ID storing the Gemini API key.",
    )
    log_level: str = Field(
        default_factory=lambda: os.getenv("OMNICARE_LOG_LEVEL", "INFO"),
        description="Structured JSON logging threshold.",
    )
    otel_service_name: str = Field(
        default_factory=lambda: os.getenv("OTEL_SERVICE_NAME", "omnicare-triage-adk-agent"),
        description="OpenTelemetry service.name resource attribute.",
    )


@lru_cache(maxsize=1)
def get_settings() -> OmniCareSettings:
    """Return cached runtime settings."""
    return OmniCareSettings()
