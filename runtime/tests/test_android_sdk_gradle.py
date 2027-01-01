import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from runtime.omega_android_sdk import AndroidSdkError, AndroidSdkManifest, AndroidSdkProvisioner, SdkComponent
from runtime.omega_gradle import GradleToolchainError, GradleToolchainSpec, OmegaGradleToolchain


def _component() -> SdkComponent:
    return SdkComponent("platforms_android_37", "37", "a" * 64)


def test_android_manifest_and_safe_archive_install(tmp_path):
    archive = tmp_path / "sdk.zip"
    with zipfile.ZipFile(archive, "w") as source:
        source.writestr("platforms/android-37/package.xml", "omega")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    provisioner = AndroidSdkProvisioner(tmp_path / "sdk")
    installed = provisioner.install_archive(archive, expected_sha256=digest, component=_component())
    assert (installed / "platforms/android-37/package.xml").read_text() == "omega"
    manifest = AndroidSdkManifest(37, "35.0.0", (_component(),))
    assert manifest.canonical()["api_level"] == 37
    repo_manifest = AndroidSdkManifest.from_json(Path(__file__).parents[2] / "android-native/sdk.lock.json")
    assert repo_manifest.api_level == 37


def test_android_archive_rejects_traversal(tmp_path):
    archive = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive, "w") as source:
        source.writestr("../escape", "no")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(AndroidSdkError, match="traversal"):
        AndroidSdkProvisioner(tmp_path / "sdk").install_archive(archive, expected_sha256=digest, component=_component())


def test_gradle_toolchain_is_reproducible_and_allow_listed(tmp_path):
    source = tmp_path / "settings.gradle.kts"
    source.write_text("pluginManagement {}", encoding="utf-8")
    spec = GradleToolchainSpec("8.13", 17, "8.13.2", "2.2.21", "0" * 64)
    toolchain = OmegaGradleToolchain(spec, project_root=tmp_path)
    first = toolchain.plan("check", source_files=[source])
    second = toolchain.plan("check", source_files=[source])
    assert first.fingerprint == second.fingerprint
    assert first.command[1:3] == ("--no-daemon", "--offline")
    with pytest.raises(GradleToolchainError):
        toolchain.plan("publish", source_files=[source])
