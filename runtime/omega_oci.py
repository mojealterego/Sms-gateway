"""Minimal OCI image store with deterministic content-addressed layers."""
from __future__ import annotations

import hashlib
import json
import os
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


OCI_IMAGE_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
OCI_IMAGE_CONFIG = "application/vnd.oci.image.config.v1+json"
OCI_LAYER_TAR = "application/vnd.oci.image.layer.v1.tar"


class OciError(RuntimeError):
    pass


@dataclass(frozen=True)
class Descriptor:
    mediaType: str
    digest: str
    size: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "mediaType": self.mediaType,
            "digest": self.digest,
            "size": self.size,
        }


@dataclass(frozen=True)
class ImageReference:
    name: str
    digest: str
    manifest: dict[str, Any]


class OciImageStore:
    def __init__(self, root: str | Path = ".omega-engine/images") -> None:
        self.root = Path(root).resolve()
        self.blob_root = self.root / "blobs" / "sha256"
        self.manifest_root = self.root / "manifests"
        self.blob_root.mkdir(parents=True, exist_ok=True)
        self.manifest_root.mkdir(parents=True, exist_ok=True)

    def put_blob(self, data: bytes) -> Descriptor:
        digest = hashlib.sha256(data).hexdigest()
        path = self.blob_root / digest
        if not path.exists():
            path.write_bytes(data)
        return Descriptor(
            mediaType="application/octet-stream",
            digest=f"sha256:{digest}",
            size=len(data),
        )

    def layer_from_directory(self, directory: str | Path) -> Descriptor:
        source = Path(directory).resolve()
        if not source.is_dir():
            raise OciError(f"layer source is not a directory: {source}")
        with tempfile.NamedTemporaryFile() as temp:
            with tarfile.open(fileobj=temp, mode="w") as archive:
                for path in sorted(source.rglob("*")):
                    relative = path.relative_to(source)
                    info = archive.gettarinfo(str(path), arcname=str(relative))
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mtime = 0
                    if path.is_file():
                        with path.open("rb") as handle:
                            archive.addfile(info, handle)
                    else:
                        archive.addfile(info)
            temp.flush()
            temp.seek(0)
            descriptor = self.put_blob(temp.read())
        return Descriptor(
            mediaType=OCI_LAYER_TAR,
            digest=descriptor.digest,
            size=descriptor.size,
        )

    def create_image(
        self,
        name: str,
        *,
        layers: Iterable[Descriptor],
        command: list[str] | None = None,
        environment: dict[str, str] | None = None,
        working_dir: str = "/",
    ) -> ImageReference:
        if not name or "/" in name or name in {".", ".."}:
            raise OciError("invalid image name")
        layers = tuple(layers)
        config = {
            "architecture": os.uname().machine,
            "os": "linux",
            "config": {
                "Cmd": command or [],
                "Env": [f"{key}={value}" for key, value in sorted((environment or {}).items())],
                "WorkingDir": working_dir,
            },
            "rootfs": {
                "type": "layers",
                "diff_ids": [item.digest for item in layers],
            },
        }
        config_data = json.dumps(config, sort_keys=True, separators=(",", ":")).encode()
        config_descriptor = self.put_blob(config_data)
        config_descriptor = Descriptor(OCI_IMAGE_CONFIG, config_descriptor.digest, config_descriptor.size)
        manifest = {
            "schemaVersion": 2,
            "mediaType": OCI_IMAGE_MANIFEST,
            "config": config_descriptor.as_dict(),
            "layers": [item.as_dict() for item in layers],
        }
        manifest_data = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        manifest_descriptor = self.put_blob(manifest_data)
        digest = manifest_descriptor.digest.removeprefix("sha256:")
        (self.manifest_root / f"{name}.json").write_bytes(manifest_data)
        return ImageReference(name=name, digest=f"sha256:{digest}", manifest=manifest)

    def get(self, name: str) -> ImageReference:
        path = self.manifest_root / f"{name}.json"
        if not path.exists():
            raise OciError(f"image not found: {name}")
        manifest_data = path.read_bytes()
        manifest = json.loads(manifest_data)
        digest = hashlib.sha256(manifest_data).hexdigest()
        return ImageReference(name=name, digest=f"sha256:{digest}", manifest=manifest)

    def blob(self, digest: str) -> bytes:
        normalized = digest.removeprefix("sha256:")
        if len(normalized) != 64 or any(char not in "0123456789abcdef" for char in normalized):
            raise OciError("invalid blob digest")
        path = self.blob_root / normalized
        if not path.exists():
            raise OciError(f"blob not found: {digest}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != normalized:
            raise OciError(f"blob integrity check failed: {digest}")
        return data

    def extract_layer(self, digest: str, destination: str | Path) -> None:
        root = Path(destination).resolve()
        root.mkdir(parents=True, exist_ok=True)
        with tarfile.open(fileobj=__import__("io").BytesIO(self.blob(digest)), mode="r:") as archive:
            for member in archive.getmembers():
                target = (root / member.name).resolve()
                if target != root and root not in target.parents:
                    raise OciError("layer contains path traversal")
            try:
                archive.extractall(root, filter="data")
            except TypeError:  # Python < 3.12
                archive.extractall(root)
