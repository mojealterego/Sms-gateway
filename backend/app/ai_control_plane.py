"""Tenant-scoped provider registry, Hugging Face GGUF intake and model routing."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from .config import reveal_secret, settings


class AIControlPlaneError(ValueError):
    pass


HF_HOSTS = {"huggingface.co", "www.huggingface.co", "hf.co", "cdn-lfs.huggingface.co"}
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def validate_provider_url(value: str) -> str:
    parsed = urlsplit(value.strip().rstrip("/"))
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AIControlPlaneError("provider base URL must be an absolute URL without credentials or query")
    if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise AIControlPlaneError("non-local AI providers require HTTPS")
    return value.strip().rstrip("/")


def validate_hf_model(repo_id: str, filename: str, revision: str) -> tuple[str, str, str]:
    repo_id = repo_id.strip()
    revision = revision.strip()
    filename = filename.strip().replace("\\", "/")
    if not REPO_RE.fullmatch(repo_id):
        raise AIControlPlaneError("repo_id must have the owner/name Hugging Face form")
    if not revision or len(revision) > 128 or any(ch.isspace() for ch in revision):
        raise AIControlPlaneError("revision is invalid")
    path = PurePosixPath(filename)
    if path.is_absolute() or ".." in path.parts or path.name != filename.split("/")[-1] or not filename.lower().endswith(".gguf"):
        raise AIControlPlaneError("filename must be a relative .gguf path")
    return repo_id, filename, revision


def hf_resolve_url(repo_id: str, filename: str, revision: str) -> str:
    repo_id, filename, revision = validate_hf_model(repo_id, filename, revision)
    return f"https://huggingface.co/{quote(repo_id, safe='/')}/resolve/{quote(revision, safe='')}/{quote(filename, safe='/')}?download=true"


def safe_model_path(model_id: str, filename: str) -> Path:
    if not re.fullmatch(r"[0-9a-f-]{36}", model_id):
        raise AIControlPlaneError("invalid model id")
    clean = PurePosixPath(filename.replace("\\", "/"))
    if clean.is_absolute() or ".." in clean.parts or not clean.name.lower().endswith(".gguf"):
        raise AIControlPlaneError("unsafe model filename")
    root = Path(settings.ai_model_storage_root).resolve()
    target = (root / model_id / clean).resolve()
    if root not in target.parents:
        raise AIControlPlaneError("model path escapes storage root")
    return target


async def download_hf_gguf(*, model_id: str, repo_id: str, filename: str, revision: str, token: str | None = None, expected_sha256: str | None = None) -> dict[str, Any]:
    url = hf_resolve_url(repo_id, filename, revision)
    parsed = urlsplit(url)
    if parsed.hostname not in HF_HOSTS:
        raise AIControlPlaneError("download target is not an allowed Hugging Face host")
    if expected_sha256 is not None and not SHA256_RE.fullmatch(expected_sha256.lower()):
        raise AIControlPlaneError("expected_sha256 must be a lowercase SHA-256 digest")
    target = safe_model_path(model_id, filename)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".part")
    digest = hashlib.sha256()
    total = 0
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=httpx.Timeout(30.0, read=120.0), headers=headers) as client:
            async with client.stream("GET", url) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    raise AIControlPlaneError("Hugging Face redirects are disabled; use the canonical repository URL")
                if response.status_code != 200:
                    raise AIControlPlaneError(f"Hugging Face download failed with HTTP {response.status_code}")
                declared = response.headers.get("content-length")
                if declared and int(declared) > settings.ai_model_max_bytes:
                    raise AIControlPlaneError("model exceeds AI_MODEL_MAX_BYTES")
                with temporary.open("wb") as stream:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        total += len(chunk)
                        if total > settings.ai_model_max_bytes:
                            raise AIControlPlaneError("model exceeds AI_MODEL_MAX_BYTES")
                        digest.update(chunk)
                        stream.write(chunk)
        actual = digest.hexdigest()
        if expected_sha256 and actual != expected_sha256.lower():
            raise AIControlPlaneError("downloaded model SHA-256 does not match expected_sha256")
        temporary.replace(target)
        return {"path": str(target), "bytes": total, "sha256": actual, "verified": bool(expected_sha256)}
    finally:
        temporary.unlink(missing_ok=True)


def choose_model(models: list[dict[str, Any]], *, task: str, required_format: str = "GGUF") -> dict[str, Any]:
    candidates = [item for item in models if item.get("status") == "READY" and item.get("format") == required_format and item.get("enabled", True)]
    if not candidates:
        raise AIControlPlaneError("no ready model satisfies the routing policy")
    task = task.strip().lower()
    ranked = sorted(candidates, key=lambda item: (-int(item.get("priority", 100)), 0 if task in {str(x).lower() for x in item.get("tasks", [])} else 1, str(item.get("model_id", ""))))
    selected = dict(ranked[0])
    selected["routing_reason"] = "task-match" if task in {str(x).lower() for x in selected.get("tasks", [])} else "priority-fallback"
    return selected
