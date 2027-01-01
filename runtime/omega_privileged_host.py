"""Minimal capability-gated host agent for Omega runtime operations.

The agent deliberately exposes a narrow RPC surface over a Unix socket. It never
accepts shell commands, arbitrary argv, TCP connections, or filesystem paths from
clients.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import secrets
import socketserver
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

try:
    from .omega_isolation import CgroupV2Controller, IsolationError, probe_isolation
    from .omega_capabilities import CapabilityAuthority, CapabilityError, OMEGA_CAP_NET_ADMIN
    from .omega_kernel_network import (
        BridgePlan,
        KernelNetworkBackend,
        KernelNetworkError,
        detect_kernel_network,
    )
    from .omega_net_admin import probe_net_admin
    from .omega_xdp import probe_xdp
    from .omega_sdr import sdr_capability_contract
    from .omega_kernel_driver import probe_kernel_driver
except ImportError:  # direct script execution
    from omega_isolation import CgroupV2Controller, IsolationError, probe_isolation
    from omega_capabilities import CapabilityAuthority, CapabilityError, OMEGA_CAP_NET_ADMIN
    from omega_kernel_network import (
        BridgePlan,
        KernelNetworkBackend,
        KernelNetworkError,
        detect_kernel_network,
    )
    from omega_net_admin import probe_net_admin
    from omega_xdp import probe_xdp
    from omega_sdr import sdr_capability_contract
    from omega_kernel_driver import probe_kernel_driver


class PrivilegedHostError(RuntimeError):
    pass


@dataclass(frozen=True)
class HostRequest:
    operation: str
    payload: dict[str, Any]
    nonce: str
    timestamp: int
    signature: str


class PrivilegedHost:
    OPERATIONS = frozenset({"probe", "plan_network", "apply_network", "remove_network", "create_cgroup", "attach_cgroup"})

    def __init__(
        self,
        *,
        secret: bytes,
        socket_path: str | Path = "/run/omega/sms-gateway.sock",
        clock: callable = time.time,
        capability_secret: bytes | None = None,
        max_clock_skew: int = 60,
    ) -> None:
        if len(secret) < 32:
            raise ValueError("host agent secret must contain at least 32 bytes")
        self.secret = secret
        self.socket_path = Path(socket_path)
        self.clock = clock
        self.max_clock_skew = max_clock_skew
        self.capabilities = CapabilityAuthority(capability_secret or secret, clock=clock)
        self._nonces: set[str] = set()
        self.network = KernelNetworkBackend()

    def process(self, raw: bytes) -> dict[str, Any]:
        if not 1 <= len(raw) <= 64 * 1024:
            return self._error("request size is invalid")
        try:
            envelope = json.loads(raw.decode("utf-8"))
            request = self._parse(envelope)
            self._authenticate(request, envelope)
            result = self._dispatch(request)
            return {"ok": True, "result": result}
        except (ValueError, KeyError, TypeError, PrivilegedHostError, IsolationError, KernelNetworkError, OSError) as exc:
            return self._error(str(exc))

    def _parse(self, envelope: Any) -> HostRequest:
        if not isinstance(envelope, dict) or set(envelope) != {"operation", "payload", "nonce", "timestamp", "signature"}:
            raise PrivilegedHostError("invalid request envelope")
        operation = envelope["operation"]
        payload = envelope["payload"]
        nonce = envelope["nonce"]
        timestamp = envelope["timestamp"]
        signature = envelope["signature"]
        if not isinstance(operation, str) or operation not in self.OPERATIONS:
            raise PrivilegedHostError("operation is not allowed")
        if not isinstance(payload, dict) or not isinstance(nonce, str) or not (16 <= len(nonce) <= 128):
            raise PrivilegedHostError("invalid request payload")
        if not isinstance(timestamp, int) or not isinstance(signature, str):
            raise PrivilegedHostError("invalid request authentication fields")
        return HostRequest(operation, payload, nonce, timestamp, signature)

    def _authenticate(self, request: HostRequest, envelope: dict[str, Any]) -> None:
        expected = hmac.new(
            self.secret,
            self._canonical(envelope, without_signature=True),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected, request.signature):
            raise PrivilegedHostError("invalid request signature")
        if abs(int(self.clock()) - request.timestamp) > self.max_clock_skew:
            raise PrivilegedHostError("request timestamp is outside allowed skew")
        if request.nonce in self._nonces:
            raise PrivilegedHostError("request replay detected")
        self._nonces.add(request.nonce)
        if len(self._nonces) > 4096:
            self._nonces.clear()

    def _dispatch(self, request: HostRequest) -> dict[str, Any]:
        if request.operation == "probe":
            return {
                "isolation": probe_isolation(),
                "network": detect_kernel_network().__dict__,
                "net_admin": probe_net_admin().__dict__,
                "xdp": probe_xdp().__dict__,
                "sdr": sdr_capability_contract(),
                "kernel_driver": probe_kernel_driver().__dict__,
                "uid": os.getuid(),
            }
        if request.operation == "plan_network":
            return self._plan(request.payload).__dict__
        if request.operation == "apply_network":
            self._require_capability(request, OMEGA_CAP_NET_ADMIN, "network")
            plan = self._plan(request.payload)
            self.network.apply(plan)
            return {"applied": True, "bridge": plan.bridge, "namespace": plan.namespace}
        if request.operation == "remove_network":
            self._require_capability(request, OMEGA_CAP_NET_ADMIN, "network")
            plan = self._plan(request.payload)
            self.network.remove(plan)
            return {"removed": True, "bridge": plan.bridge, "namespace": plan.namespace}
        if request.operation == "create_cgroup":
            self._require_capability(request, "omega.cgroup.admin", "cgroup")
            name = self._safe_name(request.payload.get("name"))
            limits = request.payload.get("limits", {})
            if not isinstance(limits, dict):
                raise PrivilegedHostError("cgroup limits must be a mapping")
            path = CgroupV2Controller().create(name, limits={str(k): str(v) for k, v in limits.items()})
            return {"path": str(path)}
        if request.operation == "attach_cgroup":
            path = Path(str(request.payload.get("path", ""))).resolve()
            if Path("/sys/fs/cgroup") not in path.parents:
                raise PrivilegedHostError("cgroup path is outside /sys/fs/cgroup")
            pid = int(request.payload.get("pid", 0))
            if pid <= 1:
                raise PrivilegedHostError("refusing to attach init or invalid pid")
            CgroupV2Controller().attach(path, pid)
            return {"attached": True, "pid": pid}
        raise PrivilegedHostError("operation is not implemented")

    def _require_capability(self, request: HostRequest, scope: str, resource: str) -> None:
        token = request.payload.get("capability")
        if not isinstance(token, str):
            raise PrivilegedHostError("capability token is required")
        try:
            self.capabilities.verify(token, required_scope=scope, resource=resource)
        except CapabilityError as exc:
            raise PrivilegedHostError(str(exc)) from exc

    def _plan(self, payload: dict[str, Any]) -> BridgePlan:
        values = {key: payload.get(key) for key in ("bridge", "namespace", "host_veth", "peer_veth", "address")}
        if not all(isinstance(value, str) for value in values.values()):
            raise PrivilegedHostError("network operation requires bridge, namespace, veth names and address")
        return self.network.plan(**values)

    @staticmethod
    def _safe_name(value: Any) -> str:
        if not isinstance(value, str) or not value or "/" in value or value in {".", ".."}:
            raise PrivilegedHostError("invalid name")
        return value

    @staticmethod
    def _canonical(envelope: dict[str, Any], *, without_signature: bool) -> bytes:
        value = dict(envelope)
        if without_signature:
            value.pop("signature", None)
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")

    @staticmethod
    def _error(message: str) -> dict[str, Any]:
        return {"ok": False, "error": message[:512]}


class _UnixHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        raw = self.rfile.read(64 * 1024 + 1)
        result = self.server.agent.process(raw)  # type: ignore[attr-defined]
        self.wfile.write(json.dumps(result, sort_keys=True).encode("utf-8"))


class PrivilegedHostServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str | Path, agent: PrivilegedHost) -> None:
        socket_path = Path(path)
        socket_path.parent.mkdir(parents=True, exist_ok=True)
        if socket_path.exists():
            socket_path.unlink()
        super().__init__(str(socket_path), _UnixHandler)
        self.agent = agent
        os.chmod(socket_path, 0o660)


def _cli() -> int:
    parser = argparse.ArgumentParser(prog="omega-privileged-host")
    parser.add_argument("--socket", default="/run/omega/sms-gateway.sock")
    parser.add_argument("--secret-file", required=True)
    parser.add_argument("--capability-secret-file", required=True)
    args = parser.parse_args()
    secret = Path(args.secret_file).read_bytes().strip()
    capability_secret = Path(args.capability_secret_file).read_bytes().strip()
    server = PrivilegedHostServer(args.socket, PrivilegedHost(secret=secret, capability_secret=capability_secret, socket_path=args.socket))
    try:
        server.serve_forever()
    finally:
        server.server_close()
        Path(args.socket).unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
