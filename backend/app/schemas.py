import re
import uuid
from enum import Enum
from pydantic import BaseModel,ConfigDict,Field,field_validator

E164_PL=re.compile(r"^\+48[1-9][0-9]{8}$")

class PoolStrategy(str,Enum):
    sticky="sticky"
    pinned_number_id="pinned_number_id"
    round_robin="round_robin"

class SmsPurpose(str,Enum):
    service="SERVICE"
    marketing="MARKETING"

class SendSmsRequest(BaseModel):
    model_config=ConfigDict(str_strip_whitespace=True)
    to:str
    body:str=Field(min_length=1,max_length=3060)
    pool_strategy:PoolStrategy=PoolStrategy.sticky
    pinned_number_id:str|None=None
    strip_diacritics:bool=False
    purpose:SmsPurpose=SmsPurpose.service
    webhook_url:str|None=None

    @field_validator("to")
    @classmethod
    def validate_to(cls,value:str)->str:
        if not E164_PL.fullmatch(value) or value.startswith(("+4870","+4880")):
            raise ValueError("Only eligible Polish +48 destinations are accepted")
        return value

    @field_validator("pinned_number_id")
    @classmethod
    def validate_uuid(cls,value):
        if value is not None:
            uuid.UUID(value)
        return value

class ConsentCreate(BaseModel):
    recipient_e164:str
    purpose:str="MARKETING"
    legal_basis:str=Field(min_length=3,max_length=40)
    source:str=Field(min_length=2,max_length=80)
    evidence_reference:str|None=Field(default=None,max_length=256)

    @field_validator("recipient_e164")
    @classmethod
    def validate_recipient(cls,value:str)->str:
        if not E164_PL.fullmatch(value):
            raise ValueError("Recipient must be Polish E.164")
        return value

class RotateNumberRequest(BaseModel):
    new_number_id:uuid.UUID|None=None
    quarantine_previous:bool=False

class VoiceCallRequest(BaseModel):
    from_number_id:uuid.UUID
    to:str
    consent_basis:str|None=None

    @field_validator("to")
    @classmethod
    def validate_voice_to(cls,value:str)->str:
        if not E164_PL.fullmatch(value) or value.startswith(("+4870","+4880")):
            raise ValueError("Only eligible Polish destinations")
        return value

class JasminDlr(BaseModel):
    message_id:str
    message_status:str
    err:str|None=None
    donedate:str|None=None

class JasminMo(BaseModel):
    from_:str=Field(alias="from")
    to:str
    content:str
    model_config=ConfigDict(populate_by_name=True)
