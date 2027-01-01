"""Capability-gated packet fast path, never a fake CAP_NET_ADMIN."""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import StrEnum


class FastPathMode(StrEnum):
    USERSPACE = "USERSPACE"
    AF_XDP = "AF_XDP"
    DPDK = "DPDK"


@dataclass(frozen=True)
class FastPathCapabilities:
    mode: FastPathMode
    available: bool
    reason: str


def detect_fast_path() -> FastPathCapabilities:
    if os.environ.get("OMEGA_AF_XDP_ENABLED") == "1" and os.path.exists("/sys/class/net"):
        return FastPathCapabilities(FastPathMode.AF_XDP, True, "explicit host capability enabled")
    return FastPathCapabilities(FastPathMode.USERSPACE, True, "rootless userspace path; AF_XDP/DPDK not available")


class OmegaPacketFastPath:
    def __init__(self) -> None:
        self.capabilities = detect_fast_path()
        self.accepted = 0
        self.rejected = 0

    def process(self, packet: bytes, validator) -> bool:
        if not isinstance(packet, bytes) or len(packet) > 65535:
            self.rejected += 1
            return False
        accepted = bool(validator(packet))
        self.accepted += int(accepted)
        self.rejected += int(not accepted)
        return accepted
