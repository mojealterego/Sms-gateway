"""Validated API contracts for SMS, number-pool, consent and voice operations."""
import re
from datetime import datetime
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator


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
    sms_transport: Literal["SMPP", "ANDROID"] = "SMPP"
    gateway_sim_id: UUID | None = None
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
        if self.sms_transport == "ANDROID":
            if (self.sms_mt or self.sms_mo) and not self.gateway_sim_id:
                raise ValueError("gateway_sim_id is required for Android SMS capabilities")
            if self.smpp_cid:
                raise ValueError("smpp_cid cannot be set for an ANDROID SMS transport")
        else:
            if self.gateway_sim_id is not None:
                raise ValueError("gateway_sim_id is available only for ANDROID SMS transport")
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
    sms_transport: Literal["SMPP", "ANDROID"] = "SMPP"
    gateway_sim_id: UUID | None = None
    sim_number: int | None = Field(default=None, ge=1, le=3)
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


class AIProviderCreate(APIModel):
    provider_key: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]+$")
    display_name: str = Field(min_length=2, max_length=96)
    base_url: str = Field(min_length=8, max_length=2048)
    api_key: SecretStr = Field(min_length=1, max_length=8192)
    source_repository: str | None = Field(default=None, max_length=2048)
    capabilities: list[str] = Field(default_factory=list, max_length=32)


class AIProviderOut(APIModel):
    id: UUID
    provider_key: str
    display_name: str
    base_url: str
    source_repository: str | None = None
    capabilities: list[str]
    key_fingerprint: str
    enabled: bool
    created_at: datetime


class GGUFModelCreate(APIModel):
    provider_id: UUID | None = None
    model_id: str = Field(min_length=2, max_length=256)
    repo_id: str = Field(min_length=3, max_length=193)
    filename: str = Field(min_length=5, max_length=512)
    revision: str = Field(default="main", min_length=1, max_length=128)
    tasks: list[str] = Field(default_factory=lambda: ["general"], max_length=16)
    priority: int = Field(default=100, ge=0, le=10_000)
    expected_sha256: str | None = Field(default=None, min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    metadata: dict[str, Any] = Field(default_factory=dict)


class GGUFModelOut(APIModel):
    id: UUID
    provider_id: UUID | None = None
    model_id: str
    repo_id: str
    filename: str
    revision: str
    format: str
    tasks: list[str]
    priority: int
    expected_sha256: str | None = None
    actual_sha256: str | None = None
    size_bytes: int | None = None
    status: str
    local_path: str | None = None
    created_at: datetime


class AIRouteRequest(APIModel):
    task: str = Field(default="general", min_length=1, max_length=64)
    required_format: str = Field(default="GGUF", pattern=r"^[A-Z0-9_-]{2,16}$")


class AIAgentPlanRequest(APIModel):
    task: str = Field(min_length=1, max_length=2000)
    preferred_task: str = Field(default="general", min_length=1, max_length=64)
    dry_run: bool = True


class AIChatRequest(APIModel):
    task: str = Field(default="general", min_length=1, max_length=64)
    model_id: UUID | None = None
    messages: list[dict[str, str]] = Field(min_length=1, max_length=64)
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=512, ge=1, le=8192)

    @field_validator("messages")
    @classmethod
    def validate_messages(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        allowed = {"system", "user", "assistant"}
        total = 0
        for item in value:
            if set(item) != {"role", "content"} or item["role"] not in allowed or not item["content"].strip() or len(item["content"]) > 32_000:
                raise ValueError("messages must contain only role/content with bounded text")
            total += len(item["content"])
        if total > 128_000:
            raise ValueError("messages exceed the total input limit")
        return value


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


class GatewayDeviceCreateRequest(APIModel):
    display_name: str = Field(min_length=1, max_length=80)
    api_mode: Literal["LOCAL", "PRIVATE"]
    api_base_url: str = Field(min_length=8, max_length=512)
    provider_device_id: str | None = Field(default=None, min_length=1, max_length=21)
    auth_username: str = Field(min_length=1, max_length=128)
    auth_password: SecretStr = Field(min_length=12, max_length=4096)
    webhook_signing_key: SecretStr = Field(min_length=32, max_length=256)

    @field_validator("display_name", "auth_username")
    @classmethod
    def validate_device_text(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(char) < 32 for char in value):
            raise ValueError("Device text is invalid")
        return value

    @model_validator(mode="after")
    def validate_private_device_identity(self):
        if self.api_mode == "PRIVATE" and not self.provider_device_id:
            raise ValueError("provider_device_id is required for Private API mode")
        return self


class GatewayDeviceOut(APIModel):
    id: UUID
    display_name: str
    api_mode: Literal["LOCAL", "PRIVATE"]
    status: str
    callback_url: str
    registered_webhooks: list[str] = Field(default_factory=list)
    registration_error_code: str | None = None


class GatewayDeviceStatusRequest(APIModel):
    status: Literal["PENDING", "QUARANTINE", "DISABLED"]


class GatewaySimStatusRequest(APIModel):
    status: Literal["ACTIVE", "QUARANTINE", "DISABLED", "OFFLINE"]


class GatewaySimOut(APIModel):
    id: UUID
    gateway_device_id: UUID
    device_name: str
    sim_number: int
    slot_index: int
    phone_number: str | None = None
    carrier_name: str | None = None
    iccid_last4: str | None = None
    status: str
    daily_sms_cap: int
    daily_sms_sent: int
    monthly_cost_micropln: int
    sms_cost_micropln: int
    last_seen_at: datetime | None = None
    number_id: UUID | None = None
    number_status: str | None = None
    verified_at: datetime | None = None


class GatewayCostCreateRequest(APIModel):
    entry_type: Literal[
        "SIM_SUBSCRIPTION", "DEVICE_PURCHASE", "TOP_UP", "USER_CHARGE", "ADJUSTMENT"
    ]
    direction: Literal["COST", "CHARGE"]
    amount_micropln: int = Field(ge=0, le=10**15)
    external_reference: str = Field(min_length=1, max_length=160)
    gateway_device_id: UUID | None = None
    gateway_sim_id: UUID | None = None
    description: str | None = Field(default=None, max_length=240)
    quantity: float = Field(default=1, ge=0, le=10**9)
    unit: str = Field(default="item", min_length=1, max_length=24)


class GatewaySimPricingRequest(APIModel):
    daily_sms_cap: int | None = Field(default=None, ge=1, le=500000)
    monthly_cost_micropln: int | None = Field(default=None, ge=0, le=10**12)
    sms_cost_micropln: int | None = Field(default=None, ge=0, le=10**12)


class GatewayTenantPricingRequest(APIModel):
    sms_charge_micropln: int = Field(default=0, ge=0, le=10**12)
    voice_minute_charge_micropln: int = Field(default=0, ge=0, le=10**12)


class GatewayWebhookReceipt(APIModel):
    accepted: bool
    duplicate: bool = False
    event_id: str
