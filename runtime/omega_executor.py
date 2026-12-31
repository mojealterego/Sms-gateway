"""Unprivileged client for the signed Omega privileged host agent."""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import secrets
import socket
import time
from pathlib import Path
from typing import Any


class PrivilegedExecutorError(RuntimeError):
    pass


class PrivilegedExecutor:
    def __init__(
        self,
        *,
        socket_path: str | Path = "/run/omega/sms-gateway.sock",
        secret: bytes,
        timeout: float = 10.0,
        clock: callable = time.time,
    ) -> None:
        if len(secret) < 32:
            raise ValueError("executor secret must contain at least 32 bytes")
        self.socket_path = str(socket_path)
        self.secret = secret
        self.timeout = timeout
        self.clock = clock

    def request(self, operation: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        envelope = {
            "operation": operation,
            "payload": payload or {},
            "nonce": secrets.token_hex(24),
            "timestamp": int(self.clock()),
            "signature": "",
        }
        unsigned = dict(envelope)
        unsigned.pop("signature")
        envelope["signature"] = hmac.new(
            self.secret,
            json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(self.timeout)
                client.connect(self.socket_path)
                client.sendall(json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8"))
                client.shutdown(socket.SHUT_WR)
                raw = client.recv(64 * 1024 + 1)
        except OSError as exc:
            raise PrivilegedExecutorError("privileged host is unavailable") from exc
        try:
            response = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise PrivilegedExecutorError("privileged host returned malformed response") from exc
        if not isinstance(response, dict) or response.get("ok") is not True:
            raise PrivilegedExecutorError(str(response.get("error", "privileged operation failed")))
        result = response.get("result")
        if not isinstance(result, dict):
            raise PrivilegedExecutorError("privileged host returned invalid result")
        return result

    def probe(self) -> dict[str, Any]:
        return self.request("probe")

    def plan_network(self, **payload: str) -> dict[str, Any]:
        return self.request("plan_network", payload)

    def apply_network(self, **payload: str) -> dict[str, Any]:
        return self.request("apply_network", payload)

    def remove_network(self, **payload: str) -> dict[str, Any]:
        return self.request("remove_network", payload)


def _cli() -> int:
    parser = argparse.ArgumentParser(prog="omega-executor")
    parser.add_argument("--socket", default="/run/omega/sms-gateway.sock")
    parser.add_argument("--secret-file", required=True)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("probe")
    plan = sub.add_parser("plan-network")
    for item in ("bridge", "namespace", "host-veth", "peer-veth", "address"):
        plan.add_argument(f"--{item}", required=True)
    args = parser.parse_args()
    client = PrivilegedExecutor(socket_path=args.socket, secret=Path(args.secret_file).read_bytes().strip())
    if args.operation == "probe":
        result = client.probe()
    else:
        result = client.plan_network(
            bridge=args.bridge,
            namespace=args.namespace,
            host_veth=args.host_veth,
            peer_veth=args.peer_veth,
            address=args.address,
        )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
