"""Rootless process engine used when Docker Engine is unavailable.

This is a deliberately bounded local runtime: it executes argv-based services in
per-service workspaces, tracks lifecycle and logs, and never invokes a shell.
It does not claim OCI image or kernel namespace compatibility.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

try:
    from .omega_isolation import CgroupV2Controller, IsolationError, isolated_argv
except ImportError:  # direct script execution
    from omega_isolation import CgroupV2Controller, IsolationError, isolated_argv


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProcessRecord:
    name: str
    pid: int
    command: tuple[str, ...]
    state_dir: Path


class RootlessEngine:
    def __init__(self, root: str | Path = ".omega-engine") -> None:
        self.root = Path(root).resolve()
        self.state_root = self.root / "state"
        self.log_root = self.root / "logs"
        self.work_root = self.root / "work"
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        for path in (self.state_root, self.log_root, self.work_root):
            path.mkdir(parents=True, exist_ok=True)

    def start(
        self,
        name: str,
        command: Sequence[str],
        *,
        environment: Mapping[str, str] | None = None,
        working_dir: str | Path | None = None,
        isolation: str = "process",
        cgroup_limits: Mapping[str, str] | None = None,
    ) -> ProcessRecord:
        if not name or "/" in name or name in {".", ".."}:
            raise EngineError("invalid service name")
        argv = tuple(str(item) for item in command)
        if not argv or not argv[0]:
            raise EngineError("service command must not be empty")
        if isolation not in {"process", "userns"}:
            raise EngineError("isolation must be process or userns")
        launch_argv = argv
        if isolation == "userns":
            try:
                launch_argv = tuple(isolated_argv(argv))
            except IsolationError as exc:
                raise EngineError(str(exc)) from exc
        state_dir = self.state_root / name
        state_dir.mkdir(parents=True, exist_ok=True)
        existing = self._read_record(name)
        if existing and self.is_running(existing.pid):
            raise EngineError(f"service already running: {name}")

        log_path = self.log_root / f"{name}.log"
        env = os.environ.copy()
        env.update({str(key): str(value) for key, value in (environment or {}).items()})
        cwd = Path(working_dir).resolve() if working_dir else self.work_root / name
        cwd.mkdir(parents=True, exist_ok=True)
        with log_path.open("ab") as log_file:
            process = subprocess.Popen(
                launch_argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        self._processes[name] = process
        cgroup_path = None
        if cgroup_limits:
            try:
                controller = CgroupV2Controller()
                cgroup_path = str(controller.create(name, limits=cgroup_limits))
                controller.attach(Path(cgroup_path), process.pid)
            except (IsolationError, OSError) as exc:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=1)
                self._processes.pop(name, None)
                raise EngineError(str(exc)) from exc
        record = ProcessRecord(name, process.pid, argv, state_dir)
        (state_dir / "record.json").write_text(
            json.dumps(
                {
                    "name": record.name,
                    "pid": record.pid,
                    "command": list(record.command),
                    "state_dir": str(record.state_dir),
                    "cwd": str(cwd),
                    "launch_command": list(launch_argv),
                    "isolation": isolation,
                    "cgroup": cgroup_path,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        return record

    def stop(self, name: str, *, timeout: float = 10.0) -> None:
        record = self._read_record(name)
        if not record or not self.is_running(record.pid):
            return
        try:
            os.killpg(record.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.is_running(record.pid):
            time.sleep(0.05)
        if self.is_running(record.pid):
            try:
                os.killpg(record.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process = self._processes.get(name)
        if process is not None:
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            self._processes.pop(name, None)

    def status(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        if not self.state_root.exists():
            return rows
        for record_path in sorted(self.state_root.glob("*/record.json")):
            data = json.loads(record_path.read_text(encoding="utf-8"))
            data["running"] = self.is_running(int(data["pid"]))
            rows.append(data)
        return rows

    def logs(self, name: str, *, tail: int | None = None) -> str:
        path = self.log_root / f"{name}.log"
        if not path.exists():
            raise EngineError(f"no logs for service: {name}")
        content = path.read_text(encoding="utf-8", errors="replace")
        return "\n".join(content.splitlines()[-tail:]) if tail else content

    def healthcheck(
        self,
        command: Sequence[str],
        *,
        environment: Mapping[str, str] | None = None,
        working_dir: str | Path | None = None,
        timeout: float = 5.0,
    ) -> bool:
        env = os.environ.copy()
        env.update({str(key): str(value) for key, value in (environment or {}).items()})
        try:
            result = subprocess.run(
                [str(item) for item in command],
                cwd=working_dir,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    @staticmethod
    def is_running(pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        proc_stat = Path(f"/proc/{pid}/stat")
        if proc_stat.exists():
            try:
                state = proc_stat.read_text(encoding="utf-8").split()[2]
            except (OSError, IndexError):
                state = ""
            if state == "Z":
                return False
        return True

    def _read_record(self, name: str) -> ProcessRecord | None:
        path = self.state_root / name / "record.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return ProcessRecord(
            name=str(data["name"]),
            pid=int(data["pid"]),
            command=tuple(data["command"]),
            state_dir=Path(data["state_dir"]),
        )


def _cli() -> int:
    parser = argparse.ArgumentParser(prog="omega-engine")
    parser.add_argument("--root", default=".omega-engine")
    parser.add_argument("--isolation", choices=("process", "userns"), default="process")
    sub = parser.add_subparsers(dest="action", required=True)
    start = sub.add_parser("start")
    start.add_argument("name")
    start.add_argument("command", nargs=argparse.REMAINDER)
    stop = sub.add_parser("stop")
    stop.add_argument("name")
    sub.add_parser("status")
    logs = sub.add_parser("logs")
    logs.add_argument("name")
    logs.add_argument("--tail", type=int)
    args = parser.parse_args()
    engine = RootlessEngine(args.root)
    if args.action == "start":
        if args.command and args.command[0] == "--":
            args.command.pop(0)
        engine.start(args.name, args.command, isolation=args.isolation)
    elif args.action == "stop":
        engine.stop(args.name)
    elif args.action == "status":
        print(json.dumps(engine.status(), indent=2))
    elif args.action == "logs":
        print(engine.logs(args.name, tail=args.tail), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
