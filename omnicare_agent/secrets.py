"""Secure secret management backed by Google Cloud Secret Manager with env fallback."""

from __future__ import annotations

import os
from typing import Protocol

from omnicare_agent.config import OmniCareSettings, get_settings
from omnicare_agent.telemetry import get_logger

logger = get_logger(__name__)


class SecretClientProtocol(Protocol):
    """Minimal protocol matching google.cloud.secretmanager.SecretManagerServiceClient."""

    def access_secret_version(self, request: dict[str, str]): ...


class SecretManagerProvider:
    """Retrieves runtime credentials from Google Cloud Secret Manager or environment variables.

    Secrets are never hardcoded or written to logs. In cloud deployments where
    `GCP_SECRET_PROJECT_ID` is configured, secrets are pulled dynamically from
    Google Cloud Secret Manager; for local development, environment variables
    loaded from a gitignored `.env` file serve as the fallback.
    """

    def __init__(
        self,
        settings: OmniCareSettings | None = None,
        client: SecretClientProtocol | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._client = client

    def _get_gcp_client(self) -> SecretClientProtocol:
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client

    def get_secret(
        self,
        secret_id: str,
        *,
        env_var: str,
        version: str = "latest",
        required: bool = False,
    ) -> str | None:
        """Fetch a secret from Google Cloud Secret Manager, falling back to `env_var`.

        Args:
            secret_id: Secret Manager secret identifier.
            env_var: Environment variable name used for local development fallback.
            version: Secret version label (default: 'latest').
            required: If True, raises RuntimeError when the secret cannot be resolved.

        Returns:
            Secret string value or None when optional and unset.
        """
        project_id = self._settings.gcp_secret_project_id
        if project_id:
            resource_name = f"projects/{project_id}/secrets/{secret_id}/versions/{version}"
            try:
                response = self._get_gcp_client().access_secret_version(
                    request={"name": resource_name}
                )
                value = response.payload.data.decode("utf-8").strip()
                if value:
                    logger.info(
                        "secret_resolved",
                        source="gcp_secret_manager",
                        secret_id=secret_id,
                        version=version,
                    )
                    return value
            except Exception as exc:
                logger.warning(
                    "secret_manager_fallback",
                    secret_id=secret_id,
                    error_type=type(exc).__name__,
                )

        env_value = os.getenv(env_var)
        if env_value and not env_value.startswith("REPLACE_WITH_"):
            logger.info("secret_resolved", source="environment_variable", env_var=env_var)
            return env_value.strip()

        if required:
            raise RuntimeError(
                f"Required secret '{secret_id}' was not found in Secret Manager "
                f"or environment variable '{env_var}'."
            )
        return None

    def ensure_gemini_api_key(self) -> str | None:
        """Load GOOGLE_API_KEY via Secret Manager when Vertex AI mode is disabled."""
        if os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "FALSE").upper() == "TRUE":
            return None
        key = self.get_secret(
            self._settings.gemini_api_key_secret_name,
            env_var="GOOGLE_API_KEY",
            required=False,
        )
        if key and not os.getenv("GOOGLE_API_KEY"):
            os.environ["GOOGLE_API_KEY"] = key
        return key
