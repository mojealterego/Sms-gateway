"""Kernel capability detection and optional rootless isolation helpers."""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence


@dataclass(frozen=True)
class KernelCapabilities:
    linux: bool
    user_namespace: bool
    mount_namespace: bool
    pid_namespace: bool
    network_namespace: bool
    cgroup_v2: bool
    cgroup_writable: bool
    unshare_path: str | None

    @property
    def isolation_available(self) -> bool:
        return self.user_namespace and self.mount_namespace and self.pid_namespace


def detect_kernel_capabilities() -> KernelCapabilities:
    linux = os.name == "posix" and Path("/proc").exists()
    unshare_path = shutil.which("unshare") if linux else None
    userns = Path("/proc/sys/kernel/unprivileged_userns_clone")
    user_namespace = bool(unshare_path and (not userns.exists() or userns.read_text().strip() == "1"))
    cgroup_mount = Path("/sys/fs/cgroup")
    cgroup_v2 = (cgroup_mount / "cgroup.controllers").exists()
    cgroup_writable = cgroup_v2 and os.access(cgroup_mount, os.W_OK)
    return KernelCapabilities(
        linux=linux,
        user_namespace=user_namespace,
        mount_namespace=bool(unshare_path),
        pid_namespace=bool(unshare_path),
        network_namespace=bool(unshare_path),
        cgroup_v2=cgroup_v2,
        cgroup_writable=cgroup_writable,
        unshare_path=unshare_path,
    )


class IsolationError(RuntimeError):
    pass


def isolated_argv(
    command: Sequence[str],
    *,
    user: bool = True,
    mount: bool = True,
    pid: bool = True,
    network: bool = False,
) -> list[str]:
    capabilities = detect_kernel_capabilities()
    if not capabilities.unshare_path:
        raise IsolationError("unshare is unavailable")
    if user and not capabilities.user_namespace:
        raise IsolationError("unprivileged user namespaces are disabled")
    flags: list[str] = []
    if user:
        flags.extend(["--user", "--map-root-user"])
    if mount:
        flags.append("--mount")
    if pid:
        flags.extend(["--pid", "--fork", "--mount-proc"])
    if network:
        flags.append("--net")
    return [capabilities.unshare_path, *flags, "--", *[str(item) for item in command]]


class CgroupV2Controller:
    def __init__(self, root: str = "omega-engine") -> None:
        self.base = Path("/sys/fs/cgroup") / root

    @property
    def available(self) -> bool:
        return (
            (Path("/sys/fs/cgroup") / "cgroup.controllers").exists()
            and os.access(Path("/sys/fs/cgroup"), os.W_OK)
        )

    def create(self, name: str, *, limits: Mapping[str, str] | None = None) -> Path:
        if not self.available:
            raise IsolationError("cgroup v2 is unavailable or not writable")
        if not name or "/" in name:
            raise IsolationError("invalid cgroup name")
        path = self.base / name
        path.mkdir(parents=True, exist_ok=True)
        for controller, value in (limits or {}).items():
            if controller not in {"memory.max", "cpu.max", "pids.max", "memory.swap.max"}:
                raise IsolationError(f"unsupported cgroup controller: {controller}")
            (path / controller).write_text(str(value), encoding="ascii")
        return path

    def attach(self, path: Path, pid: int) -> None:
        (path / "cgroup.procs").write_text(str(pid), encoding="ascii")


def probe_isolation() -> dict[str, object]:
    capabilities = detect_kernel_capabilities()
    return {
        "linux": capabilities.linux,
        "user_namespace": capabilities.user_namespace,
        "mount_namespace": capabilities.mount_namespace,
        "pid_namespace": capabilities.pid_namespace,
        "network_namespace": capabilities.network_namespace,
        "cgroup_v2": capabilities.cgroup_v2,
        "cgroup_writable": capabilities.cgroup_writable,
        "unshare": capabilities.unshare_path,
        "isolation_available": capabilities.isolation_available,
    }
