"""Redact callback authentication tokens from HTTP access logs."""
from __future__ import annotations

import logging
import re
from typing import Any


_TOKEN_QUERY_PATTERN = re.compile(
    r"(?i)([?&]token=)[^&\s\"']+"
)


def redact_query_secrets(value: str) -> str:
    """Replace token query values without changing unrelated query parameters."""
    return _TOKEN_QUERY_PATTERN.sub(r"\1[REDACTED]", value)


class QuerySecretRedactionFilter(logging.Filter):
    """Redact URL query tokens carried in Uvicorn access-log arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_query_secrets(record.msg)

        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_query_secrets(value) if isinstance(value, str) else value
                for value in record.args
            )
        elif isinstance(record.args, dict):
            record.args = {
                key: redact_query_secrets(value) if isinstance(value, str) else value
                for key, value in record.args.items()
            }
        return True
