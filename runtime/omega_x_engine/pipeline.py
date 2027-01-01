"""Deterministic OMEGA-X L0-L4 engine assembled from safe local contracts."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from .contracts import EngineCycle, EngineInputError, Layer, LayerResult, digest, normalize_event
from .addons import OmegaXAddonSuite
from .lab_mode import LabModeConfig, PurpleTeamLab
from .self_audit import OwnedAsset, SelfAuditPlanner


@dataclass(frozen=True)
class EngineConfig:
    max_events_per_cycle: int = 1024
    owner_assets: tuple[OwnedAsset, ...] = ()
    allow_active_network_mutation: bool = False
    lab_mode: LabModeConfig | None = None
    addon_ring_capacity: int = 1024


class OmegaXEngine:
    def __init__(self, config: EngineConfig | None = None) -> None:
        self.config = config or EngineConfig()
        if not 1 <= self.config.max_events_per_cycle <= 10_000:
            raise ValueError("max_events_per_cycle out of range")
        if self.config.allow_active_network_mutation:
            raise ValueError("active network mutation is not available in the safe engine")
        self.audit = SelfAuditPlanner()
        for asset in self.config.owner_assets:
            self.audit.register_asset(asset)
        self.lab = PurpleTeamLab(self.config.lab_mode) if self.config.lab_mode is not None else None
        self.addons = OmegaXAddonSuite.create(ring_capacity=self.config.addon_ring_capacity)

    def process(self, events: Iterable[Mapping[str, Any]]) -> EngineCycle:
        raw = list(events)
        if len(raw) > self.config.max_events_per_cycle:
            raise EngineInputError("event batch exceeds configured limit")
        clean: list[dict[str, Any]] = []
        rejected = 0
        for item in raw:
            try:
                clean.append(normalize_event(item))
            except EngineInputError:
                rejected += 1
        cycle_id = uuid.uuid4().hex
        layers = (
            self._l0_ingest(clean),
            self._l1_phy(clean),
            self._l2_geo(clean),
            self._l3_graph(clean),
            self._l4_self_audit(),
        )
        return EngineCycle(cycle_id, len(clean), rejected, layers)

    @staticmethod
    def _result(layer: Layer, status: str, evidence: list[dict[str, Any]]) -> LayerResult:
        return LayerResult(layer, status, tuple(evidence), digest({"layer": layer.value, "status": status, "evidence": evidence}))

    def _l0_ingest(self, events: list[dict[str, Any]]) -> LayerResult:
        for item in events:
            self.addons.ring.publish(item)
        evidence = [{"event_id": item["event_id"], "source": item.get("source", "unknown"), "metadata_only": True} for item in events]
        evidence.append({"ring_depth": len(self.addons.ring.snapshot()), "ring_dropped": self.addons.ring.dropped, "raw_payloads": False})
        return self._result(Layer.L0, "accepted" if events else "empty", evidence)

    def _l1_phy(self, events: list[dict[str, Any]]) -> LayerResult:
        evidence = []
        for item in events:
            if item.get("event_type") == "rf_activity" or item.get("source") == "sdr":
                band = str(item.get("band", "unknown"))
                evidence.append({"event_id": item["event_id"], "band": band, "confidence": float(item.get("confidence", 0.0) or 0.0), **self.addons.phy.extract(item)})
        return self._result(Layer.L1, "classified" if evidence else "no-rf-events", evidence)

    def _l2_geo(self, events: list[dict[str, Any]]) -> LayerResult:
        points = [item for item in events if "latitude" in item and "longitude" in item]
        if not points:
            return self._result(Layer.L2, "no-navigation-events", [])
        fused = self.addons.navigation.fuse(points)
        evidence = [fused] if fused else []
        return self._result(Layer.L2, "fused", evidence)

    def _l3_graph(self, events: list[dict[str, Any]]) -> LayerResult:
        graph = self.addons.graph.update(events)
        nodes = graph["nodes"]
        edges = sum(1 for item in events if item.get("correlation_tag"))
        findings = []
        for item in events:
            if str(item.get("transport", "")).upper() == "USB" and str(item.get("class_before", "")).upper() == "HID" and str(item.get("class_after", "")).upper() in {"MASS_STORAGE", "NETWORK"}:
                findings.append({"key": "suspicious_usb_reclassification", "event_id": item["event_id"], "action": "alert-only"})
            if item.get("xdp_available") is False or item.get("net_admin") is False:
                findings.append({"key": "kernel_fast_path_unavailable", "event_id": item["event_id"], "action": "observe-only"})
        overlays = [self.addons.hidden_traffic.classify(item) for item in events if item.get("protocol")]
        return self._result(Layer.L3, "correlated", [{"nodes": nodes, "edges": edges, "graph_edges": graph["edges"], "findings": findings, "overlay_metadata": overlays}])

    def _l4_self_audit(self) -> LayerResult:
        plans = self.audit.plan_all()
        evidence: dict[str, Any] = {"plans": plans, "external_targeting": False, "auto_exploitation": False, "auto_remediation": False}
        if self.lab is not None:
            evidence["lab_mode"] = self.lab.describe()
        evidence["addons"] = self.addons.describe()
        return self._result(Layer.L4, "self-audit-ready", [evidence])

    def capabilities(self) -> dict[str, Any]:
        return {
            "engine": "OMEGA-X",
            "layers": [layer.value for layer in Layer],
            "fast_path": "metadata-first",
            "self_audit_scope": "owner-registered-digital-twin-only",
            "external_targeting": False,
            "active_network_mutation": False,
            "purple_team_lab": self.lab.describe() if self.lab is not None else {"enabled": False},
            "addons": self.addons.describe(),
            "generated_at": int(time.time()),
        }
