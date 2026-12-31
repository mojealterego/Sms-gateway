"""Compose-like orchestrator for the rootless Omega Engine."""
from __future__ import annotations

import argparse
import json
import shlex
import time
from pathlib import Path
from typing import Any

try:
    from .omega_engine import EngineError, RootlessEngine
    from .omega_docker import DockerEquivalent, OciError
    from .omega_postgres import OmegaPostgres
    from .omega_rabbitmq import OmegaRabbitMQ
    from .omega_network import VirtualNetworkManager
except ImportError:  # direct script execution
    from omega_engine import EngineError, RootlessEngine
    from omega_docker import DockerEquivalent, OciError
    from omega_postgres import OmegaPostgres
    from omega_rabbitmq import OmegaRabbitMQ
    from omega_network import VirtualNetworkManager


class ComposeError(RuntimeError):
    pass


def load_config(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    raw = source.read_text(encoding="utf-8")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise ComposeError(
                "YAML requires PyYAML; use JSON-compatible YAML or install PyYAML"
            ) from exc
        value = yaml.safe_load(raw)
    if not isinstance(value, dict) or not isinstance(value.get("services"), dict):
        raise ComposeError("compose file must contain a services mapping")
    return value


def _argv(value: Any) -> list[str]:
    if isinstance(value, list) and all(isinstance(item, (str, int, float)) for item in value):
        return [str(item) for item in value]
    if isinstance(value, str) and value.strip():
        return shlex.split(value)
    raise ComposeError("service command must be a non-empty argv list or string")


def _dependencies(spec: dict[str, Any]) -> list[str]:
    value = spec.get("depends_on", [])
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    if isinstance(value, dict) and all(isinstance(item, str) for item in value):
        return list(value)
    raise ComposeError("depends_on must be a list or mapping")


class ComposeProject:
    def __init__(self, config: dict[str, Any], *, root: str | Path = ".omega-engine") -> None:
        self.config = config
        self.services = config["services"]
        self.engine = RootlessEngine(root)
        self.docker = DockerEquivalent(root)
        self.images: dict[str, str] = {}
        self.internal: dict[str, Any] = {}
        self.network_manager = VirtualNetworkManager(Path(root) / "networks")
        network = config.get("omega_network")
        self.network_name = None
        self.network_subnet = "10.240.0.0/24"
        if network is not None:
            if isinstance(network, str):
                self.network_name = network
            elif isinstance(network, dict) and isinstance(network.get("name"), str):
                self.network_name = network["name"]
                self.network_subnet = str(network.get("subnet", self.network_subnet))
            else:
                raise ComposeError("omega_network must be a name or mapping")
            self.network_manager.create(self.network_name, self.network_subnet)
        self._validate()

    def _validate(self) -> None:
        for name, spec in self.services.items():
            if not isinstance(name, str) or not isinstance(spec, dict):
                raise ComposeError("service names and definitions must be mappings")
            role = spec.get("x-omega-role")
            if role not in {None, "postgres", "rabbitmq"}:
                raise ComposeError(f"service {name} has unsupported x-omega-role")
            if role is None and "command" not in spec and "build" not in spec and "image" not in spec:
                raise ComposeError(f"service {name} requires command, build or image")
            if "build" in spec and not isinstance(spec["build"], (str, dict)):
                raise ComposeError(f"service {name} build must be a path or mapping")
            for dependency in _dependencies(spec):
                if dependency not in self.services:
                    raise ComposeError(f"service {name} depends on unknown service {dependency}")
        self._order()

    def _order(self) -> list[str]:
        pending = set(self.services)
        result: list[str] = []
        while pending:
            ready = sorted(
                name for name in pending
                if all(dep in result for dep in _dependencies(self.services[name]))
            )
            if not ready:
                raise ComposeError("dependency cycle detected")
            result.extend(ready)
            pending.difference_update(ready)
        return result

    def up(self, *, health_timeout: float = 10.0) -> list[str]:
        started: list[str] = []
        try:
            for name in self._order():
                spec = self.services[name]
                environment = {
                    str(key): str(value)
                    for key, value in (spec.get("environment") or {}).items()
                }
                if self.network_name:
                    endpoint = self.network_manager.connect(
                        self.network_name,
                        name,
                        aliases=tuple(spec.get("aliases", [])),
                    )
                    environment.update(self.network_manager.environment(self.network_name, name))
                role = spec.get("x-omega-role")
                if role == "postgres":
                    self.internal[name] = OmegaPostgres(Path(self.engine.root) / "postgres" / f"{name}.db")
                    started.append(name)
                    continue
                if role == "rabbitmq":
                    self.internal[name] = OmegaRabbitMQ(Path(self.engine.root) / "rabbitmq" / f"{name}.db")
                    started.append(name)
                    continue
                command = _argv(spec["command"]) if "command" in spec else None
                image = spec.get("image")
                if "build" in spec:
                    build_spec = spec["build"]
                    context = build_spec if isinstance(build_spec, str) else build_spec.get("context", ".")
                    if not isinstance(context, str):
                        raise ComposeError(f"service {name} build context must be a path")
                    image = str(image or f"omega-{name}-local").replace("/", "-").replace(":", "-")
                    if command is None:
                        raise ComposeError(f"service {name} requires command when build is used")
                    self.docker.build(
                        image,
                        context,
                        command=command,
                        environment=environment,
                        working_dir=str(spec.get("working_dir", "/")),
                    )
                    self.images[name] = image
                if image and "build" not in spec:
                    raise ComposeError(f"service {name} image requires a locally built Omega image")
                if image and "build" in spec:
                    record = self.docker.run(
                        image,
                        name,
                        command=command,
                        environment=environment,
                        isolation=str(spec.get("isolation", "process")),
                    )
                else:
                    record = self.engine.start(
                        name,
                        command or [],
                        environment=environment,
                        working_dir=spec.get("working_dir"),
                    )
                started.append(name)
                health = spec.get("healthcheck")
                if health:
                    command = _argv(health["test"] if isinstance(health, dict) else health)
                    deadline = time.monotonic() + health_timeout
                    while time.monotonic() < deadline:
                        if self.engine.healthcheck(
                            command,
                            environment=spec.get("environment") or {},
                            working_dir=spec.get("working_dir"),
                        ):
                            break
                        time.sleep(0.1)
                    else:
                        raise ComposeError(f"healthcheck failed: {name}")
                _ = record
        except (EngineError, OSError) as exc:
            for name in reversed(started):
                self.engine.stop(name)
            raise ComposeError(str(exc)) from exc
        return started

    def down(self) -> None:
        for name in reversed(self._order()):
            if name in self.internal:
                self.internal[name].close()
                continue
            self.engine.stop(name)
        self.internal.clear()

    def ps(self) -> list[dict[str, object]]:
        rows = self.engine.status()
        for name, service in sorted(self.internal.items()):
            health = service.health()
            rows.append({"name": name, "running": health["status"] == "ok", "omega_role": self.services[name]["x-omega-role"], "health": health})
        return rows


def _cli() -> int:
    parser = argparse.ArgumentParser(prog="omega-compose")
    parser.add_argument("-f", "--file", default="runtime/omega-compose.json")
    parser.add_argument("--root", default=".omega-engine")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("up")
    sub.add_parser("down")
    sub.add_parser("ps")
    args = parser.parse_args()
    project = ComposeProject(load_config(args.file), root=args.root)
    if args.action == "up":
        print("\n".join(project.up()))
    elif args.action == "down":
        project.down()
    else:
        print(json.dumps(project.ps(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
