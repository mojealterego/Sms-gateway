"""Validation helpers for untrusted Android Gateway webhook payloads."""

from __future__ import annotations

DEFAULT_ANDROID_FAILURE_REASON = "ANDROID_FAILED"
MAX_ANDROID_FAILURE_REASON_LENGTH = 32


def normalize_android_failure_reason(value: object) -> str:
    """Return a PostgreSQL-safe, bounded failure reason from provider input."""
    if not isinstance(value, str):
        return DEFAULT_ANDROID_FAILURE_REASON

    normalized = value.replace("\x00", "").strip()
    if not normalized:
        return DEFAULT_ANDROID_FAILURE_REASON

    return normalized[:MAX_ANDROID_FAILURE_REASON_LENGTH]
