import json
import re
import uuid
import httpx
from .config import reveal_secret,settings

class JasminError(RuntimeError):
    pass

class JasminClient:
    async def send_sms(self,to:str,source:str,body:str,parts_count:int)->list[str]:
        if settings.jasmin_mode=="simulator":
            root="SIM-"+uuid.uuid4().hex[:20]
            return [root+"-"+str(index+1) for index in range(parts_count)]
        password=reveal_secret(settings.jasmin_password)
        if not settings.jasmin_username or not password:
            raise JasminError("Jasmin HTTP credentials are not configured")
        data={"username":settings.jasmin_username,"password":password,
              "to":to,"from":source,"content":body,"dlr":"yes","dlr-level":"3",
              "dlr-method":"POST","dlr-url":settings.jasmin_dlr_url}
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(12.0,connect=3.0)) as client:
                response=await client.post(settings.jasmin_http_url.rstrip("/")+"/send",data=data)
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise JasminError("Jasmin submission failed") from exc
        answer=response.text.strip()
        if not answer or answer.lower().startswith(("error","failure")):
            raise JasminError("Jasmin rejected SMS submission")
        try:
            parsed=response.json()
            ids=parsed.get("message_ids") or parsed.get("message_id")
            if isinstance(ids,str):
                ids=[ids]
            if isinstance(ids,list) and ids:
                return [str(item) for item in ids]
        except ValueError:
            pass
        match=re.search(r'"([A-Za-z0-9._:-]{3,128})"',answer)
        if not match:
            raise JasminError("Jasmin response has no message identifier")
        return [match.group(1)]

    @staticmethod
    def canonical_status(value:str)->str:
        statuses={"DELIVERED":"DELIVRD","DELIVRD":"DELIVRD","ACCEPTD":"ENROUTE","ENROUTE":"ENROUTE",
                  "EXPIRED":"EXPIRED","UNDELIV":"UNDELIV","REJECTD":"UNDELIV","DELETED":"UNDELIV"}
        return statuses.get(value.strip().upper(),"UNKNOWN")
