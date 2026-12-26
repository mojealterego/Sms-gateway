import asyncio
import re
import uuid

from .config import reveal_secret,settings


PL_E164 = re.compile(r"^\+48[1-9][0-9]{8}$")
RESTRICTED_POLISH_PREFIXES = ("+4870", "+4880")


class FreeSwitchError(RuntimeError):
    pass


def _validate_eligible_number(value: str) -> None:
    if (
        not isinstance(value, str)
        or not PL_E164.fullmatch(value)
        or value.startswith(RESTRICTED_POLISH_PREFIXES)
    ):
        raise FreeSwitchError("Only eligible Polish E.164 numbers are allowed")


class FreeSwitchESL:
    async def originate(self, caller: str, callee: str) -> str:
        # Keep the domain boundary safe even when the class is called outside
        # the FastAPI request model. Never interpolate unchecked input into ESL.
        _validate_eligible_number(caller)
        _validate_eligible_number(callee)

        if settings.freeswitch_mode == "simulator":
            return "SIM-CALL-" + str(uuid.uuid4())

        password = reveal_secret(settings.freeswitch_password)
        if not password:
            raise FreeSwitchError("FreeSWITCH ESL password missing")
        if "\r" in password or "\n" in password:
            raise FreeSwitchError("FreeSWITCH ESL password contains invalid control characters")

        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(settings.freeswitch_host, settings.freeswitch_port),
                timeout=3,
            )
            greeting = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=3)
            if b"auth/request" not in greeting:
                raise FreeSwitchError("Unexpected ESL greeting")

            writer.write(("auth " + password + "\n\n").encode())
            await writer.drain()
            auth = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=3)
            if b"+OK" not in auth:
                raise FreeSwitchError("ESL authentication failed")

            call_uuid = uuid.uuid4()
            command = (
                "api originate {gateway_verified_cli=true,origination_uuid="
                + str(call_uuid)
                + ",origination_caller_id_number="
                + caller
                + ",sip_cid_type=pid}sofia/gateway/pl_carrier/"
                + callee
                + " &park()\n\n"
            )
            writer.write(command.encode())
            await writer.drain()
            result = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=8)
            if b"-ERR" in result:
                raise FreeSwitchError("FreeSWITCH rejected call")
            return "FS-CALL-" + str(call_uuid)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
            raise FreeSwitchError("FreeSWITCH ESL unavailable or timed out") from exc
        finally:
            if writer:
                writer.close()
                await writer.wait_closed()
