"""Layer snapshotter with overlayfs detection and safe userspace fallback."""
from __future__ import annotations

import os
import shutil
import tarfile
from pathlib import Path
from typing import Iterable


class SnapshotError(RuntimeError):
    pass


class LayerSnapshotter:
    def __init__(self, root: str | Path = ".omega-engine/snapshots") -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def overlayfs_available() -> bool:
        mounts = Path("/proc/filesystems")
        if not mounts.exists():
            return False
        return any(line.strip().endswith(" overlay") for line in mounts.read_text().splitlines()) and os.geteuid() == 0

    @property
    def mode(self) -> str:
        return "overlayfs" if self.overlayfs_available() else "userspace-copy-on-write"

    def prepare(self, name: str, lower: str | Path | None = None) -> Path:
        if not name or "/" in name or name in {".", ".."}:
            raise SnapshotError("invalid snapshot name")
        destination = self.root / name
        if destination.exists():
            shutil.rmtree(destination)
        destination.mkdir(parents=True)
        if lower is not None:
            source = Path(lower).resolve()
            if not source.is_dir():
                raise SnapshotError("lower rootfs must be a directory")
            self._copy_tree(source, destination)
        return destination

    def apply_tar_layers(self, destination: str | Path, layers: Iterable[str | Path]) -> None:
        root = Path(destination).resolve()
        root.mkdir(parents=True, exist_ok=True)
        for layer in layers:
            with tarfile.open(layer, "r:*") as archive:
                for member in archive.getmembers():
                    target = (root / member.name).resolve()
                    if target != root and root not in target.parents:
                        raise SnapshotError("layer contains path traversal")
                    relative = Path(member.name)
                    if relative.name == ".wh..wh..opq":
                        parent = target.parent
                        for child in parent.iterdir():
                            if child != parent:
                                self._remove(child)
                        continue
                    if relative.name.startswith(".wh."):
                        self._remove(target.parent / relative.name[4:])
                        continue
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if target.exists() or target.is_symlink():
                            self._remove(target)
                        try:
                            archive.extract(member, root, filter="data")
                        except TypeError:  # Python < 3.12
                            archive.extract(member, root)

    def commit(self, source: str | Path, destination: str | Path) -> None:
        source_path = Path(source).resolve()
        destination_path = Path(destination).resolve()
        if not source_path.is_dir():
            raise SnapshotError("snapshot source must be a directory")
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        if destination_path.exists():
            destination_path.unlink()
        with tarfile.open(destination_path, "w") as archive:
            for path in sorted(source_path.rglob("*")):
                archive.add(path, arcname=str(path.relative_to(source_path)), recursive=False)

    @staticmethod
    def _remove(path: Path) -> None:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.exists() or path.is_symlink():
            path.unlink()

    @staticmethod
    def _copy_tree(source: Path, destination: Path) -> None:
        for path in source.rglob("*"):
            relative = path.relative_to(source)
            target = destination / relative
            if path.is_dir() and not path.is_symlink():
                target.mkdir(parents=True, exist_ok=True)
            elif path.is_symlink():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.symlink_to(os.readlink(path))
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(path, target)
                except OSError:
                    shutil.copy2(path, target)
