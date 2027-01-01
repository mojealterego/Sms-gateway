"""Safe OMEGA-X contract for the communication gateway.

The supplied OMEGA-X PDF describes physical-signal acquisition, navigation
fusion and cyber-defence.  This module integrates the *contract* into the SMS
Gateway without pretending that an SDR, kernel driver or privileged host is
present.  Inputs are metadata-only and the correlator is alert-only: it never
captures keystrokes, credentials or raw I/Q data and never injects traffic.
"""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any, Mapping


class OmegaXMode(StrEnum):
    ACTIVE = "active"
    SIMULATOR = "simulator"
    CATALOG_ONLY = "catalog-only"
    DRIVER_REQUIRED = "driver-required"
    PRIVILEGED_HOST_REQUIRED = "privileged-host-required"


class OmegaXInputError(ValueError):
    """Raised when an observation violates the metadata-only contract."""


_FORBIDDEN_TERMS = (
    "credential", "password", "passwd", "secret", "token_value", "keylog",
    "keystroke", "raw_iq", "iq_samples", "raw_capture", "honeypot",
    "inject", "exploit", "shell", "command", "payload_raw",
)
_ALLOWED_FIELDS = {
    "event_id", "timestamp", "device_id", "source", "transport", "event_type",
    "signal", "signal_count", "frequency_hz", "band", "protocol", "class_before",
    "class_after", "correlation_tag", "confidence", "xdp_available", "net_admin",
    "driver_present", "metadata", "attributes",
}
_MAX_TEXT = 256
_MAX_EVENTS = 1024
_MAX_PAYLOAD_BYTES = 64 * 1024


def _contains_forbidden(value: Any, path: str = "") -> str | None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key).lower()
            if any(term in key_text for term in _FORBIDDEN_TERMS):
                return f"forbidden field: {path + str(key)}"
            found = _contains_forbidden(child, f"{path}{key}.")
            if found:
                return found
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found = _contains_forbidden(child, f"{path}{index}.")
            if found:
                return found
    elif isinstance(value, str) and len(value) > _MAX_TEXT:
        return f"text value exceeds {_MAX_TEXT} characters: {path.rstrip('.') or 'value'}"
    return None


def sanitize_observation(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize one passive, metadata-only observation."""
    if not isinstance(payload, Mapping):
        raise OmegaXInputError("observation must be an object")
    encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    if len(encoded) > _MAX_PAYLOAD_BYTES:
        raise OmegaXInputError("observation exceeds 64 KiB")
    forbidden = _contains_forbidden(payload)
    if forbidden:
        raise OmegaXInputError(forbidden)
    unknown = sorted(set(map(str, payload)) - _ALLOWED_FIELDS)
    if unknown:
        raise OmegaXInputError(f"unsupported observation fields: {', '.join(unknown)}")
    result: dict[str, Any] = {}
    for key, value in payload.items():
        if key in {"metadata", "attributes"}:
            if not isinstance(value, Mapping):
                raise OmegaXInputError(f"{key} must be an object")
            result[key] = {str(k): str(v)[:_MAX_TEXT] for k, v in value.items()}
        elif isinstance(value, (str, int, float, bool)) or value is None:
            result[str(key)] = value
        else:
            raise OmegaXInputError(f"field {key!r} must be scalar metadata")
    return result


def evidence_id(observation: Mapping[str, Any]) -> str:
    canonical = json.dumps(dict(observation), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


CAPABILITIES: tuple[dict[str, Any], ...] = (
    {"key": "waveform-acquisition", "layer": "L0", "mode": OmegaXMode.DRIVER_REQUIRED.value, "requires": ["approved SDR/optical driver", "receive-only policy"]},
    {"key": "dsp-and-zero-copy", "layer": "L0", "mode": OmegaXMode.CATALOG_ONLY.value, "requires": ["GNU Radio/SoapySDR or approved local adapter", "DMA-capable device"]},
    {"key": "physical-signal-classification", "layer": "L1", "mode": OmegaXMode.SIMULATOR.value, "requires": ["sanitized signal metadata", "trained model provisioned by operator"]},
    {"key": "navigation-fusion", "layer": "L2", "mode": OmegaXMode.SIMULATOR.value, "requires": ["authorized GNSS/IMU/provider metadata"]},
    {"key": "network-graph-defence", "layer": "L3", "mode": OmegaXMode.ACTIVE.value, "requires": ["authenticated metadata events"]},
    {"key": "ebpf-xdp-af-xdp", "layer": "L0/L3", "mode": OmegaXMode.PRIVILEGED_HOST_REQUIRED.value, "requires": ["Linux kernel", "CAP_NET_ADMIN", "compatible NIC/driver"]},
    {"key": "sms-smpp-rabbit-postgres", "layer": "L3", "mode": OmegaXMode.ACTIVE.value, "requires": ["existing Sms Gateway transports"]},
    {"key": "active-radio-or-packet-injection", "layer": "safety", "mode": OmegaXMode.CATALOG_ONLY.value, "requires": ["not implemented", "licensed operator approval"]},
)


def list_capabilities() -> list[dict[str, Any]]:
    return [dict(row, defensive_only=True) for row in CAPABILITIES]


def correlate_observations(observations: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Correlate safe metadata and return alert-only defensive findings."""
    if not isinstance(observations, list) or len(observations) > _MAX_EVENTS:
        raise OmegaXInputError(f"observations must be a list with at most {_MAX_EVENTS} entries")
    clean = [sanitize_observation(item) for item in observations]
    findings: list[dict[str, Any]] = []
    for item in clean:
        event_type = str(item.get("event_type", "")).lower()
        if (str(item.get("transport", "")).upper() == "USB" and
                str(item.get("class_before", "")).upper() == "HID" and
                str(item.get("class_after", "")).upper() in {"MASS_STORAGE", "NETWORK"}):
            findings.append({
                "key": "suspicious_usb_reclassification", "severity": "high",
                "evidence_id": evidence_id(item), "action": "ALERT_ONLY",
                "recommended_response": "quarantine requires an approved privileged host",
                "defensive_only": True,
            })
        if event_type == "rf_activity" and item.get("correlation_tag"):
            findings.append({
                "key": "rf_activity_requires_review", "severity": "medium",
                "evidence_id": evidence_id(item), "action": "ALERT_ONLY",
                "recommended_response": "review authorized spectrum inventory; remain receive-only",
                "defensive_only": True,
            })
        if item.get("xdp_available") is False or item.get("net_admin") is False:
            findings.append({
                "key": "kernel_fast_path_unavailable", "severity": "info",
                "evidence_id": evidence_id(item), "action": "OBSERVE_ONLY",
                "recommended_response": "run on a provisioned Linux host to enable XDP",
                "defensive_only": True,
            })
    return {"observations": len(clean), "findings": findings, "mode": "passive-alert-only", "defensive_only": True}
