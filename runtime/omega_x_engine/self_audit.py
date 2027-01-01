"""Zero-external-targeting self-audit planner for OMEGA-X Layer 4."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class AuditAction(StrEnum):
    OBSERVE = "observe"
    VALIDATE_CONFIGURATION = "validate_configuration"
    REPLAY_SYNTHETIC_FIXTURE = "replay_synthetic_fixture"
    PROPOSE_REMEDIATION = "propose_remediation"


@dataclass(frozen=True)
class OwnedAsset:
    asset_id: str
    asset_type: str
    enabled: bool = True


class SelfAuditBoundaryError(ValueError):
    pass


class SelfAuditPlanner:
    """Plans safe checks; it does not scan, exploit or mutate a target."""

    def __init__(self) -> None:
        self._assets: dict[str, OwnedAsset] = {}

    def register_asset(self, asset: OwnedAsset) -> None:
        if not asset.asset_id or len(asset.asset_id) > 128 or "/" in asset.asset_id:
            raise SelfAuditBoundaryError("invalid owned asset id")
        if not asset.asset_type or len(asset.asset_type) > 64:
            raise SelfAuditBoundaryError("invalid asset type")
        self._assets[asset.asset_id] = asset

    def plan(self, asset_id: str, *, action: AuditAction = AuditAction.OBSERVE) -> dict[str, Any]:
        asset = self._assets.get(asset_id)
        if asset is None or not asset.enabled:
            raise SelfAuditBoundaryError("asset is not registered as enabled owner resource")
        return {
            "asset_id": asset.asset_id,
            "asset_type": asset.asset_type,
            "action": action.value,
            "target_scope": "owner-registered-digital-twin-only",
            "external_targeting": False,
            "network_mutation": False,
            "requires_operator_approval": action is not AuditAction.OBSERVE,
        }

    def plan_all(self) -> list[dict[str, Any]]:
        return [self.plan(asset_id) for asset_id in sorted(self._assets)]
