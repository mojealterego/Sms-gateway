"""PQC capability policy; no cryptographic algorithm is faked here."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CryptoCapability:
    name: str
    standard: str
    available: bool
    mode: str
    reason: str


def list_crypto_capabilities() -> list[CryptoCapability]:
    return [
        CryptoCapability("X25519", "RFC 7748", True, "classical", "available through the configured TLS/WebRTC provider"),
        CryptoCapability("ML-KEM-1024", "NIST FIPS 203", False, "catalog-only", "requires a native PQC provider; no home-grown cryptography is substituted"),
        CryptoCapability("ML-DSA-87", "NIST FIPS 204", False, "catalog-only", "requires a native PQC provider; no home-grown cryptography is substituted"),
    ]


def require_hybrid_pqc(*, allow_classical_fallback: bool = False) -> dict[str, object]:
    capabilities = list_crypto_capabilities()
    missing = [item.name for item in capabilities if item.name.startswith("ML-") and not item.available]
    if missing and not allow_classical_fallback:
        raise RuntimeError(f"PQC provider unavailable: {', '.join(missing)}")
    return {"mode": "hybrid-pqc" if not missing else "classical-fallback", "missing": missing}
