import json
import sys
import time
from pathlib import Path

import pytest

from runtime.omega_compose import ComposeError, ComposeProject
from runtime.omega_engine import RootlessEngine


def test_engine_starts_tracks_logs_and_stops(tmp_path):
    engine = RootlessEngine(tmp_path / "engine")
    record = engine.start(
        "worker",
        [sys.executable, "-c", "print('worker-ready', flush=True); time.sleep(30)"],
    )
    assert record.pid > 0
    assert engine.status()[0]["running"] is True

    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and "worker-ready" not in engine.logs("worker"):
        time.sleep(0.02)
    assert "worker-ready" in engine.logs("worker")

    engine.stop("worker")
    assert engine.status()[0]["running"] is False


def test_engine_never_uses_a_shell(tmp_path):
    engine = RootlessEngine(tmp_path / "engine")
    with pytest.raises(FileNotFoundError):
        engine.start("bad", ["definitely-not-a-shell-command"])


def test_compose_orders_dependencies_and_runs_healthcheck(tmp_path):
    marker = tmp_path / "healthy"
    config = {
        "services": {
            "database": {
                "command": [
                    sys.executable,
                    "-c",
                    f"from pathlib import Path; Path({str(marker)!r}).write_text('ok'); import time; time.sleep(30)",
                ],
            },
            "backend": {
                "depends_on": ["database"],
                "command": [sys.executable, "-c", "import time; time.sleep(30)"],
                "healthcheck": {
                    "test": [sys.executable, "-c", f"from pathlib import Path; raise SystemExit(0 if Path({str(marker)!r}).exists() else 1)"],
                },
            },
        }
    }
    project = ComposeProject(config, root=tmp_path / "engine")
    assert project.up() == ["database", "backend"]
    assert [row["name"] for row in project.ps()] == ["backend", "database"]
    project.down()
    assert all(row["running"] is False for row in project.ps())


def test_compose_rejects_dependency_cycles(tmp_path):
    with pytest.raises(ComposeError, match="cycle"):
        ComposeProject(
            {
                "services": {
                    "a": {"command": [sys.executable, "-c", "pass"], "depends_on": ["b"]},
                    "b": {"command": [sys.executable, "-c", "pass"], "depends_on": ["a"]},
                }
            },
            root=tmp_path / "engine",
        )
