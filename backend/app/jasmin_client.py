"""Jasmin HTTP API adapter with strict response parsing and safe failure handling."""
from __future__ import annotations

import json
import re
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from typing import Any

import httpx

from .config import reveal_secret, settings
from .sms_utils import map_jasmin_dlr_status


SUCCESS_RE = re.compile(r'^Success\s+"([A-Za-z0-9._:-]{1,128})"$', re.IGNORECASE)
ERROR_RE = re.compile(r'^Error\s+"([^"\r\n]{1,512})"$', re.IGNORECASE)
MESSAGE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class JasminError(RuntimeError):
    """Provider submission failed or returned an unusable response."""


class JasminClient:
    def __init__(
        self,
        *,
        http_transport: httpx.AsyncBaseTransport | None = None,
        timeout: httpx.Timeout | None = None,
    ) -> None:
        self.http_transport = http_transport
        self.timeout = timeout or httpx.Timeout(12.0, connect=3.0)

    @staticmethod
    def _validate_submission(
        to: str,
        source: str,
        content: str,
        coding: int,
        parts_count: int,
        message_uuid: str,
    ) -> None:
        if not re.fullmatch(r"\+?[1-9][0-9]{7,14}", to):
            raise JasminError("Invalid destination address")
        if not re.fullmatch(r"[A-Za-z0-9+_.-]{1,20}", source):
            raise JasminError("Invalid source address")
        if not isinstance(content, str) or not content or len(content) > 1530:
            raise JasminError("SMS content must contain between 1 and 1530 characters")
        if coding not in (0, 8):
            raise JasminError("Unsupported SMPP data_coding; expected GSM7 (0) or UCS2 (8)")
        if not isinstance(parts_count, int) or isinstance(parts_count, bool) or not 1 <= parts_count <= 10:
            raise JasminError("SMS segment count must be between 1 and 10")
        try:
            parsed_uuid = uuid.UUID(str(message_uuid))
        except (ValueError, TypeError, AttributeError) as exc:
            raise JasminError("Invalid internal message identifier") from exc
        if str(parsed_uuid) != str(message_uuid).lower():
            raise JasminError("Internal message identifier must be a canonical UUID")

    @staticmethod
    def _parse_success(body: str) -> list[str]:
        answer = body.strip()
        if not answer or len(answer) > 4096:
            raise JasminError("Jasmin returned an empty or oversized response")

        try:
            parsed: Any = json.loads(answer)
        except (ValueError, TypeError):
            parsed = None

        if isinstance(parsed, dict):
            if parsed.get("status") in {"ERROR", "FAILURE", "REJECTED"} or parsed.get("error"):
                raise JasminError("Jasmin rejected SMS submission")
            ids = parsed.get("message_ids", parsed.get("message_id"))
            if isinstance(ids, str):
                ids = [ids]
            if isinstance(ids, list) and ids:
                normalized = [str(item) for item in ids]
                if all(MESSAGE_ID_RE.fullmatch(item) for item in normalized):
                    return normalized
                raise JasminError("Jasmin returned an invalid message identifier")

        success = SUCCESS_RE.fullmatch(answer)
        if success:
            return [success.group(1)]

        error = ERROR_RE.fullmatch(answer)
        if error:
            # Provider error text may contain PII or internal details. Do not
            # propagate it to API clients or logs.
            raise JasminError("Jasmin rejected SMS submission")

        raise JasminError("Jasmin response did not contain a valid message identifier")

    async def send_sms(
        self,
        to: str,
        source: str,
        body: str,
        parts_count: int,
        *,
        coding: int | None = None,
        message_uuid: str | None = None,
    ) -> list[str]:
        """Submit one logical SMS and return provider correlation IDs.

        Jasmin's normal HTTP /send response is one message ID even for a
        concatenated message. A list is returned only when the provider
        explicitly returns one ID per segment. The caller must not invent
        per-segment IDs from a single provider ID.
        """
        if settings.jasmin_mode == "simulator":
            return ["SIM-" + uuid.uuid4().hex[:20]]

        if coding is None:
            # GSM7 and UCS2 are the only encodings currently accepted by
            # sms_utils; default to UCS2 only when explicitly indicated by
            # the caller's text encoding contract.
            raise JasminError("SMPP data_coding is required for HTTP submissions")
        if message_uuid is None:
            raise JasminError("Internal message UUID is required for HTTP submissions")

        self._validate_submission(to, source, body, coding, parts_count, message_uuid)
        password = reveal_secret(settings.jasmin_password)
        if not settings.jasmin_username or not password:
            raise JasminError("Jasmin HTTP credentials are not configured")

        callback_url = settings.jasmin_dlr_url
        if not callback_url.startswith("https://") and settings.app_env == "production":
            raise JasminError("Jasmin DLR callback must use HTTPS in production")
        callback_parts = urlsplit(callback_url)
        callback_query = dict(parse_qsl(callback_parts.query, keep_blank_values=True))
        if "token" in callback_query:
            raise JasminError("Jasmin DLR callback URL must not contain a preconfigured token")
        callback_query["token"] = reveal_secret(settings.jasmin_dlr_token)
        callback_url = urlunsplit((callback_parts.scheme, callback_parts.netloc,
                                   callback_parts.path, urlencode(callback_query), ""))

        payload = {
            "username": settings.jasmin_username,
            "password": password,
            "to": to.lstrip("+"),
            "from": source.lstrip("+"),
            "content": body,
            "coding": str(coding),
            "dlr": "yes",
            "dlr-url": callback_url,
            "dlr-level": "3",
            "dlr-method": "POST",
            "tags": str(message_uuid),
        }

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                transport=self.http_transport,
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    settings.jasmin_http_url.rstrip("/") + "/send",
                    data=payload,
                )
        except httpx.TimeoutException as exc:
            raise JasminError("Jasmin submission timed out; provider result may be uncertain") from exc
        except httpx.HTTPError as exc:
            raise JasminError("Jasmin submission transport failed") from exc

        if response.status_code != 200:
            raise JasminError(f"Jasmin HTTP submission failed with status {response.status_code}")

        return self._parse_success(response.text)

    @staticmethod
    def canonical_status(value: str) -> str:
        return map_jasmin_dlr_status(value)
