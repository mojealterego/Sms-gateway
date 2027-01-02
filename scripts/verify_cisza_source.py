#!/usr/bin/env python3
"""Verify the supplied SimpleX source tree before enabling a runtime build."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


EXPECTED_FILES = 6268
EXPECTED_TREE_BYTES = 299021014
EXPECTED_ARCHIVE_SHA256 = "f63cd53eac3ec36b8c69ba21a77e4ed37f1b17dface707839e546ad6a6e79044"
REQUIRED_FILES = (
    ".gitmodules",
    "apps/multiplatform/gradlew",
    "apps/multiplatform/gradle/wrapper/gradle-wrapper.jar",
    "apps/multiplatform/settings.gradle.kts",
    "apps/multiplatform/android/build.gradle.kts",
    "simplex-chat.cabal",
)


def sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(source: Path, archive: Path | None = None) -> dict[str, Any]:
    if not source.is_dir():
        raise ValueError(f"source directory does not exist: {source}")
    files = [path for path in source.rglob("*") if path.is_file()]
    missing = [relative for relative in REQUIRED_FILES if not (source / relative).is_file()]
    native_artifacts = [
        path.relative_to(source).as_posix()
        for path in files
        if path.suffix.lower() in {".apk", ".aab", ".so", ".aar"}
    ]
    result: dict[str, Any] = {
        "source": str(source),
        "file_count": len(files),
        "tree_bytes": sum(path.stat().st_size for path in files),
        "required_files_missing": missing,
        "native_artifacts": native_artifacts,
        "submodules_declared": (source / ".gitmodules").is_file(),
        "archive_sha256": sha256(archive) if archive else None,
    }
    result["source_complete"] = (
        not missing
        and result["file_count"] == EXPECTED_FILES
        and result["tree_bytes"] == EXPECTED_TREE_BYTES
    )
    result["archive_verified"] = archive is None or result["archive_sha256"] == EXPECTED_ARCHIVE_SHA256
    result["native_artifacts_present"] = bool(native_artifacts)
    result["pass"] = bool(result["source_complete"] and result["archive_verified"])
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    try:
        result = verify(args.source, args.archive)
    except (OSError, ValueError) as exc:
        print(json.dumps({"pass": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=None if args.as_json else 2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
