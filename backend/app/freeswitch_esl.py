"""Hardened asynchronous FreeSWITCH ESL originate client."""
from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import suppress

from .config import reveal_secret, settings


PL_E164 = re.compile(r"^\\+48[1-9][0-9]{8}$")
RESTRICTED_POLISH_PREFIXES = ("+4870", "+4880")
MAX_ESL_HEADER_BYTES = 16_384
MAX_ESL_BODY_BYTES = 1_048_576
CONNECT_TIMEOUT_SECONDS = 3.0
FRAME_TIMEOUT_SECONDS = 5.0
ORIGINATE_TIMEOUT_SECONDS = 10.0


class FreeSwitchError(RuntimeError):
    """Safe, non-secret-bearing FreeSWITCH integration error."""


def _validate_eligible_number(value: str) -> None:
    if (
        not isinstance(value, str)
        or not PL_E164.fullmatch(value)
        or value.startswith(RESTRICTED_POLISH_PREFIXES)
    ):
        raise FreeSwitchError("Only eligible Polish E.164 numbers are allowed")


async def _read_esl_frame(reader: asyncio.StreamReader, timeout: float) -> tuple[dict[str, str], str]:
    """Read one ESL header block and its exact Content-Length body."""
    try:
        raw_headers = await asyncio.wait_for(
            reader.readuntil(b"\\n\\n"),
            timeout=timeout,
        )
    except (asyncio.LimitOverrunError, asyncio.IncompleteReadError, asyncio.TimeoutError):
        raise
    if len(raw_headers) > MAX_ESL_HEADER_BYTES:
        raise FreeSwitchError("FreeSWITCH ESL response headers exceed the size limit")

    headers: dict[str, str] = {}
    for raw_line in raw_headers[:-2].splitlines():
        if not raw_line:
            continue
        if b":" not in raw_line:
            raise FreeSwitchError("Malformed FreeSWITCH ESL response header")
        key, value = raw_line.split(b":", 1)
        try:
            name = key.decode("ascii").strip()
            text_value = value.decode("utf-8").strip()
        except UnicodeDecodeError as exc:
            raise FreeSwitchError("Invalid FreeSWITCH ESL response encoding") from exc
        if not name or name in headers:
            raise FreeSwitchError("Duplicate or empty FreeSWITCH ESL response header")
        headers[name] = text_value

    content_length_text = headers.get("Content-Length", "0")
    if not content_length_text.isdecimal():
        raise FreeSwitchError("Invalid FreeSWITCH ESL Content-Length")
    content_length = int(content_length_text)
    if content_length > MAX_ESL_BODY_BYTES:
        raise FreeSwitchError("FreeSWITCH ESL response body exceeds the size limit")
    if content_length:
        body_bytes = await asyncio.wait_for(reader.readexactly(content_length), timeout=timeout)
        try:
            body = body_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FreeSwitchError("Invalid FreeSWITCH ESL response body encoding") from exc
    else:
        body = ""
    return headers, body


class FreeSwitchESL:
    async def originate(self, caller: str, callee: str) -> str:
        # Validate at the integration boundary, even when called outside FastAPI.
        _validate_eligible_number(caller)
        _validate_eligible_number(callee)

        if settings.freeswitch_mode == "simulator":
            return "SIM-CALL-" + str(uuid.uuid4())

        password = reveal_secret(settings.freeswitch_password)
        if not password:
            raise FreeSwitchError("FreeSWITCH ESL password missing")
        if any(char in password for char in "\\r\\n\\x00"):
            raise FreeSwitchError("FreeSWITCH ESL password contains invalid control characters")

        writer: asyncio.StreamWriter | None = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(settings.freeswitch_host, settings.freeswitch_port),
                timeout=CONNECT_TIMEOUT_SECONDS,
            )
            greeting, _ = await _read_esl_frame(reader, FRAME_TIMEOUT_SECONDS)
            if greeting.get("Content-Type") != "auth/request":
                raise FreeSwitchError("Unexpected FreeSWITCH ESL greeting")

            writer.write(("auth " + password + "\\n\\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout=FRAME_TIMEOUT_SECONDS)
            auth_headers, auth_body = await _read_esl_frame(reader, FRAME_TIMEOUT_SECONDS)
            auth_reply = auth_headers.get("Reply-Text", "") or auth_body
            if auth_headers.get("Content-Type") != "command/reply" or not auth_reply.startswith("+OK"):
                raise FreeSwitchError("FreeSWITCH ESL authentication failed")

            call_uuid = uuid.uuid4()
            # Fixed gateway and strictly validated E.164 values prevent ESL command injection.
            command = (
                "api originate {gateway_verified_cli=true,origination_uuid="
                + str(call_uuid)
                + ",origination_caller_id_number="
                + caller
                + ",sip_cid_type=pid}sofia/gateway/pl_carrier/"
                + callee
                + " &park()\\n\\n"
            )
            writer.write(command.encode("ascii"))
            await asyncio.wait_for(writer.drain(), timeout=FRAME_TIMEOUT_SECONDS)
            response_headers, response_body = await _read_esl_frame(
                reader,
                ORIGINATE_TIMEOUT_SECONDS,
            )
            if response_headers.get("Content-Type") != "api/response":
                raise FreeSwitchError("Unexpected FreeSWITCH originate response")
            reply = response_body.strip()
            if not reply.startswith("+OK"):
                # Do not expose raw provider output; it may contain internal details.
                raise FreeSwitchError("FreeSWITCH rejected call originate")
            return "FS-CALL-" + str(call_uuid)
        except FreeSwitchError:
            raise
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError,
                asyncio.LimitOverrunError, ConnectionError) as exc:
            raise FreeSwitchError("FreeSWITCH ESL unavailable, malformed, or timed out") from exc
        finally:
            if writer is not None:
                writer.close()
                with suppress(OSError, RuntimeError, asyncio.TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
