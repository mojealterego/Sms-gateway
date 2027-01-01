"""GOWM-X domain layer for legal virtual-number routing.

The module separates presentation identity from routing ownership. It never
spoofs a third-party CLI: an outbound identity is accepted only when it is
owned/verified in the tenant number pool and not in the DNO deny list.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import random
import secrets
import time
import uuid
import math
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class VirtualPhoneError(ValueError):
    pass


class NumberTier(StrEnum):
    FREE = "FREE"
    GOLD = "GOLD"
    PLATINUM = "PLATINUM"


class CallState(StrEnum):
    IDLE = "IDLE"
    DIALING = "DIALING"
    RINGING = "RINGING"
    ACTIVE = "ACTIVE"
    DISCONNECTED = "DISCONNECTED"


@dataclass(frozen=True)
class VirtualNumberCandidate:
    alias: str
    tier: NumberTier
    score: int
    e164: str | None
    status: str


@dataclass(frozen=True)
class OutboundIdentity:
    cli: str
    owner_id: str
    attestation: str
    identity_header: str
    asserted_identity: str


@dataclass(frozen=True)
class ProxySession:
    session_id: str
    caller_uri: str
    callee_e164: str
    virtual_proxy_did: str
    owner_id: str
    expires_at: int
    status: str = "ACTIVE"


E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")


def normalize_e164(value: str) -> str:
    cleaned = re.sub(r"[()\s.-]", "", value.strip())
    if not E164_RE.fullmatch(cleaned):
        raise VirtualPhoneError("number must be a valid E.164 value")
    return cleaned


def normalize_alias(value: str) -> str:
    cleaned = value.strip()
    if not ALIAS_RE.fullmatch(cleaned):
        raise VirtualPhoneError("alias must contain only letters, digits, dot, underscore or hyphen")
    return cleaned.lower()


def vanity_score(e164: str) -> int:
    number = normalize_e164(e164)[1:]
    digits = [int(value) for value in number]
    score = 0
    if len(set(digits)) == 1:
        score += 100
    if number == number[::-1]:
        score += 80
    if len(set(number)) <= 3:
        score += 60
    if any(number[index] == number[index + 1] for index in range(len(number) - 1)):
        score += 10
    if re.search(r"(\d)\1{3,}", number):
        score += 20
    return min(score, 100)


KEYPAD_MAP = {
    **dict.fromkeys("ABC", "2"), **dict.fromkeys("DEF", "3"),
    **dict.fromkeys("GHI", "4"), **dict.fromkeys("JKL", "5"),
    **dict.fromkeys("MNO", "6"), **dict.fromkeys("PQRS", "7"),
    **dict.fromkeys("TUV", "8"), **dict.fromkeys("WXYZ", "9"),
}


def translate_alpha_vanity(value: str) -> str:
    """Translate a keypad vanity number without inventing a carrier route."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", value).upper()
    if len(cleaned) < 10:
        raise VirtualPhoneError("vanity number must contain at least 10 alphanumeric characters")
    return "".join(KEYPAD_MAP.get(char, char) for char in cleaned)


def vanity_evaluation(value: str) -> dict[str, Any]:
    cleaned = re.sub(r"[^0-9]", "", value)
    if len(cleaned) < 8:
        raise VirtualPhoneError("number must contain at least 8 digits")
    counts = {digit: cleaned.count(digit) for digit in set(cleaned)}
    entropy = -sum((count / len(cleaned)) * math.log2(count / len(cleaned)) for count in counts.values())
    if re.search(r"(\d)\1{5,}$", cleaned) or re.search(r"(?:0123|1234|2345|3456|4567|5678|6789|9876|8765|7654|6543|5432|4321)\d*$", cleaned):
        tier, score = "PLATINUM", 100
    elif re.search(r"(\d{3})(\d{3})\2$|(?:(\d{2})\3{3})$|\d(\d)\4{3}", cleaned):
        tier, score = "GOLD", 80
    elif len(counts) <= 3:
        tier, score = "SILVER", 50
    else:
        tier, score = "STANDARD", 0
    return {"number": cleaned, "e164": f"+{cleaned}", "tier": tier, "score": score, "unique_digits": len(counts), "shannon_entropy": round(entropy, 8)}


