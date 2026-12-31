"""Deterministic userspace service network for the rootless runtime."""
from __future__ import annotations

import hashlib
import ipaddress
import json
from dataclasses import dataclass
from pathlib import Path


class NetworkError(RuntimeError):
    pass


@dataclass(frozen=True)
class Endpoint:
    network: str
    service: str
    address: str
    aliases: tuple[str, ...]


class VirtualNetworkManager:
    """Provides deterministic service discovery without privileged veth setup.

    The manager produces an isolated service map and environment metadata. When
    kernel networking is available, the engine may additionally request a
    network namespace; the map itself never claims external connectivity.
    """

    def __init__(self, root: str | Path = ".omega-engine/networks") -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def create(self, name: str, subnet: str = "10.240.0.0/24") -> dict[str, object]:
        if not name or "/" in name:
            raise NetworkError("invalid network name")
        network = ipaddress.ip_network(subnet, strict=True)
        if network.version != 4 or network.prefixlen > 28:
            raise NetworkError("network must be an IPv4 /16-/28 subnet")
        data = {"name": name, "subnet": str(network), "endpoints": {}}
        self._path(name).write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        return data

    def connect(self, network_name: str, service: str, *, aliases: tuple[str, ...] = ()) -> Endpoint:
        data = self._load(network_name)
        if service in data["endpoints"]:
            return self.resolve(network_name, service)
        network = ipaddress.ip_network(data["subnet"])
        used = {value["address"] for value in data["endpoints"].values()}
        for host in network.hosts():
            address = str(host)
            if address not in used and address != str(network.network_address + 1):
                break
        else:
            raise NetworkError("network address pool exhausted")
        data["endpoints"][service] = {"address": address, "aliases": list(aliases)}
        self._save(network_name, data)
        return Endpoint(network_name, service, address, aliases)

    def resolve(self, network_name: str, service_or_alias: str) -> Endpoint:
        data = self._load(network_name)
        for service, value in data["endpoints"].items():
            if service == service_or_alias or service_or_alias in value["aliases"]:
                return Endpoint(
                    network_name,
                    service,
                    value["address"],
                    tuple(value["aliases"]),
                )
        raise NetworkError(f"service not found: {service_or_alias}")

    def environment(self, network_name: str, service: str) -> dict[str, str]:
        endpoint = self.resolve(network_name, service)
        return {
            "OMEGA_NETWORK": network_name,
            "OMEGA_SERVICE_NAME": endpoint.service,
            "OMEGA_SERVICE_IP": endpoint.address,
        }

    def remove(self, name: str) -> None:
        path = self._path(name)
        if path.exists():
            path.unlink()

    def _path(self, name: str) -> Path:
        return self.root / f"{name}.json"

    def _load(self, name: str) -> dict[str, object]:
        path = self._path(name)
        if not path.exists():
            raise NetworkError(f"network not found: {name}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _save(self, name: str, data: dict[str, object]) -> None:
        self._path(name).write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
