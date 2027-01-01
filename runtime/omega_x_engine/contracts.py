"""Canonical metadata contracts for the five OMEGA-X layers."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping


class EngineInputError(ValueError):
    pass


class Layer(StrEnum):
    L0 = "L0_HAL_INGEST"
    L1 = "L1_PHY_CORE"
    L2 = "L2_GEO_CORE"
    L3 = "L3_GRAPH_SEC"
    L4 = "L4_APEX_SELF_AUDIT"


_FORBIDDEN = ("password", "credential", "secret", "keylog", "keystroke", "raw_iq", "raw_capture", "honeypot", "inject", "exploit", "shell", "command")
_ALLOWED = {
    "event_id", "timestamp", "source", "device_id", "event_type", "transport", "band", "frequency_hz",
    "sample_rate_hz", "sample_count", "signal_count", "confidence", "correlation_tag", "xdp_available",
    "net_admin", "driver_present", "latitude", "longitude", "accuracy_m", "speed_mps", "protocol",
    "class_before", "class_after", "asset_id", "metadata", "attributes",
}


def _reject_forbidden(value: Any) -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key).lower()
            if any(term in key_text for term in _FORBIDDEN):
                raise EngineInputError(f"forbidden field: {key}")
            _reject_forbidden(child)
    elif isinstance(value, list):
        for child in value:
            _reject_forbidden(child)
    elif isinstance(value, str) and len(value) > 256:
        raise EngineInputError("metadata text exceeds 256 characters")


def normalize_event(value: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise EngineInputError("event must be an object")
    encoded = json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
    if len(encoded) > 64 * 1024:
        raise EngineInputError("event exceeds 64 KiB")
    _reject_forbidden(value)
    unknown = sorted(set(map(str, value)) - _ALLOWED)
    if unknown:
        raise EngineInputError(f"unsupported event fields: {', '.join(unknown)}")
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key in {"metadata", "attributes"}:
            if not isinstance(item, Mapping):
                raise EngineInputError(f"{key} must be an object")
            result[key] = {str(k): str(v)[:256] for k, v in item.items()}
        elif isinstance(item, (str, int, float, bool)) or item is None:
            result[str(key)] = item
        else:
            raise EngineInputError(f"field {key!r} must be scalar metadata")
    result.setdefault("event_id", hashlib.sha256(json.dumps(result, sort_keys=True, default=str).encode()).hexdigest()[:24])
    return result


def digest(value: Mapping[str, Any]) -> str:
    canonical = json.dumps(dict(value), sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class LayerResult:
    layer: Layer
    status: str
    evidence: tuple[dict[str, Any], ...]
    digest: str


@dataclass(frozen=True)
class EngineCycle:
    cycle_id: str
    accepted_events: int
    rejected_events: int
    layers: tuple[LayerResult, ...]
    defensive_only: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "cycle_id": self.cycle_id,
            "accepted_events": self.accepted_events,
            "rejected_events": self.rejected_events,
            "defensive_only": self.defensive_only,
            "layers": [
                {"layer": item.layer.value, "status": item.status, "evidence": list(item.evidence), "digest": item.digest}
                for item in self.layers
            ],
        }