def classify_tier(score: int) -> NumberTier:
    if score >= 100:
        return NumberTier.PLATINUM
    if score >= 80:
        return NumberTier.GOLD
    return NumberTier.FREE


def generate_candidate_batch(prefix: str = "+48", count: int = 8, *, seed: int | None = None) -> list[VirtualNumberCandidate]:
    if not re.fullmatch(r"\+[1-9]\d{0,3}", prefix):
        raise VirtualPhoneError("prefix must be a country calling code")
    if count < 1 or count > 100:
        raise VirtualPhoneError("count must be between 1 and 100")
    generator = random.Random(seed) if seed is not None else secrets.SystemRandom()
    candidates: list[VirtualNumberCandidate] = []
    for _ in range(count):
        suffix = "".join(str(generator.randrange(10)) for _ in range(9))
        e164 = prefix + suffix
        score = vanity_score(e164)
        candidates.append(
            VirtualNumberCandidate(
                alias=f"vnum-{uuid.uuid4().hex[:12]}",
                tier=classify_tier(score),
                score=score,
                e164=e164,
                status="CANDIDATE_UNVERIFIED",
            )
        )
    return candidates


def issue_outbound_identity(*, cli: str, owner_id: str, verified_owner_id: str | None, dno: bool, attestation: str = "A") -> OutboundIdentity:
    normalized = normalize_e164(cli)
    if not owner_id or verified_owner_id != owner_id:
        raise VirtualPhoneError("CLI is not verified for this tenant")
    if dno:
        raise VirtualPhoneError("DNO number cannot be used as an outbound CLI")
    if attestation not in {"A", "B", "C"}:
        raise VirtualPhoneError("invalid identity attestation")
    return OutboundIdentity(
        cli=normalized,
        owner_id=owner_id,
        attestation=attestation,
        identity_header=f"From: <sip:{normalized}@gateway.invalid>",
        asserted_identity=f"P-Asserted-Identity: <sip:{normalized}@gateway.invalid>",
    )


def create_proxy_session(*, caller_uri: str, callee_e164: str, virtual_proxy_did: str, owner_id: str, ttl_seconds: int = 3600) -> ProxySession:
    if not caller_uri or not owner_id:
        raise VirtualPhoneError("caller_uri and owner_id are required")
    return ProxySession(
        session_id=str(uuid.uuid4()),
        caller_uri=caller_uri,
        callee_e164=normalize_e164(callee_e164),
        virtual_proxy_did=normalize_e164(virtual_proxy_did),
        owner_id=owner_id,
        expires_at=int(time.time()) + max(60, min(ttl_seconds, 86400)),
    )


def resolve_proxy_callback(session: ProxySession, *, target_e164: str, now: int | None = None) -> dict[str, Any]:
    current = int(time.time()) if now is None else now
    if session.status != "ACTIVE" or session.expires_at < current:
        raise VirtualPhoneError("proxy session expired or inactive")
    return {
        "session_id": session.session_id,
        "target_uri": session.caller_uri,
        "target_e164": normalize_e164(target_e164),
        "virtual_proxy_did": session.virtual_proxy_did,
        "routed": True,
    }


def generate_reverse_alias(*, owner_id: str, contact_email: str, secret: bytes) -> str:
    if not owner_id or "@" not in contact_email or len(contact_email) > 320:
        raise VirtualPhoneError("invalid reverse-alias input")
    if len(secret) < 32:
        raise VirtualPhoneError("reverse-alias secret must contain at least 32 bytes")
    token = hmac.new(secret, f"{owner_id}:{contact_email.lower()}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"ra+{token}@relay.invalid"


def transition_call(state: CallState, event: str) -> CallState:
    transitions = {
        CallState.IDLE: {"dial": CallState.DIALING},
        CallState.DIALING: {"ring": CallState.RINGING, "disconnect": CallState.DISCONNECTED},
        CallState.RINGING: {"answer": CallState.ACTIVE, "disconnect": CallState.DISCONNECTED},
        CallState.ACTIVE: {"disconnect": CallState.DISCONNECTED},
        CallState.DISCONNECTED: set(),
    }
    next_state = transitions[state].get(event)
    if next_state is None:
        raise VirtualPhoneError(f"invalid call transition: {state.value} + {event}")
    return next_state
