"""Bezpieczny adapter aplikacji do opcjonalnego uprzywilejowanego hosta Omega.

Backend pozostaje nieuprzywilejowany. Mutacje sieci/cgroup są dostępne wyłącznie
przez podpisany Unix socket hosta i wymagają osobnego, krótkotrwałego tokenu
OMEGA_CAP_NET_ADMIN. Brak agenta nigdy nie wyłącza funkcji SMS.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from runtime.omega_executor import PrivilegedExecutor, PrivilegedExecutorError
except ImportError:  # Docker backend może nie mieć pakietu host-runtime.
    PrivilegedExecutor = None  # type: ignore[assignment,misc]

    class PrivilegedExecutorError(RuntimeError):
        pass


class PrivilegedRuntimeAdapter:
    def __init__(self, config: Any) -> None:
        self.enabled = bool(getattr(config, "omega_runtime_enabled", False))
        self.socket_path = Path(getattr(config, "omega_privileged_socket", "/run/omega/sms-gateway.sock"))
        self.secret_file = Path(getattr(config, "omega_host_secret_file", "/etc/omega/sms-gateway.host.secret"))
        token_path = str(getattr(config, "omega_capability_token_file", "") or "")
        self.capability_file = Path(token_path) if token_path else None
        self.timeout = float(getattr(config, "omega_runtime_timeout_seconds", 5.0))
        self._config = config

    def describe(self) -> dict[str, Any]:
        host_secret = self.secret_file.is_file()
        socket_present = self.socket_path.exists()
        capability_present = bool(self.capability_file and self.capability_file.is_file())
        if not self.enabled:
            state = "disabled"
        elif not host_secret or not socket_present:
            state = "blocked"
        else:
            state = "ready"
        return {
            "enabled": self.enabled,
            "state": state,
            "socket_present": socket_present,
            "host_secret_present": host_secret,
            "capability_token_present": capability_present,
            "mutations_authorized": self.enabled and host_secret and socket_present and capability_present,
            "isolation": "signed-unix-socket",
        }

    def _executor(self) -> Any:
        if not self.enabled:
            raise PrivilegedExecutorError("privileged runtime is disabled")
        if PrivilegedExecutor is None:
            raise PrivilegedExecutorError("runtime package is not present in backend image")
        if not self.secret_file.is_file():
            raise PrivilegedExecutorError("host secret file is unavailable")
        secret = self.secret_file.read_bytes().strip()
        token = self.capability_file.read_text(encoding="utf-8").strip() if self.capability_file and self.capability_file.is_file() else None
        return PrivilegedExecutor(
            socket_path=self.socket_path,
            secret=secret,
            timeout=self.timeout,
            capability_token=token,
        )

    def probe(self) -> dict[str, Any]:
        try:
            return {"status": "ready", "probe": self._executor().probe()}
        except (OSError, ValueError, PrivilegedExecutorError) as exc:
            return {"status": "unavailable", "reason": str(exc)}

    def plan_network(self, **payload: str) -> dict[str, Any]:
        return self._executor().plan_network(**payload)

    def apply_network(self, **payload: str) -> dict[str, Any]:
        return self._executor().apply_network(**payload)

    def remove_network(self, **payload: str) -> dict[str, Any]:
        return self._executor().remove_network(**payload)


privileged_runtime = PrivilegedRuntimeAdapter(__import__("app.config", fromlist=["settings"]).settings)
