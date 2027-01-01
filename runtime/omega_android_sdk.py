"""Offline-first Android SDK catalog and integrity boundary.

The module does not pretend to download Google's SDK. It makes a complete,
verifiable SDK contract and can consume only an explicitly supplied local
archive with a matching SHA-256 digest.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class AndroidSdkError(ValueError):
    pass


@dataclass(frozen=True)
class SdkComponent:
    package: str
    version: str
    sha256: str
    required: bool = True

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_.;:-]+", self.package) or not self.version:
            raise AndroidSdkError("invalid Android SDK component identity")
        if not re.fullmatch(r"[0-9a-f]{64}", self.sha256):
            raise AndroidSdkError("SDK component must have an exact lowercase SHA-256")


@dataclass(frozen=True)
class AndroidSdkManifest:
    api_level: int
    build_tools: str
    components: tuple[SdkComponent, ...]
    schema: str = "omega-android-sdk-v1"

    def __post_init__(self) -> None:
        if not 21 <= self.api_level <= 100 or not re.fullmatch(r"\d+\.\d+\.\d+", self.build_tools):
            raise AndroidSdkError("invalid Android SDK version")
        if not self.components:
            raise AndroidSdkError("SDK manifest must contain components")
        if len({component.package for component in self.components}) != len(self.components):
            raise AndroidSdkError("SDK component packages must be unique")

    def canonical(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "api_level": self.api_level,
            "build_tools": self.build_tools,
            "components": [component.__dict__ for component in self.components],
        }

    @classmethod
    def from_json(cls, path: str | Path) -> "AndroidSdkManifest":
        try:
            value = json.loads(Path(path).read_text(encoding="utf-8"))
            components = tuple(SdkComponent(**item) for item in value["components"])
            return cls(int(value["api_level"]), str(value["build_tools"]), components, str(value.get("schema", "")))
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise AndroidSdkError("invalid Android SDK manifest") from exc


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class AndroidSdkProvisioner:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()

    def verify_archive(self, archive: str | Path, expected_sha256: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise AndroidSdkError("expected archive SHA-256 is invalid")
        actual = sha256_file(archive)
        if actual != expected_sha256:
            raise AndroidSdkError("SDK archive checksum mismatch")

    def install_archive(self, archive: str | Path, *, expected_sha256: str, component: SdkComponent) -> Path:
        self.verify_archive(archive, expected_sha256)
        destination = (self.root / component.package).resolve()
        if self.root not in destination.parents:
            raise AndroidSdkError("SDK destination escaped root")
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = destination.with_name(destination.name + ".staging")
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        try:
            self._extract_safe(Path(archive), staging)
            (staging / ".omega-component.json").write_text(json.dumps(component.__dict__, sort_keys=True), encoding="utf-8")
            if destination.exists():
                shutil.rmtree(destination)
            staging.rename(destination)
        except Exception:
            if staging.exists():
                shutil.rmtree(staging)
            raise
        return destination

    @staticmethod
    def _extract_safe(archive: Path, destination: Path) -> None:
        def safe_target(member: str) -> Path:
            target = (destination / member).resolve()
            if destination != target and destination not in target.parents:
                raise AndroidSdkError("archive contains path traversal")
            return target

        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as source:
                for item in source.infolist():
                    safe_target(item.filename)
                source.extractall(destination)
            return
        if tarfile.is_tarfile(archive):
            with tarfile.open(archive) as source:
                for item in source.getmembers():
                    safe_target(item.name)
                    if item.issym() or item.islnk():
                        raise AndroidSdkError("SDK archive links are not allowed")
                source.extractall(destination)
            return
        raise AndroidSdkError("SDK archive must be ZIP or TAR")
