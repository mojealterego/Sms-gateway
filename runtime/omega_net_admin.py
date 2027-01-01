"""Real Linux CAP_NET_ADMIN observation and capability-gated network intents."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from .omega_capabilities import CapabilityAuthority, CapabilityError, OMEGA_CAP_NET_ADMIN
from .omega_kernel_network import BridgePlan, KernelNetworkBackend, KernelNetworkError, detect_kernel_network


class NetAdminError(RuntimeError):
    pass


@dataclass(frozen=True)
class NetAdminStatus:
    linux: bool
    euid: int
    cap_net_admin: bool
    iproute2: str | None

    @property
    def can_apply(self) -> bool:
        return self.linux and self.cap_net_admin and self.iproute2 is not None


def has_linux_cap_net_admin(status_text: str | None = None) -> bool:
    """Read the actual effective capability bit (CAP_NET_ADMIN = bit 12)."""
    text = status_text
    if text is None:
        try:
            text = open("/proc/self/status", encoding="ascii").read()
        except OSError:
            return False
    match = re.search(r"^CapEff:\s*([0-9a-fA-F]+)$", text, re.MULTILINE)
    return bool(match and (int(match.group(1), 16) & (1 << 12)))


def probe_net_admin() -> NetAdminStatus:
    kernel = detect_kernel_network()
    linux = os.name == "posix" and os.path.exists("/proc")
    return NetAdminStatus(linux, os.geteuid() if hasattr(os, "geteuid") else -1, has_linux_cap_net_admin(), kernel.iproute2)


class CapabilityBoundNetwork:
    def __init__(self, authority: CapabilityAuthority, backend: KernelNetworkBackend | None = None) -> None:
        self.authority = authority
        self.backend = backend or KernelNetworkBackend()

    def plan(self, **values: str) -> BridgePlan:
        return self.backend.plan(**values)

    def apply(self, token: str, plan: BridgePlan) -> None:
        try:
            self.authority.verify(token, required_scope=OMEGA_CAP_NET_ADMIN, resource="network")
        except CapabilityError as exc:
            raise NetAdminError(str(exc)) from exc
        status = probe_net_admin()
        if not status.can_apply:
            raise NetAdminError("Linux CAP_NET_ADMIN and iproute2 are required; no userspace token can create them")
        try:
            self.backend.apply(plan)
        except KernelNetworkError as exc:
            raise NetAdminError(str(exc)) from exc
