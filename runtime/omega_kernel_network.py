"""Optional privileged Linux bridge/veth backend for the Omega runtime."""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class KernelNetworkError(RuntimeError):
    pass


@dataclass(frozen=True)
class KernelNetworkCapabilities:
    linux: bool
    root: bool
    iproute2: str | None
    network_namespace_dir: bool

    @property
    def can_apply(self) -> bool:
        return self.linux and self.root and self.iproute2 is not None


def detect_kernel_network() -> KernelNetworkCapabilities:
    linux = os.name == "posix" and Path("/proc").exists()
    return KernelNetworkCapabilities(
        linux=linux,
        root=linux and os.geteuid() == 0,
        iproute2=shutil.which("ip") if linux else None,
        network_namespace_dir=Path("/var/run/netns").exists(),
    )


@dataclass(frozen=True)
class BridgePlan:
    bridge: str
    namespace: str
    host_veth: str
    peer_veth: str
    address: str
    commands: tuple[tuple[str, ...], ...]


class KernelNetworkBackend:
    def plan(
        self,
        *,
        bridge: str,
        namespace: str,
        host_veth: str,
        peer_veth: str,
        address: str,
    ) -> BridgePlan:
        for value in (bridge, namespace, host_veth, peer_veth):
            if not value or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-." for char in value):
                raise KernelNetworkError("invalid network identifier")
        if "/" not in address:
            raise KernelNetworkError("address must include CIDR")
        ip = detect_kernel_network().iproute2 or "ip"
        commands = (
            (ip, "link", "add", bridge, "type", "bridge"),
            (ip, "link", "set", bridge, "up"),
            (ip, "netns", "add", namespace),
            (ip, "link", "add", host_veth, "type", "veth", "peer", "name", peer_veth),
            (ip, "link", "set", peer_veth, "netns", namespace),
            (ip, "link", "set", host_veth, "master", bridge),
            (ip, "link", "set", host_veth, "up"),
            (ip, "netns", "exec", namespace, ip, "addr", "add", address, "dev", peer_veth),
            (ip, "netns", "exec", namespace, ip, "link", "set", peer_veth, "up"),
        )
        return BridgePlan(bridge, namespace, host_veth, peer_veth, address, commands)

    def apply(self, plan: BridgePlan) -> None:
        capabilities = detect_kernel_network()
        if not capabilities.can_apply:
            raise KernelNetworkError("privileged iproute2 network backend is unavailable")
        completed: list[tuple[str, ...]] = []
        try:
            for command in plan.commands:
                subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                completed.append(command)
        except (OSError, subprocess.CalledProcessError) as exc:
            self.remove(plan)
            raise KernelNetworkError("kernel network setup failed") from exc

    def remove(self, plan: BridgePlan) -> None:
        capabilities = detect_kernel_network()
        if not capabilities.can_apply:
            return
        ip = capabilities.iproute2
        assert ip is not None
        subprocess.run((ip, "netns", "del", plan.namespace), check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run((ip, "link", "del", plan.bridge), check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
