"""PII redaction pipeline for logs, tool traces, and persistent memory writes."""

from __future__ import annotations

import re
from typing import Any

# Ordered rules: more specific tokens/cards/SSNs before general phone numbers.
_PII_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "api_key",
        re.compile(r"\b(?:AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z]{16,})\b"),
        "[REDACTED_SECRET]",
    ),
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "ssn",
        re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
        "[REDACTED_SSN]",
    ),
    (
        "credit_card",
        re.compile(r"\b(?:\d[ \-]?){13,16}\b"),
        "[REDACTED_CARD]",
    ),
    (
        "phone",
        re.compile(r"(?:\+?1[\s.\-]?)?\(?\d{3}\)?[\s.\-]\d{3}[\s.\-]\d{4}\b"),
        "[REDACTED_PHONE]",
    ),
]


class PIIRedactor:
    """Scrubs sensitive PII and credential patterns from text and nested payloads.

    Supports deterministic local regex redaction out of the box and can optionally
    delegate to Google Cloud Sensitive Data Protection (Cloud DLP) when enabled
    in a Google Cloud project.
    """

    def __init__(self, *, use_cloud_dlp: bool = False, gcp_project_id: str | None = None) -> None:
        self._use_cloud_dlp = use_cloud_dlp and bool(gcp_project_id)
        self._gcp_project_id = gcp_project_id

    def redact_text(self, text: str) -> str:
        """Return `text` with emails, phones, SSNs, card numbers, and secrets masked."""
        if not text:
            return text
        cleaned = text
        for _, pattern, replacement in _PII_RULES:
            cleaned = pattern.sub(replacement, cleaned)
        if self._use_cloud_dlp and self._gcp_project_id:
            cleaned = self._redact_via_cloud_dlp(cleaned)
        return cleaned

    def redact_payload(self, value: Any) -> Any:
        """Recursively scrub PII from strings, mappings, lists, and tuples."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {k: self.redact_payload(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_payload(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_payload(item) for item in value)
        return value

    def contains_pii(self, text: str) -> bool:
        """Return True if any configured PII pattern matches `text`."""
        return any(pattern.search(text) for _, pattern, _ in _PII_RULES)

    def _redact_via_cloud_dlp(self, text: str) -> str:
        """Optional Google Cloud DLP de-identification hook for cloud deployments."""
        try:
            from google.cloud import dlp_v2

            dlp_client = dlp_v2.DlpServiceClient()
            parent = f"projects/{self._gcp_project_id}"
            response = dlp_client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": {
                        "info_type_transformations": {
                            "transformations": [
                                {"primitive_transformation": {"replace_with_info_type_config": {}}}
                            ]
                        }
                    },
                    "inspect_config": {
                        "info_types": [
                            {"name": "EMAIL_ADDRESS"},
                            {"name": "PHONE_NUMBER"},
                            {"name": "CREDIT_CARD_NUMBER"},
                            {"name": "US_SOCIAL_SECURITY_NUMBER"},
                        ]
                    },
                    "item": {"value": text},
                }
            )
            return response.item.value
        except Exception:
            # Regex redaction already ran; never fail closed into unredacted output.
            return text


default_redactor = PIIRedactor()
