"""Policy-first PSTN boundary with an explicit carrier adapter.

This is an operator boundary, not a claim that a local process owns PSTN access.
The simulator is deterministic and the production adapter is supplied by the
operator integration layer.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class PstnError(ValueError):
    pass


class PstnState(StrEnum):
    ACCEPTED = "ACCEPTED"
    ORIGINATING = "ORIGINATING"
    RINGING = "RINGING"
    ACTIVE = "ACTIVE"
    ENDED = "ENDED"
    REJECTED = "REJECTED"
    UNCERTAIN = "UNCERTAIN"


@dataclass(frozen=True)
class PstnCallRequest:
    request_id: str
    caller_e164: str
    callee_e164: str
    verified_owner: bool = False
    consent_reference: str | None = None


@dataclass(frozen=True)
class PstnCallResult:
    request_id: str
    call_id: str
    state: PstnState
    carrier_reference: str | None
    reason: str


class PstnCarrier(Protocol):
    def originate(self, request: PstnCallRequest) -> str: ...


def normalize_e164(value: str) -> str:
    if not isinstance(value, str):
        raise PstnError("phone number must be text")
    digits = re.sub(r"[ .()\-]", "", value.strip())
    if not re.fullmatch(r"\+[1-9][0-9]{7,14}", digits):
        raise PstnError("phone number must be a valid E.164 value")
    return digits


class DeterministicPstnCarrier:
    def __init__(self, *, secret: bytes = b"omega-pstn-simulator") -> None:
        self.secret = secret
        self.calls: list[PstnCallRequest] = []

    def originate(self, request: PstnCallRequest) -> str:
        self.calls.append(request)
        return "SIM-" + hmac.new(self.secret, request.request_id.encode(), hashlib.sha256).hexdigest()[:24]


class OmegaPstnGateway:
    def __init__(self, carrier: PstnCarrier, *, owned_clis: set[str], dno: set[str] = ()) -> None:
        self.carrier = carrier
        self.owned_clis = {normalize_e164(item) for item in owned_clis}
        self.dno = {normalize_e164(item) for item in dno}
        self._results: dict[str, PstnCallResult] = {}

    def originate(self, request: PstnCallRequest) -> PstnCallResult:
        if not request.request_id or len(request.request_id) > 128:
            raise PstnError("request_id is required and bounded")
        previous = self._results.get(request.request_id)
        if previous is not None:
            return previous
        caller = normalize_e164(request.caller_e164)
        callee = normalize_e164(request.callee_e164)
        if caller not in self.owned_clis or caller in self.dno or not request.verified_owner:
            result = PstnCallResult(request.request_id, "", PstnState.REJECTED, None, "CLI ownership or DNO policy rejected")
            self._results[request.request_id] = result
            return result
        try:
            carrier_reference = self.carrier.originate(PstnCallRequest(request.request_id, caller, callee, True, request.consent_reference))
        except TimeoutError:
            result = PstnCallResult(request.request_id, "", PstnState.UNCERTAIN, None, "carrier result is uncertain; reconcile by request_id")
        else:
            result = PstnCallResult(request.request_id, "pstn-" + request.request_id, PstnState.ORIGINATING, carrier_reference, "accepted by carrier adapter")
        self._results[request.request_id] = result
        return result

    def transition(self, request_id: str, state: PstnState) -> PstnCallResult:
        current = self._results.get(request_id)
        if current is None:
            raise PstnError("unknown PSTN call")
        if state not in {PstnState.RINGING, PstnState.ACTIVE, PstnState.ENDED}:
            raise PstnError("invalid public PSTN transition")
        result = PstnCallResult(current.request_id, current.call_id, state, current.carrier_reference, "state transition")
        self._results[request_id] = result
        return result
