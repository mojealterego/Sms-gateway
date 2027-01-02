"""CISZA Ω integration boundary for Sms-gateway.

The supplied archive contains the complete SimpleX source tree used for the
integration audit. This bridge deliberately keeps the SMS service independent
from the Android/native build and transports only opaque, already-encrypted
envelopes until an authenticated SimpleX runtime adapter is configured.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class CiszaBridgeError(ValueError):
    pass


class CiszaDeliveryMode(StrEnum):
    OPAQUE_HANDOFF = "opaque-handoff"
    SIMPLEX_ADAPTER_REQUIRED = "simplex-adapter-required"


@dataclass(frozen=True)
class CiszaSourceManifest:
    product: str = "CISZA Ω Secure Messenger"
    version: str = "0.2.0-source-integrated"
    base_product: str = "SimpleX Chat"
    base_version: str = "7.2-beta.0"
    source_archive_sha256: str = "f63cd53eac3ec36b8c69ba21a77e4ed37f1b17dface707839e546ad6a6e79044"
    license: str = "AGPL-3.0"
    source_complete: bool = True
    source_file_count: int = 6268
    source_tree_bytes: int = 299021014
    submodules_materialized: bool = False
    native_artifacts_present: bool = False
    apk_built: bool = False


@dataclass(frozen=True)
class CiszaEnvelope:
    conversation_id: str
    recipient_key_id: str
    ciphertext_b64: str
    algorithm: str
    created_at: int
    expires_at: int
    digest: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "recipient_key_id": self.recipient_key_id,
            "ciphertext_b64": self.ciphertext_b64,
            "algorithm": self.algorithm,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "digest": self.digest,
            "plaintext_retained": False,
        }


def _safe_id(value: str, name: str, maximum: int = 128) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum or not re.fullmatch(r"[A-Za-z0-9._:@+-]+", value):
        raise CiszaBridgeError(f"invalid {name}")
    return value


def create_envelope(*, conversation_id: str, recipient_key_id: str, ciphertext_b64: str, algorithm: str = "simplex-opaque") -> CiszaEnvelope:
    _safe_id(conversation_id, "conversation_id")
    _safe_id(recipient_key_id, "recipient_key_id")
    _safe_id(algorithm, "algorithm", 64)
    if not isinstance(ciphertext_b64, str) or not 16 <= len(ciphertext_b64) <= 1_000_000:
        raise CiszaBridgeError("ciphertext_b64 must be bounded base64")
    try:
        raw = base64.b64decode(ciphertext_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise CiszaBridgeError("ciphertext_b64 is not valid base64") from exc
    if len(raw) < 12:
        raise CiszaBridgeError("ciphertext must include an authenticated-encryption payload")
    now = int(time.time())
    canonical = f"{conversation_id}:{recipient_key_id}:{algorithm}:{ciphertext_b64}".encode()
    return CiszaEnvelope(conversation_id, recipient_key_id, ciphertext_b64, algorithm, now, now + 86_400, hashlib.sha256(canonical).hexdigest())


class CiszaBridge:
    def __init__(self, *, adapter_available: bool = False) -> None:
        self.manifest = CiszaSourceManifest()
        self.adapter_available = adapter_available

    def capabilities(self) -> dict[str, Any]:
        return {
            "product": self.manifest.product,
            "base_product": self.manifest.base_product,
            "base_version": self.manifest.base_version,
            "source_archive_sha256": self.manifest.source_archive_sha256,
            "license": self.manifest.license,
            "mode": CiszaDeliveryMode.OPAQUE_HANDOFF.value if not self.adapter_available else "simplex-adapter",
            "source_complete": self.manifest.source_complete,
            "source_file_count": self.manifest.source_file_count,
            "source_tree_bytes": self.manifest.source_tree_bytes,
            "submodules_materialized": self.manifest.submodules_materialized,
            "native_artifacts_present": self.manifest.native_artifacts_present,
            "apk_built": self.manifest.apk_built,
            "plaintext_storage": False,
            "requires_real_simplex_adapter": not self.adapter_available,
            "remote_deletion_guarantee": False,
        }

    def handoff(self, envelope: CiszaEnvelope) -> dict[str, Any]:
        if envelope.expires_at < int(time.time()):
            raise CiszaBridgeError("CISZA envelope expired")
        return {
            "accepted": True,
            "mode": CiszaDeliveryMode.OPAQUE_HANDOFF.value if not self.adapter_available else "simplex-adapter",
            "envelope_digest": envelope.digest,
            "delivered": False,
            "plaintext_retained": False,
            "adapter_required": not self.adapter_available,
        }
