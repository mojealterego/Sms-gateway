import io
import tarfile

import pytest

from runtime.omega_network import NetworkError, VirtualNetworkManager
from runtime.omega_oci import OciImageStore
from runtime.omega_registry import LocalOciRegistry
from runtime.omega_snapshotter import LayerSnapshotter, SnapshotError


def make_image(tmp_path):
    source = tmp_path / "context"
    source.mkdir()
    (source / "file.txt").write_text("base", encoding="utf-8")
    store = OciImageStore(tmp_path / "images")
    layer = store.layer_from_directory(source)
    return store, store.create_image("base", layers=[layer])


def test_registry_push_pull_deduplicates_and_preserves_manifest(tmp_path):
    store, image = make_image(tmp_path)
    registry = LocalOciRegistry(tmp_path / "registry", image_store=store)

    digest = registry.push("base", repository="sms-gateway", tag="v1")
    pulled = registry.pull(repository="sms-gateway", tag="v1", name="pulled")
    assert digest == pulled.digest
    assert registry.list_tags("sms-gateway") == ["v1"]
    assert store.get("pulled").manifest == image.manifest


def test_snapshotter_applies_whiteouts(tmp_path):
    layer = tmp_path / "layer.tar"
    with tarfile.open(layer, "w") as archive:
        data = b"replacement"
        info = tarfile.TarInfo("file.txt")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
        opaque = tarfile.TarInfo(".wh.deleted.txt")
        archive.addfile(opaque)
    root = tmp_path / "root"
    root.mkdir()
    (root / "file.txt").write_text("old", encoding="utf-8")
    (root / "deleted.txt").write_text("remove", encoding="utf-8")
    LayerSnapshotter(tmp_path / "snapshots").apply_tar_layers(root, [layer])
    assert (root / "file.txt").read_text(encoding="utf-8") == "replacement"
    assert not (root / "deleted.txt").exists()


def test_snapshotter_rejects_path_traversal(tmp_path):
    layer = tmp_path / "evil.tar"
    with tarfile.open(layer, "w") as archive:
        archive.addfile(tarfile.TarInfo("../../escape"))
    with pytest.raises(SnapshotError, match="path traversal"):
        LayerSnapshotter(tmp_path / "snapshots").apply_tar_layers(tmp_path / "root", [layer])


def test_network_manager_assigns_stable_service_addresses(tmp_path):
    manager = VirtualNetworkManager(tmp_path / "networks")
    manager.create("sms", "10.240.0.0/28")
    first = manager.connect("sms", "postgres", aliases=("db",))
    second = manager.connect("sms", "rabbitmq")
    assert manager.resolve("sms", "db") == first
    assert manager.environment("sms", "rabbitmq")["OMEGA_SERVICE_IP"] == second.address
    assert first.address != second.address


def test_network_manager_rejects_unknown_service(tmp_path):
    manager = VirtualNetworkManager(tmp_path / "networks")
    manager.create("sms")
    with pytest.raises(NetworkError, match="not found"):
        manager.resolve("sms", "missing")
