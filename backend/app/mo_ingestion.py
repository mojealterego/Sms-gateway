"""Pure validation and SMS segmentation for inbound messages."""
from __future__ import annotations

from typing import Any

from .sms_utils import calculate_segments, is_opt_out_message


class InboundSmsValidationError(ValueError):
    """Inbound SMS body is invalid for the gateway contract."""


def prepare_inbound_sms(content: str) -> dict[str, Any]:
    """Validate content, compute encoding/parts and detect opt-out commands."""
    if not isinstance(content, str) or not content.strip():
        raise InboundSmsValidationError("Inbound SMS content must not be empty")
    content = content.strip()
    if not content:
        raise InboundSmsValidationError("Inbound SMS content must not be empty")
    if len(content) > 1530:
        raise InboundSmsValidationError("Inbound SMS content exceeds 1530 characters")

    calculated = calculate_segments(content)
    if calculated["parts_count"] > 10:
        raise InboundSmsValidationError("Inbound SMS exceeds the 10-part safety limit")

    return {
        **calculated,
        "opted_out": is_opt_out_message(calculated["text"]),
    }
