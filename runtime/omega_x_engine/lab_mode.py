"""Controlled PURPLE_TEAM_LAB mode for the OMEGA-X digital twin.

All inputs and effects here are synthetic.  The module deliberately has no
keyboard hook, packet socket, RF device handle, shell execution or credential
store.  It is suitable for exercising the defensive pipeline with canary
fixtures and simulated injection only.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class LabModeError(ValueError):
    pass


class LabScenario(StrEnum):
    SYNTHETIC_INPUT_CANARY = "synthetic_input_canary"
    CANARY_EXFILTRATION = "canary_exfiltration"
    USB_RECLASSIFICATION = "usb_reclassification"
    RF_REPLAY = "rf_replay"
    XDP_RULE_EVALUATION = "xdp_rule_evaluation"


@dataclass(frozen=True)
class LabModeConfig:
    enabled: bool = False
    owner_asset_ids: tuple[str, ...] = ()
    digital_twin_id: str = "omega-x-twin"
    max_scenarios: int = 20


class PurpleTeamLab:
    """In-memory digital-twin lab with an explicit owner allowlist."""

    def __init__(self, config: LabModeConfig) -> None:
        if not config.enabled:
            raise LabModeError("PURPLE_TEAM_LAB must be explicitly enabled")
        if not config.digital_twin_id or "/" in config.digital_twin_id:
            raise LabModeError("invalid digital twin id")
        if not 1 <= config.max_scenarios <= 100:
            raise LabModeError("max_scenarios out of range")
        if len(set(config.owner_asset_ids)) != len(config.owner_asset_ids):
            raise LabModeError("owner asset ids must be unique")
        self.config = config
        self._fixtures: dict[str, dict[str, Any]] = {}
        self._runs = 0

    def _require_asset(self, asset_id: str) -> None:
        if asset_id not in self.config.owner_asset_ids:
            raise LabModeError("target is not in the owner asset allowlist")

    def issue_canary(self, *, asset_id: str, label: str = "synthetic-canary") -> dict[str, Any]:
        self._require_asset(asset_id)
        if not 1 <= len(label) <= 64 or not label.replace("-", "").replace("_", "").isalnum():
            raise LabModeError("invalid canary label")
        fixture_id = secrets.token_hex(12)
        canary = f"OMEGA-CANARY-{secrets.token_urlsafe(18)}"
        self._fixtures[fixture_id] = {"asset_id": asset_id, "type": "canary", "canary": canary}
        return {
            "fixture_id": fixture_id,
            "asset_id": asset_id,
            "label": label,
            "token": canary,
            "synthetic": True,
            "real_credentials": False,
            "external_targeting": False,
        }

    def create_input_fixture(self, *, asset_id: str, sequence: str = "OMEGA_TEST_INPUT") -> dict[str, Any]:
        self._require_asset(asset_id)
        if not 1 <= len(sequence) <= 128 or any(ord(char) < 32 for char in sequence):
            raise LabModeError("input fixture must contain printable test data only")
        fixture_id = secrets.token_hex(12)
        self._fixtures[fixture_id] = {"asset_id": asset_id, "type": "input", "length": len(sequence), "sequence_digest": hashlib.sha256(sequence.encode()).hexdigest()}
        return {
            "fixture_id": fixture_id,
            "asset_id": asset_id,
            "event_type": "synthetic_input_canary",
            "sequence_digest": self._fixtures[fixture_id]["sequence_digest"],
            "sequence_length": len(sequence),
            "captured_from_real_keyboard": False,
            "synthetic": True,
        }

    def plan_injection(self, *, asset_id: str, scenario: LabScenario, fixture_id: str) -> dict[str, Any]:
        self._require_asset(asset_id)
        fixture = self._fixtures.get(fixture_id)
        if not fixture or fixture["asset_id"] != asset_id:
            raise LabModeError("fixture is not registered for this owner asset")
        if self._runs >= self.config.max_scenarios:
            raise LabModeError("lab scenario budget exhausted")
        return {
            "scenario": scenario.value,
            "asset_id": asset_id,
            "digital_twin_id": self.config.digital_twin_id,
            "fixture_id": fixture_id,
            "simulated_injection": True,
            "real_network_transmission": False,
            "real_radio_transmission": False,
            "operator_approval_required": True,
            "external_targeting": False,
        }

    def execute_simulated(self, plan: dict[str, Any]) -> dict[str, Any]:
        if not plan.get("simulated_injection") or plan.get("external_targeting") is not False:
            raise LabModeError("only an explicitly simulated owner-twin plan can execute")
        self._require_asset(str(plan.get("asset_id", "")))
        if str(plan.get("digital_twin_id")) != self.config.digital_twin_id:
            raise LabModeError("digital twin mismatch")
        if plan.get("fixture_id") not in self._fixtures:
            raise LabModeError("unknown lab fixture")
        self._runs += 1
        return {
            "executed": True,
            "simulated": True,
            "scenario": plan["scenario"],
            "asset_id": plan["asset_id"],
            "digital_twin_id": self.config.digital_twin_id,
            "defensive_result": "fixture delivered to in-memory twin only",
            "real_keyboard_access": False,
            "real_credentials_used": False,
            "real_network_transmission": False,
            "real_radio_transmission": False,
        }

    def describe(self) -> dict[str, Any]:
        return {
            "mode": "PURPLE_TEAM_LAB",
            "enabled": True,
            "digital_twin_id": self.config.digital_twin_id,
            "owner_assets": list(self.config.owner_asset_ids),
            "scenarios_run": self._runs,
            "external_targeting": False,
            "synthetic_only": True,
        }
