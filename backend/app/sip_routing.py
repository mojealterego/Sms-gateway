"""Safe GOWM-X SIP routing use case.

The use case keeps identity presentation and routing ownership separate.  It
never manufactures authority for a third-party number and refuses DNO numbers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from .virtual_phone import VirtualPhoneError, normalize_alias, normalize_e164


class SipRouteError(ValueError):
    pass


@dataclass(frozen=True)
class SipRoutingRequest:
    caller: str
    callee_alias: str
    call_id: str
    direction: str = "INBOUND"
    desired_outbound_cli: str | None = None


@dataclass(frozen=True)
class SipRouteRecord:
    alias: str
    e164_number: str | None
    target_uri: str
    owner_id: str
    active: bool = True
    verified: bool = False
    dno_protected: bool = False
    metadata_config: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SipRoutingResponse:
    status: str
    destination_uri: str | None = None
    effective_cli: str | None = None
    error_code: int | None = None
    rewrite_rules: dict[str, Any] = field(default_factory=dict)


class SipRoutingRepository(Protocol):
    def resolve(self, identifier: str) -> SipRouteRecord | None: ...

    def owned_cli(self, owner_id: str, identifier: str) -> SipRouteRecord | None: ...


def _safe_call_id(value: str) -> str:
    if not value or len(value) > 255 or not re.fullmatch(r"[A-Za-z0-9._:@-]+", value):
        raise SipRouteError("invalid SIP Call-ID")
    return value


class SipRoutingUseCase:
    def __init__(self, repository: SipRoutingRepository, *, trunk_host: str = "sbc-trunk.gowm-x.internal") -> None:
        self.repository = repository
        self.trunk_host = trunk_host

    def execute(self, request: SipRoutingRequest) -> SipRoutingResponse:
        if request.direction.upper() not in {"INBOUND", "OUTBOUND"}:
            raise SipRouteError("direction must be INBOUND or OUTBOUND")
        _safe_call_id(request.call_id)
        if not request.caller or not request.callee_alias:
            raise SipRouteError("caller and callee_alias are required")
        if request.direction.upper() == "INBOUND":
            record = self.repository.resolve(request.callee_alias)
            if not record or not record.active or not record.target_uri:
                return SipRoutingResponse(status="REJECTED", error_code=404)
            return SipRoutingResponse(
                status="ROUTED",
                destination_uri=record.target_uri,
                effective_cli=request.caller,
                rewrite_rules=dict(record.metadata_config.get("rewrites", {})),
            )

        source = self.repository.resolve(request.caller)
        if not source or not source.active or not source.verified:
            return SipRoutingResponse(status="REJECTED", error_code=403)
        cli = source.e164_number or source.alias
        if request.desired_outbound_cli:
            authorized = self.repository.owned_cli(source.owner_id, request.desired_outbound_cli)
            if not authorized or not authorized.active or not authorized.verified or authorized.dno_protected:
                return SipRoutingResponse(status="REJECTED_CLI_FORBIDDEN", error_code=403)
            cli = authorized.e164_number or authorized.alias
        callee = request.callee_alias
        try:
            callee = normalize_e164(callee)
        except VirtualPhoneError:
            callee = normalize_alias(callee)
        rewrites = dict(source.metadata_config.get("rewrites", {}))
        rewrites.update({
            "From": f'"{cli}" <sip:{cli}@gowm-x.internal>',
            "P-Asserted-Identity": f"<sip:{cli}@gowm-x.internal>",
            "X-Callback-Bind-URI": source.target_uri,
        })
        return SipRoutingResponse(
            status="ROUTED",
            destination_uri=f"sip:{callee}@{self.trunk_host}",
            effective_cli=cli,
            rewrite_rules=rewrites,
        )
