"""Reproducible, allow-listed Gradle toolchain contract."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class GradleToolchainError(ValueError):
    pass


@dataclass(frozen=True)
class GradleToolchainSpec:
    gradle_version: str
    java_major: int
    android_gradle_plugin: str
    kotlin_version: str
    wrapper_sha256: str
    allowed_tasks: tuple[str, ...] = ("assembleDebug", "test", "lint", "check")

    def __post_init__(self) -> None:
        if not all(self._version_part(value) for value in (self.gradle_version, self.android_gradle_plugin, self.kotlin_version)):
            raise GradleToolchainError("toolchain versions must be explicit")
        if not 8 <= self.java_major <= 30 or len(self.wrapper_sha256) != 64:
            raise GradleToolchainError("invalid Java or wrapper digest")
        if any(not task or ":" in task or " " in task for task in self.allowed_tasks):
            raise GradleToolchainError("invalid Gradle task allow-list")

    @staticmethod
    def _version_part(value: str) -> bool:
        return bool(value and all(part.isdigit() for part in value.split(".") if part))

    def canonical(self) -> dict[str, Any]:
        return {
            "gradle_version": self.gradle_version,
            "java_major": self.java_major,
            "android_gradle_plugin": self.android_gradle_plugin,
            "kotlin_version": self.kotlin_version,
            "wrapper_sha256": self.wrapper_sha256,
            "allowed_tasks": list(self.allowed_tasks),
        }


@dataclass(frozen=True)
class ToolchainProbe:
    java: str | None
    gradle: str | None
    gradle_user_home: str


@dataclass(frozen=True)
class BuildPlan:
    task: str
    command: tuple[str, ...]
    fingerprint: str
    executable: str | None


class OmegaGradleToolchain:
    def __init__(self, spec: GradleToolchainSpec, *, project_root: str | Path) -> None:
        self.spec = spec
        self.project_root = Path(project_root).resolve()

    def probe(self) -> ToolchainProbe:
        return ToolchainProbe(shutil.which("java"), shutil.which("gradle"), str(self.project_root / ".gradle-user-home"))

    def fingerprint(self, source_files: list[str | Path]) -> str:
        digest = hashlib.sha256()
        digest.update(json.dumps(self.spec.canonical(), sort_keys=True, separators=(",", ":")).encode())
        for source in sorted((Path(item) for item in source_files), key=lambda path: str(path)):
            resolved = source.resolve()
            if self.project_root not in resolved.parents and resolved != self.project_root:
                raise GradleToolchainError("source file escaped project root")
            digest.update(str(resolved.relative_to(self.project_root)).encode())
            digest.update(hashlib.sha256(resolved.read_bytes()).digest())
        return digest.hexdigest()

    def plan(self, task: str, *, source_files: list[str | Path] = ()) -> BuildPlan:
        if task not in self.spec.allowed_tasks:
            raise GradleToolchainError("Gradle task is not in the allow-list")
        executable = self.probe().gradle
        return BuildPlan(task, (executable or "gradle", "--no-daemon", "--offline", task), self.fingerprint(source_files), executable)

    def run(self, plan: BuildPlan) -> subprocess.CompletedProcess[str]:
        if plan.task not in self.spec.allowed_tasks or plan.executable is None:
            raise GradleToolchainError("approved Gradle executable is unavailable")
        return subprocess.run(plan.command, cwd=self.project_root, check=False, text=True, capture_output=True)
