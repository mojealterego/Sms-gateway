#!/usr/bin/env python3
"""Rootless verification for the SMS Gateway when Docker is unavailable.

It executes the pure communication and in-process infrastructure contracts.
Use --full to delegate to the repository's complete pytest suite; that command
still requires the pinned backend dependencies and real integration services.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))


def check_syntax() -> None:
    paths = [
        ROOT / "backend/app/communication_catalog.py",
        ROOT / "backend/app/communication_emulators.py",
        ROOT / "backend/app/local_infra.py",
        ROOT / "backend/app/security_intelligence.py",
        ROOT / "backend/app/privileged_runtime.py",
    ]
    for path in paths:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


async def check_contracts() -> None:
    from app.communication_emulators import CommunicationEmulator
    from app.local_infra import LocalSmsIntegrationHarness

    emulator = CommunicationEmulator()
    event = emulator.emit(
        profile="bluetooth",
        payload_kind="metadata",
        payload={"device_id": "virtual-1", "rssi": -42},
    )
    assert event["hardware_access"] is False
    assert emulator.verify(event)

    harness = LocalSmsIntegrationHarness()
    await harness.db.insert_job("job-1", {"to": "+48123456789"})
    await harness.broker.publish({"job_id": "job-1"})
    await harness.broker.publish({"job_id": "job-1"})
    results = await asyncio.gather(
        harness.submit_once("job-1", "worker-a"),
        harness.submit_once("job-1", "worker-b"),
    )
    assert sorted(results) == [False, True]
    assert harness.submissions == ["job-1"]
    assert harness.db.jobs["job-1"].attempts == 1


def check_compose_source() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for service in ("postgres:", "rabbitmq:", "backend:", "frontend:"):
        assert service in compose, f"missing compose service: {service}"
    assert "dockerfile: backend/Dockerfile" in compose
    assert "OMEGA_RUNTIME_ENABLED" in compose


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    args = parser.parse_args()
    check_syntax()
    check_compose_source()
    if args.full:
        return subprocess.call([sys.executable, "-m", "pytest", "-q"], cwd=ROOT / "backend")
    asyncio.run(check_contracts())
    print("ROOTLESS PASS: syntax, virtual transports, atomic claim, duplicate delivery and Compose source checks")
    print("FULL PYTEST: not executed; use --full in an environment with pinned backend dependencies")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
