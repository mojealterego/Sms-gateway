"""Strict parser and authentication for native Jasmin form-encoded DLR callbacks."""
from __future__ import annotations

import hmac
import re
from dataclasses import dataclass
from urllib.parse import parse_qs

_FIELD_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_STATUS_RE = re.compile(r"^[A-Za-z0-9_]{1,32}$")
_ERROR_RE = re.compile(r"^[A-Za-z0-9_.:-]{0,64}$")


class JasminDlrError(ValueError):
    """Malformed or unauthenticated native Jasmin DLR."""


@dataclass(frozen=True, slots=True)
class NativeJasminDlr:
    jasmin_id: str
    status: str
    level: int
    connector: str
    smsc_id: str | None
    error: str | None


def parse_native_dlr(raw: bytes, supplied_token: str | None, expected_token: str) -> NativeJasminDlr:
    if not expected_token or len(expected_token) < 32:
        raise JasminDlrError("Native Jasmin DLR authentication is not configured")
    if not supplied_token or not hmac.compare_digest(supplied_token, expected_token):
        raise JasminDlrError("Invalid native Jasmin DLR token")
    if not raw or len(raw) > 16384:
        raise JasminDlrError("Invalid native Jasmin DLR body size")
    try:
        form = parse_qs(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True,
                        max_num_fields=16, encoding="utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError) as exc:
        raise JasminDlrError("Malformed native Jasmin DLR form") from exc
    if any(len(values) != 1 for values in form.values()):
        raise JasminDlrError("Duplicate native Jasmin DLR fields are not allowed")
    values = {key: items[0] for key, items in form.items()}
    jasmin_id = values.get("id", "")
    status = values.get("message_status", "").upper()
    connector = values.get("connector", "")
    level_text = values.get("level", "")
    smsc_id = values.get("id_smsc") or None
    error = values.get("err") or None
    if not _FIELD_RE.fullmatch(jasmin_id) or not _STATUS_RE.fullmatch(status):
        raise JasminDlrError("Missing or invalid native Jasmin DLR identifiers/status")
    if not _FIELD_RE.fullmatch(connector):
        raise JasminDlrError("Missing or invalid native Jasmin DLR connector")
    if level_text not in {"1", "2", "3"}:
        raise JasminDlrError("Unsupported native Jasmin DLR level")
    if smsc_id is not None and not _FIELD_RE.fullmatch(smsc_id):
        raise JasminDlrError("Invalid SMSC message identifier")
    if error is not None and not _ERROR_RE.fullmatch(error):
        raise JasminDlrError("Invalid native Jasmin DLR error code")
    return NativeJasminDlr(jasmin_id, status, int(level_text), connector, smsc_id, error)
