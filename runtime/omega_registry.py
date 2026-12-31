"""Local OCI registry and file transport for the Omega runtime."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any

from .omega_oci import Descriptor, OciError, OciImageStore, ImageReference


class RegistryError(RuntimeError):
    pass


class LocalOciRegistry:
    """A content-addressed, offline OCI registry.

    It mirrors the distribution model locally: repositories have tag manifests,
    while blobs are deduplicated and integrity checked. No network or credentials
    are involved.
    """

    def __init__(
        self,
        root: str | Path = ".omega-engine/registry",
        *,
        image_store: OciImageStore | None = None,
    ) -> None:
        self.root = Path(root).resolve()
        self.blob_root = self.root / "blobs" / "sha256"
        self.manifest_root = self.root / "repositories"
        self.blob_root.mkdir(parents=True, exist_ok=True)
        self.manifest_root.mkdir(parents=True, exist_ok=True)
        self.image_store = image_store

    def push(self, image: str, *, repository: str, tag: str = "latest") -> str:
        if not repository or "/" in repository and any(part in {"", ".", ".."} for part in repository.split("/")):
            raise RegistryError("invalid repository")
        if not tag or "/" in tag:
            raise RegistryError("invalid tag")
        source = self._source_image(image)
        manifest_data = json.dumps(
            source.manifest,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        for descriptor in [source.manifest["config"], *source.manifest.get("layers", [])]:
            data = self._source_blob(descriptor["digest"])
            self._write_blob(descriptor["digest"], data)
        digest = hashlib.sha256(manifest_data).hexdigest()
        self._write_blob(f"sha256:{digest}", manifest_data)
        target = self.manifest_root / repository / f"{tag}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(manifest_data)
        return f"sha256:{digest}"

    def pull(self, *, repository: str, tag: str = "latest", name: str | None = None) -> ImageReference:
        manifest_path = self.manifest_root / repository / f"{tag}.json"
        if not manifest_path.exists():
            raise RegistryError(f"image not found: {repository}:{tag}")
        manifest_data = manifest_path.read_bytes()
        manifest = json.loads(manifest_data)
        for descriptor in [manifest["config"], *manifest.get("layers", [])]:
            digest = descriptor["digest"]
            data = self._read_blob(digest)
            if len(data) != int(descriptor["size"]) or self._digest(data) != digest:
                raise RegistryError(f"registry blob integrity failure: {digest}")
            if self.image_store is not None:
                self.image_store.put_blob(data)
        image_name = name or f"{repository}:{tag}".replace(":", "-")
        if self.image_store is not None:
            self.image_store.manifest_root.joinpath(f"{image_name}.json").write_bytes(manifest_data)
        return ImageReference(
            name=image_name,
            digest=f"sha256:{hashlib.sha256(manifest_data).hexdigest()}",
            manifest=manifest,
        )

    def list_tags(self, repository: str) -> list[str]:
        path = self.manifest_root / repository
        if not path.exists():
            return []
        return sorted(item.stem for item in path.glob("*.json"))

    def _source_image(self, image: str) -> ImageReference:
        if self.image_store is None:
            raise RegistryError("push requires an image store")
        return self.image_store.get(image)

    def _source_blob(self, digest: str) -> bytes:
        if self.image_store is None:
            raise RegistryError("push requires an image store")
        return self.image_store.blob(digest)

    def _write_blob(self, digest: str, data: bytes) -> None:
        if self._digest(data) != digest:
            raise RegistryError(f"blob digest mismatch: {digest}")
        path = self.blob_root / digest.removeprefix("sha256:")
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != data:
            raise RegistryError(f"immutable blob conflict: {digest}")
        path.write_bytes(data)

    def _read_blob(self, digest: str) -> bytes:
        path = self.blob_root / digest.removeprefix("sha256:")
        if not path.exists():
            raise RegistryError(f"blob missing: {digest}")
        data = path.read_bytes()
        if self._digest(data) != digest:
            raise RegistryError(f"blob digest mismatch: {digest}")
        return data

    @staticmethod
    def _digest(data: bytes) -> str:
        return f"sha256:{hashlib.sha256(data).hexdigest()}"
