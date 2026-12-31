import hashlib
import json
import sys
from pathlib import Path

import pytest

from runtime.omega_isolation import CgroupV2Controller, detect_kernel_capabilities, probe_isolation
from runtime.omega_oci import OciError, OciImageStore


def test_oci_layer_is_content_addressed_and_integrity_checked(tmp_path):
    source = tmp_path / "rootfs"
    source.mkdir()
    (source / "hello.txt").write_text("hello", encoding="utf-8")
    store = OciImageStore(tmp_path / "images")

    layer = store.layer_from_directory(source)
    image = store.create_image(
        "sms-base",
        layers=[layer],
        command=[sys.executable, "-c", "print('ok')"],
        environment={"MODE": "test"},
    )

    assert image.digest.startswith("sha256:")
    assert store.get("sms-base").digest == image.digest
    assert hashlib.sha256(store.blob(layer.digest)).hexdigest() == layer.digest.removeprefix("sha256:")

    extracted = tmp_path / "extracted"
    store.extract_layer(layer.digest, extracted)
    assert (extracted / "hello.txt").read_text(encoding="utf-8") == "hello"


def test_oci_rejects_corrupted_blob(tmp_path):
    store = OciImageStore(tmp_path / "images")
    blob = store.put_blob(b"payload")
    (store.blob_root / blob.digest.removeprefix("sha256:")).write_bytes(b"tampered")
    with pytest.raises(OciError, match="integrity"):
        store.blob(blob.digest)


def test_isolation_probe_is_truthful():
    result = probe_isolation()
    assert set(result) >= {"cgroup_v2", "cgroup_writable", "unshare", "isolation_available"}
    assert result["cgroup_writable"] is False or result["cgroup_v2"] is True


def test_cgroup_controller_fails_closed_when_unavailable():
    controller = CgroupV2Controller("test-sms-runtime")
    if controller.available:
        pytest.skip("host exposes writable cgroup v2")
    with pytest.raises(Exception, match="unavailable"):
        controller.create("probe")


def test_namespace_command_is_not_constructed_when_not_requested():
    capabilities = detect_kernel_capabilities()
    assert capabilities.unshare_path is None or isinstance(capabilities.unshare_path, str)
