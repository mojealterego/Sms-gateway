"""Advanced, ownership-neutral Virtual Phone add-ons from the supplied PDFs."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from .virtual_phone import VirtualPhoneError, normalize_e164


class VanityTier(StrEnum):
    PLATINUM = "PLATINUM"
    GOLD = "GOLD"
    SILVER = "SILVER"
    STANDARD = "STANDARD"


@dataclass(frozen=True)
class VanityNumber:
    e164: str
    tier: VanityTier
    score: int
    entropy_bits: float
    unique_digits: int


def evaluate_vanity_number(value: str) -> VanityNumber:
    digits = re.sub(r"\D", "", value)
    if len(digits) < 8 or len(digits) > 15:
        raise VirtualPhoneError("vanity number must contain 8 to 15 digits")
    counts = {digit: digits.count(digit) for digit in set(digits)}
    entropy = -sum((count / len(digits)) * math.log2(count / len(digits)) for count in counts.values())
    if re.search(r"(\d)\1{5,}$", digits) or re.search(r"(?:0123|1234|2345|3456|4567|5678|6789|9876|8765|7654|6543|5432|4321)\d*$", digits):
        tier, score = VanityTier.PLATINUM, 100
    elif re.search(r"(\d{3})(\d{3})\2$", digits) or re.search(r"(\d{2})\1{3}$", digits) or re.search(r"\d(\d)\1{3}", digits):
        tier, score = VanityTier.GOLD, 80
    elif len(counts) <= 3 or re.search(r"(\d)\1{3,}", digits):
        tier, score = VanityTier.SILVER, 50
    else:
        tier, score = VanityTier.STANDARD, 0
    return VanityNumber(f"+{digits}", tier, score, round(entropy, 8), len(counts))


class VanityNumberEngine:
    """Deterministic candidate engine; activation still requires verified ownership."""

    def generate(self, prefix: str, *, target: VanityTier = VanityTier.STANDARD, count: int = 10) -> list[VanityNumber]:
        if not re.fullmatch(r"\+[1-9]\d{0,3}", prefix):
            raise VirtualPhoneError("prefix must be a country calling code")
        if not 1 <= count <= 100:
            raise VirtualPhoneError("count must be between 1 and 100")
        base = int(prefix[1:] + "0" * 8)
        output: list[VanityNumber] = []
        for offset in range(100_000):
            candidate = evaluate_vanity_number(f"+{base + offset * 1111}")
            if target is VanityTier.STANDARD or candidate.tier is target:
                if candidate.e164 not in {item.e164 for item in output}:
                    output.append(candidate)
            if len(output) == count:
                break
        return output


class Codec(StrEnum):
    OPUS = "opus"
    PCMU = "PCMU"
    PCMA = "PCMA"
    G729 = "G729"


@dataclass(frozen=True)
class RoutingPolicy:
    priority: int = 100
    codec_preference: tuple[Codec, ...] = (Codec.OPUS, Codec.PCMU, Codec.PCMA)
    failover_endpoint: str | None = None
    rewrite_rules: dict[str, str] | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.priority <= 10_000:
            raise ValueError("priority out of range")
        if not self.codec_preference:
            raise ValueError("at least one codec is required")
        if self.failover_endpoint is not None and (len(self.failover_endpoint) > 256 or any(ch.isspace() for ch in self.failover_endpoint)):
            raise ValueError("invalid failover endpoint")


@dataclass(frozen=True)
class RtpStats:
    packets: int
    lost: int
    jitter_ms: float
    round_trip_ms: float

    def __post_init__(self) -> None:
        if self.packets < 0 or self.lost < 0 or self.lost > self.packets:
            raise ValueError("invalid RTP packet counters")
        if not 0 <= self.jitter_ms <= 60_000 or not 0 <= self.round_trip_ms <= 60_000:
            raise ValueError("RTP timing out of range")

    @property
    def loss_ratio(self) -> float:
        return 0.0 if self.packets == 0 else round(self.lost / self.packets, 8)


def resolve_enum_route(e164: str, *, domain: str = "gowm-x.internal") -> str:
    """Return a deterministic SIP URI; does not perform public ENUM/DNS lookup."""
    number = normalize_e164(e164)
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", domain):
        raise VirtualPhoneError("invalid ENUM domain")
    return f"sip:{number}@{domain}"


def session_log_payload(*, call_id: str, caller: str, callee_alias: str, duration_seconds: int, rtp: RtpStats) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9._:@-]{1,255}", call_id):
        raise VirtualPhoneError("invalid call id")
    return {
        "call_id": call_id,
        "caller": caller[:256],
        "callee_alias": callee_alias[:64],
        "duration_seconds": max(0, min(duration_seconds, 86_400)),
        "rtp_stats": {"packets": rtp.packets, "lost": rtp.lost, "loss_ratio": rtp.loss_ratio, "jitter_ms": rtp.jitter_ms, "round_trip_ms": rtp.round_trip_ms},
    }
