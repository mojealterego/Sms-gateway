"""Safe OMEGA-X add-on pack mapped from the communication-engine PDF.

Every add-on consumes bounded metadata.  Device drivers, packet contents,
radio transmission and external scanning are deliberately outside this API.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from statistics import median
from typing import Any, Iterable, Mapping


class AddonError(ValueError):
    pass


class ZeroCopyMetadataRing:
    """Bounded ownership ring for metadata descriptors used by the SIL path."""

    def __init__(self, capacity: int = 1024) -> None:
        if not 1 <= capacity <= 65_536:
            raise AddonError("ring capacity out of range")
        self.capacity = capacity
        self._items: deque[dict[str, Any]] = deque(maxlen=capacity)
        self.dropped = 0

    def publish(self, event: Mapping[str, Any]) -> None:
        if len(self._items) == self.capacity:
            self.dropped += 1
        self._items.append(dict(event))

    def snapshot(self) -> list[dict[str, Any]]:
        return [dict(item) for item in self._items]


class PhyFeatureAddon:
    def extract(self, event: Mapping[str, Any]) -> dict[str, Any]:
        if event.get("event_type") != "rf_activity" and event.get("source") != "sdr":
            return {"classification": "not-phy"}
        metadata = event.get("metadata", {})
        modulation = metadata.get("modulation", "unknown") if isinstance(metadata, Mapping) else "unknown"
        return {
            "classification": "passive-rf-observation",
            "modulation": str(modulation)[:32],
            "snr_db": float(metadata.get("snr_db", 0.0)) if isinstance(metadata, Mapping) else 0.0,
            "driver_required_for_raw_samples": True,
        }


class NavigationFusionAddon:
    def fuse(self, events: Iterable[Mapping[str, Any]]) -> dict[str, Any] | None:
        points = [item for item in events if "latitude" in item and "longitude" in item]
        if not points:
            return None
        latitudes = [float(item["latitude"]) for item in points]
        longitudes = [float(item["longitude"]) for item in points]
        return {
            "latitude": round(float(median(latitudes)), 7),
            "longitude": round(float(median(longitudes)), 7),
            "points": len(points),
            "fusion": "robust-median",
            "spoofing_resistance": "outlier-resistant-metadata-only",
        }


class TemporalGraphAddon:
    def __init__(self) -> None:
        self.nodes: set[str] = set()
        self.edges: set[tuple[str, str]] = set()

    def update(self, events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        for event in events:
            device = str(event.get("device_id", ""))
            source = str(event.get("source", ""))
            if device:
                self.nodes.add(device)
            if device and source:
                self.edges.add((device, source))
        return {"nodes": sorted(self.nodes), "edges": len(self.edges), "temporal": True}


class HiddenTrafficMetadataAddon:
    """Low-confidence metadata triage; it does not identify users or decrypt traffic."""

    _OVERLAY = {"tor", "i2p", "zeronet", "freenet", "lokinet", "onion"}

    def classify(self, event: Mapping[str, Any]) -> dict[str, Any]:
        protocol = str(event.get("protocol", "")).lower()
        if protocol in self._OVERLAY:
            return {"class": "overlay-like-metadata", "confidence": 0.25, "action": "review-only", "content_inspection": False}
        return {"class": "ordinary-or-unknown-metadata", "confidence": 0.0, "action": "observe-only", "content_inspection": False}


class PqcReadinessAddon:
    def describe(self) -> dict[str, Any]:
        return {
            "mode": "catalog-only",
            "standards": ["NIST FIPS 203 ML-KEM", "NIST FIPS 204 ML-DSA", "NIST FIPS 205 SLH-DSA"],
            "native_provider_loaded": False,
            "fallback": "configured TLS provider only",
        }


class BtsCyberRangeAddon:
    def plan(self, *, owner_asset_id: str, scenario: str) -> dict[str, Any]:
        if not owner_asset_id or "/" in owner_asset_id or not scenario:
            raise AddonError("BTS range requires an owner asset and scenario")
        return {
            "owner_asset_id": owner_asset_id,
            "scenario": scenario[:64],
            "mode": "digital-twin-only",
            "radio_transmission": False,
            "real_subscriber_identifiers": False,
            "operator_approval_required": True,
        }


@dataclass
class OmegaXAddonSuite:
    ring: ZeroCopyMetadataRing
    phy: PhyFeatureAddon
    navigation: NavigationFusionAddon
    graph: TemporalGraphAddon
    hidden_traffic: HiddenTrafficMetadataAddon
    pqc: PqcReadinessAddon
    bts: BtsCyberRangeAddon

    @classmethod
    def create(cls, *, ring_capacity: int = 1024) -> "OmegaXAddonSuite":
        return cls(ZeroCopyMetadataRing(ring_capacity), PhyFeatureAddon(), NavigationFusionAddon(), TemporalGraphAddon(), HiddenTrafficMetadataAddon(), PqcReadinessAddon(), BtsCyberRangeAddon())

    def describe(self) -> dict[str, Any]:
        return {
            "zero_copy_contract": {"metadata_ring_capacity": self.ring.capacity, "raw_payloads": False},
            "pqc": self.pqc.describe(),
            "bts": {"mode": "digital-twin-only", "radio_transmission": False},
            "hidden_traffic": {"mode": "metadata-triage", "decryption": False},
        }
