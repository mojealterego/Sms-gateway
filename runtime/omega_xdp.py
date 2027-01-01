"""XDP/AF_XDP capability probe and bounded userspace packet path."""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable


class XdpMode(StrEnum):
    USERSPACE = "USERSPACE"
    AF_XDP = "AF_XDP"
    XDP_NATIVE = "XDP_NATIVE"


@dataclass(frozen=True)
class XdpCapabilities:
    interface: str
    mode: XdpMode
    available: bool
    reason: str
    cap_net_admin: bool


def probe_xdp(interface: str = "lo") -> XdpCapabilities:
    if not interface or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in interface):
        raise ValueError("invalid network interface")
    exists = os.path.exists(f"/sys/class/net/{interface}")
    bpftool = shutil.which("bpftool")
    cap = False
    try:
        status = open("/proc/self/status", encoding="ascii").read()
        import re
        match = re.search(r"^CapEff:\s*([0-9a-fA-F]+)$", status, re.MULTILINE)
        cap = bool(match and int(match.group(1), 16) & (1 << 12))
    except OSError:
        pass
    if exists and bpftool and cap:
        return XdpCapabilities(interface, XdpMode.AF_XDP, True, "host exposes interface, bpftool and CAP_NET_ADMIN", True)
    return XdpCapabilities(interface, XdpMode.USERSPACE, True, "bounded userspace fallback; no XDP program was loaded", cap)


class OmegaXdpPath:
    def __init__(self, *, interface: str = "lo", max_frame: int = 65_535) -> None:
        if max_frame < 64 or max_frame > 65_535:
            raise ValueError("max_frame out of range")
        self.capabilities = probe_xdp(interface)
        self.max_frame = max_frame
        self.accepted = 0
        self.rejected = 0

    def process(self, frame: bytes, validator: Callable[[bytes], bool]) -> bool:
        if not isinstance(frame, bytes) or len(frame) < 14 or len(frame) > self.max_frame:
            self.rejected += 1
            return False
        result = bool(validator(frame))
        self.accepted += int(result)
        self.rejected += int(not result)
        return result
