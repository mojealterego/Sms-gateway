"""Validated API contracts for SMS, number-pool, consent and voice operations."""
import re
from datetime import datetime
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


E164_PL = re.compile(r"^\+48[1-9][0-9]{8}$")
E164_OR_NATIONAL_PL = re.compile(r"^(?:\+48[1-9][0-9]{8}|[1-9][0-9]{8})$")


def _validate_polish_number(value: str, *, allow_national: bool = False) -> str:
    value = value.strip()
    pattern = E164_OR_NATIONAL_PL if allow_national else E164_PL
    if not pattern.fullmatch(value):
        raise ValueError("Number must be a valid Polish E.164 number" if not allow_national
                         else "Number must be Polish E.164 or 9-digit national format")
    if allow_national and len(value) == 9:
        value = "+48" + value
    if value.startswith(("+4870", "+4880")):
        raise ValueError("Premium/restricted Polish number ranges are not allowed")
    return value


class PoolStrategy(str, Enum):
    sticky = "sticky"
    pinned_number_id = "pinned_number_id"
    round_robin = "round_robin"


class SmsPurpose(str, Enum):
    service = "SERVICE"
    marketing = "MARKETING"


class APIModel(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class SendSmsRequest(APIModel):
    to: str = Field(..., description="Polish E.164 number or 9-digit national format")
    body: str = Field(min_length=1, max_length=1530)
    pool_strategy: PoolStrategy = PoolStrategy.sticky
    pinned_number_id: UUID | None = None
    strip_diacritics: bool = False
    purpose: SmsPurpose = SmsPurpose.service
    is_marketing: bool = False
    webhook_url: str | None = Field(default=None, max_length=2048)

    @field_validator("to")
    @classmethod
    def validate_to(cls, value: str) -> str:
        return _validate_polish_number(value, allow_national=True)

    @field_validator("webhook_url")
    @classmethod
    def validate_webhook_url_shape(cls, value: str | None) -> str | None:
        if value is not None and (not value.startswith("https://") or len(value) > 2048):
            raise ValueError("Webhook URL must use HTTPS and be at most 2048 characters")
        return value

    @model_validator(mode="after")
    def validate_marketing_compatibility(self):
        if self.is_marketing:
            self.purpose = SmsPurpose.marketing
        return self


class SendSmsResponse(APIModel):
    message_id: UUID
    thread_id: UUID
    from_number: str
    to_number: str
    encoding: Literal["GSM7", "UCS2"]
    parts_count: int = Field(ge=1, le=10)
    agg_status: str


class SmsPartDlrOut(APIModel):
    part_seq: int = Field(ge=1, le=10)
    carrier_id: str
    jasmin_msg_id: str | None = None
    smsc_msg_id: str | None = None
    dlr_state: str
    network_err: str | None = None
    submitted_at: datetime
    done_at: datetime | None = None


class SmsStatusResponse(APIModel):
    message_id: UUID
    thread_id: UUID
    direction: Literal["MT", "MO"]
    from_number: str
    remote_e164: str
    body: str
    encoding: str
    parts_count: int = Field(ge=1, le=10)
    agg_status: str
    created_at: datetime
    finalized_at: datetime | None = None
    parts: list[SmsPartDlrOut]


class NumberCreateRequest(APIModel):
    e164_number: str
    carrier_id: str = Field(min_length=1, max_length=32)
    smpp_cid: str | None = Field(default=None, min_length=1, max_length=64)
    sip_trunk_id: str | None = Field(default=None, min_length=1, max_length=64)
    daily_sms_cap: int = Field(default=2000, ge=10, le=500000)
    # Capabilities stay disabled until a real carrier integration is verified.
    sms_mt: bool = False
    sms_mo: bool = False
    voice_out: bool = False
    voice_in: bool = False

    @field_validator("e164_number")
    @classmethod
    def validate_e164(cls, value: str) -> str:
        return _validate_polish_number(value)

    @field_validator("carrier_id", "smpp_cid", "sip_trunk_id")
    @classmethod
    def validate_provider_identifiers(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[A-Za-z0-9_.-]+", value):
            raise ValueError("Provider identifiers may contain only letters, digits, dot, underscore and hyphen")
        return value


    @model_validator(mode="after")
    def validate_capability_endpoints(self):
        if (self.sms_mt or self.sms_mo) and not self.smpp_cid:
            raise ValueError("An SMPP connector id is required for SMS capabilities")
        if (self.voice_out or self.voice_in) and not self.sip_trunk_id:
            raise ValueError("A SIP trunk id is required for voice capabilities")
        return self


class NumberStatusUpdate(APIModel):
    status: Literal["ACTIVE", "QUARANTINE", "DISABLED"]


class RotateNumberRequest(APIModel):
    # Current API contract uses these names; legacy payloads remain accepted below.
    new_number_id: UUID | None = None
    quarantine_previous: bool = False
    recipient_e164: str | None = None
    quarantine_current: bool = False

    @field_validator("recipient_e164")
    @classmethod
    def validate_rotation_recipient(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_polish_number(value)

    @model_validator(mode="after")
    def normalize_legacy_fields(self):
        if self.quarantine_current:
            self.quarantine_previous = True
        return self


class NumberPoolOut(APIModel):
    id: UUID
    e164_number: str
    carrier_id: str
    smpp_cid: str | None = None
    sip_trunk_id: str | None = None
    capabilities: dict[str, Any]
    status: str
    dlr_health_pct: float = Field(ge=0, le=100)
    daily_sms_cap: int = Field(ge=0)
    daily_sms_sent: int = Field(ge=0)
    verified_at: datetime | None = None
    verification_reference: str | None = None


class ConsentCreate(APIModel):
    recipient_e164: str
    purpose: str = "MARKETING"
    legal_basis: str = Field(min_length=3, max_length=40)
    source: str = Field(min_length=2, max_length=80)
    evidence_reference: str | None = Field(default=None, max_length=256)

    @field_validator("recipient_e164")
    @classmethod
    def validate_recipient(cls, value: str) -> str:
        return _validate_polish_number(value)


class ConsentWithdrawalRequest(APIModel):
    recipient_e164: str
    purpose: Literal["MARKETING", "SERVICE", "VOICE_RECORDING"]
    source: str = Field(min_length=2, max_length=80)
    evidence_reference: str | None = Field(default=None, max_length=256)

    @field_validator("recipient_e164")
    @classmethod
    def validate_recipient(cls, value: str) -> str:
        return _validate_polish_number(value)


class ConsentRequest(APIModel):
    recipient_e164: str
    channel: Literal["SMS", "VOICE"]
    granted: bool = True
    source: str = Field(..., min_length=2, max_length=128)

    @field_validator("recipient_e164")
    @classmethod
    def validate_recipient(cls, value: str) -> str:
        return _validate_polish_number(value)


class WebRtcTokenRequest(APIModel):
    agent_id: str = Field(default="agent1001", min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")


class WebRtcTokenResponse(APIModel):
    wss_url: str
    sip_uri: str
    authorization_username: str
    ephemeral_password: str
    turn_urls: list[str]
    turn_username: str
    turn_credential: str
    ttl_seconds: int = Field(ge=1, le=86400)
    allowed_clips: list[dict[str, Any]]
    # Compatibility fields retained for clients using the previous token envelope.
    token: str
    expires_at: datetime
    sip_wss_url: str
    mode: str
    turn: dict[str, Any]


class VoiceCallRequest(APIModel):
    from_number_id: UUID
    to: str
    consent_basis: str | None = None
    agent_ext: str = Field(default="agent1001", min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    record: bool = False

    @field_validator("to")
    @classmethod
    def validate_voice_to(cls, value: str) -> str:
        return _validate_polish_number(value)


class OriginateCallRequest(APIModel):
    from_number_id: UUID
    to: str
    agent_ext: str = Field(default="agent1001", min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    record: bool = False

    @field_validator("to")
    @classmethod
    def validate_voice_to(cls, value: str) -> str:
        return _validate_polish_number(value)


class MockMoSimulateRequest(APIModel):
    from_e164: str
    to_pool_e164: str
    content: str = Field(min_length=1, max_length=1530)

    @field_validator("from_e164", "to_pool_e164")
    @classmethod
    def validate_numbers(cls, value: str) -> str:
        return _validate_polish_number(value)


class InboundRouteRequest(APIModel):
    caller: str
    did: str

    @field_validator("caller", "did")
    @classmethod
    def validate_numbers(cls, value: str) -> str:
        return _validate_polish_number(value)


class JasminDlr(APIModel):
    message_id: str = Field(min_length=1, max_length=128)
    message_status: str = Field(min_length=1, max_length=32)
    err: str | None = Field(default=None, max_length=64)
    donedate: str | None = Field(default=None, max_length=32)


class JasminMo(APIModel):
    from_: str = Field(alias="from", min_length=1, max_length=32)
    to: str = Field(min_length=1, max_length=32)
    content: str = Field(min_length=1, max_length=1530)
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid", populate_by_name=True)

    @field_validator("from_", "to")
    @classmethod
    def validate_numbers(cls, value: str) -> str:
        return _validate_polish_number(value)
