"""Read-only Linux driver contract and capability-gated XDP planning."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from enum import StrEnum

from .omega_net_admin import has_linux_cap_net_admin


class KernelDriverMode(StrEnum):
    ROOTLESS_CONTRACT = "rootless-contract"
    PRIVILEGED_DRIVER = "privileged-driver"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class KernelDriverStatus:
    interface: str
    mode: KernelDriverMode
    interface_present: bool
    driver_name: str | None
    cap_net_admin: bool
    bpftool: str | None
    iproute2: str | None
    can_attach_xdp: bool
    reason: str


def _validate_interface(interface: str) -> str:
    if not isinstance(interface, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", interface):
        raise ValueError("invalid network interface")
    return interface


def _driver_name(interface: str) -> str | None:
    link = f"/sys/class/net/{interface}/device/driver"
    try:
        return os.path.basename(os.path.realpath(link)) or None
    except OSError:
        return None


def probe_kernel_driver(interface: str = "lo") -> KernelDriverStatus:
    interface = _validate_interface(interface)
    present = os.path.exists(f"/sys/class/net/{interface}")
    cap = has_linux_cap_net_admin()
    bpftool = shutil.which("bpftool")
    iproute2 = shutil.which("ip")
    can_attach = bool(present and cap and bpftool and iproute2 and interface != "lo")
    if can_attach:
        mode, reason = KernelDriverMode.PRIVILEGED_DRIVER, "Linux interface and required host capabilities are present"
    elif present:
        mode, reason = KernelDriverMode.ROOTLESS_CONTRACT, "interface is visible; CAP_NET_ADMIN, bpftool, iproute2 and a non-loopback NIC are required"
    else:
        mode, reason = KernelDriverMode.UNAVAILABLE, "network interface is not present"
    return KernelDriverStatus(interface, mode, present, _driver_name(interface), cap, bpftool, iproute2, can_attach, reason)


class KernelDriverContract:
    """Builds a reviewable intent; it never loads modules or executes shell."""

    def __init__(self, interface: str = "lo") -> None:
        self.status = probe_kernel_driver(interface)

    def plan_xdp(self, *, program: str = "omega-xdp-pass") -> dict[str, object]:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", program):
            raise ValueError("invalid XDP program name")
        return {
            "operation": "attach-xdp",
            "interface": self.status.interface,
            "program": program,
            "receive_only": True,
            "can_apply": self.status.can_attach_xdp,
            "mode": self.status.mode.value,
            "reason": self.status.reason,
        }
