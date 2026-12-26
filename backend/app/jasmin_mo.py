"""Strict token-authenticated parser for native Jasmin MO form callbacks."""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from urllib.parse import parse_qs


class JasminMoError(ValueError):
    """Malformed or unauthenticated native Jasmin MO callback."""


@dataclass(frozen=True, slots=True)
class NativeJasminMo:
    from_e164: str
    to_e164: str
    content: str


def parse_native_mo(
    raw: bytes,
    supplied_token: str | None,
    expected_token: str,
) -> NativeJasminMo:
    if not expected_token or len(expected_token) < 32:
        raise JasminMoError("Native Jasmin MO authentication is not configured")
    if not supplied_token or not hmac.compare_digest(supplied_token, expected_token):
        raise JasminMoError("Invalid native Jasmin MO token")
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 16384:
        raise JasminMoError("Invalid native Jasmin MO body size")

    try:
        form = parse_qs(
            raw.decode("utf-8"),
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=32,
            encoding="utf-8",
            errors="strict",
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise JasminMoError("Malformed native Jasmin MO form") from exc

    if any(len(values) != 1 for values in form.values()):
        raise JasminMoError("Duplicate native Jasmin MO fields are not allowed")

    values = {key: items[0] for key, items in form.items()}
    if "token" in values:
        raise JasminMoError("Native Jasmin MO token must be supplied in the query string")
    sender = values.get("from", "").strip()
    destination = values.get("to", "").strip()
    content = values.get("content", "")

    if not sender or len(sender) > 32:
        raise JasminMoError("Missing or invalid native Jasmin MO sender")
    if not destination or len(destination) > 32:
        raise JasminMoError("Missing or invalid native Jasmin MO destination")
    if not content or len(content) > 1530:
        raise JasminMoError("Missing or oversized native Jasmin MO content")

    return NativeJasminMo(sender, destination, content)
