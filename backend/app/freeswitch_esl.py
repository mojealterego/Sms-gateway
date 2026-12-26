import asyncio
import uuid
from .config import settings

class FreeSwitchError(RuntimeError):
    pass

class FreeSwitchESL:
    async def originate(self,caller:str,callee:str)->str:
        if settings.freeswitch_mode=="simulator":
            return "SIM-CALL-"+uuid.uuid4().hex
        if not settings.freeswitch_password:
            raise FreeSwitchError("FreeSWITCH ESL password missing")
        writer=None
        try:
            reader,writer=await asyncio.wait_for(
                asyncio.open_connection(settings.freeswitch_host,settings.freeswitch_port),timeout=3)
            greeting=await asyncio.wait_for(reader.readuntil(b"\n\n"),timeout=3)
            if b"auth/request" not in greeting:
                raise FreeSwitchError("Unexpected ESL greeting")
            writer.write(("auth "+settings.freeswitch_password+"\n\n").encode())
            await writer.drain()
            auth=await asyncio.wait_for(reader.readuntil(b"\n\n"),timeout=3)
            if b"+OK" not in auth:
                raise FreeSwitchError("ESL authentication failed")
            call_uuid=uuid.uuid4()
            command=("api originate {origination_uuid="+str(call_uuid)+",origination_caller_id_number="+caller+
                     ",sip_h_P-Asserted-Identity=<sip:"+caller+"@telco-gateway.local>}"+
                     "sofia/gateway/pl-mobile-primary/"+callee+" &park()\n\n")
            writer.write(command.encode())
            await writer.drain()
            result=await asyncio.wait_for(reader.readuntil(b"\n\n"),timeout=8)
            if b"-ERR" in result:
                raise FreeSwitchError("FreeSWITCH rejected call")
            return "FS-CALL-"+str(call_uuid)
        except (OSError,asyncio.TimeoutError,asyncio.IncompleteReadError) as exc:
            raise FreeSwitchError("FreeSWITCH ESL unavailable or timed out") from exc
        finally:
            if writer:
                writer.close()
                await writer.wait_closed()
