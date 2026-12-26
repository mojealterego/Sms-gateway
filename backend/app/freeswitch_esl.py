"""Hardened asynchronous FreeSWITCH ESL originate client."""
from __future__ import annotations

import asyncio
import re
import uuid
from contextlib import suppress

from .config import reveal_secret, settings


PL_E164 = re.compile(r"^\+48[1-9][0-9]{8}$")
RESTRICTED_POLISH_PREFIXES = ("+4870", "+4880")
SAFE_EXTENSION = re.compile(r"^[A-Za-z0-9_.-]{2,64}$")
SAFE_TRUNK_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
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


def _validate_extension(value: str) -> None:
    if not isinstance(value, str) or not SAFE_EXTENSION.fullmatch(value):
        raise FreeSwitchError("Invalid SIP agent extension")
    if value not in settings.sip_allowed_agent_extensions_list:
        raise FreeSwitchError("SIP agent extension is not enabled for this gateway")


def _validate_trunk_id(value: str) -> None:
    if not isinstance(value, str) or not SAFE_TRUNK_ID.fullmatch(value):
        raise FreeSwitchError("Invalid SIP trunk identifier")
    if value not in settings.sip_allowed_trunks_list:
        raise FreeSwitchError("SIP trunk is not enabled for this gateway")


def _validate_sip_domain(value: str) -> None:
    if not isinstance(value, str) or len(value) > 253:
        raise FreeSwitchError("Invalid SIP domain")
    labels = value.rstrip(".").split(".")
    if not labels or any(
        not label
        or len(label) > 63
        or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
        for label in labels
    ):
        raise FreeSwitchError("Invalid SIP domain")


async def _read_esl_frame(reader: asyncio.StreamReader, timeout: float) -> tuple[dict[str, str], str]:
    """Read one ESL header block and its exact Content-Length body."""
    raw_headers = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=timeout)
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
    async def _execute_originate(self, call_uuid: uuid.UUID, command: str) -> str:
        password = reveal_secret(settings.freeswitch_password)
        if not password:
            raise FreeSwitchError("FreeSWITCH ESL password missing")
        if any(char in password for char in "\r\n\x00"):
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

            writer.write(("auth " + password + "\n\n").encode("utf-8"))
            await asyncio.wait_for(writer.drain(), timeout=FRAME_TIMEOUT_SECONDS)
            auth_headers, auth_body = await _read_esl_frame(reader, FRAME_TIMEOUT_SECONDS)
            auth_reply = auth_headers.get("Reply-Text", "") or auth_body
            if auth_headers.get("Content-Type") != "command/reply" or not auth_reply.startswith("+OK"):
                raise FreeSwitchError("FreeSWITCH ESL authentication failed")

            writer.write(command.encode("ascii"))
            await asyncio.wait_for(writer.drain(), timeout=FRAME_TIMEOUT_SECONDS)
            response_headers, response_body = await _read_esl_frame(reader, ORIGINATE_TIMEOUT_SECONDS)
            if response_headers.get("Content-Type") != "api/response":
                raise FreeSwitchError("Unexpected FreeSWITCH originate response")
            if not response_body.strip().startswith("+OK"):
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

    async def originate(self, caller: str, callee: str) -> str:
        """Originate a verified caller ID directly to the configured carrier gateway."""
        _validate_eligible_number(caller)
        _validate_eligible_number(callee)
        call_uuid = call_uuid or uuid.uuid4()
        if not isinstance(call_uuid, uuid.UUID):
            raise FreeSwitchError("Invalid call UUID")
        if settings.freeswitch_mode == "simulator":
            return "SIM-CALL-" + str(call_uuid)

        command = (
            "api originate {gateway_verified_cli=true,origination_uuid="
            + str(call_uuid)
            + ",origination_caller_id_number="
            + caller
            + ",sip_cid_type=pid}sofia/gateway/pl_carrier/"
            + callee
            + " &park()\n\n"
        )
        return await self._execute_originate(call_uuid, command)

    async def originate_click_to_call(
        self,
        caller: str,
        callee: str,
        agent_ext: str,
        sip_trunk_id: str,
        *,
        record: bool = False,
        call_uuid: uuid.UUID | None = None,
    ) -> str:
        """Call the authorized agent first, then bridge that channel to the carrier."""
        _validate_eligible_number(caller)
        _validate_eligible_number(callee)
        _validate_extension(agent_ext)
        _validate_trunk_id(sip_trunk_id)
        _validate_sip_domain(settings.sip_domain)
        if record:
            raise FreeSwitchError(
                "Call recording is disabled until consent, participant notice, access control and retention are implemented"
            )

        call_uuid = uuid.uuid4()
        if settings.freeswitch_mode == "simulator":
            return "SIM-CALL-" + str(call_uuid)

        exported_vars = (
            "origination_caller_id_number,effective_caller_id_number,"
            "sip_cid_type,gateway_verified_cli"
        )
        variables = (
            "gateway_verified_cli=true,"
            "origination_uuid=" + str(call_uuid) + ","
            "origination_caller_id_number=" + caller + ","
            "effective_caller_id_number=" + caller + ","
            "sip_cid_type=pid,"
            "absolute_codec_string='PCMA,PCMU',"
            "hangup_after_bridge=true,"
            "export_vars=\'" + exported_vars + "\'"
        )
        target = (
            "user/" + agent_ext + "@" + settings.sip_domain
            + " &bridge(sofia/gateway/" + sip_trunk_id + "/" + callee + ")"
        )
        command = "api originate {" + variables + "}" + target + "\n\n"
        return await self._execute_originate(call_uuid, command)
