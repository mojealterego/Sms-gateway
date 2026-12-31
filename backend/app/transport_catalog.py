"""Unified transport catalog and safety policy for the SMS gateway.

The catalog is deliberately independent from SQLAlchemy and network clients. It is
used by API/worker wiring to make transport selection explicit and to prevent
reference-only sources from being used as production SMS providers.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Iterable


class TransportKey(StrEnum):
    ANDROID = "ANDROID"
    JASMIN = "JASMIN"
    LTE_5G_LAB = "LTE_5G_LAB"
    SKYPE_COMPATIBILITY = "SKYPE_COMPATIBILITY"


class TransportPolicy(StrEnum):
    PRODUCTION = "PRODUCTION"
    LAB_ONLY = "LAB_ONLY"
    REFERENCE_ONLY = "REFERENCE_ONLY"


@dataclass(frozen=True)
class TransportCapabilities:
    mt: bool
    mo: bool
    dlr: bool
    voice: bool = False


@dataclass(frozen=True)
class TransportProfile:
    key: TransportKey
    display_name: str
    policy: TransportPolicy
    capabilities: TransportCapabilities
    requires_hardware: bool
    source_reference: str
    notes: str = ""

    @property
    def usable_for_sms(self) -> bool:
        return self.policy is not TransportPolicy.REFERENCE_ONLY and (
            self.capabilities.mt or self.capabilities.mo
        )


class TransportConfigurationError(ValueError):
    """Raised when a source is selected outside its declared safety boundary."""


_PROFILES: tuple[TransportProfile, ...] = (
    TransportProfile(
        key=TransportKey.ANDROID,
        display_name="Android SIM Gateway",
        policy=TransportPolicy.PRODUCTION,
        capabilities=TransportCapabilities(mt=True, mo=True, dlr=True),
        requires_hardware=True,
        source_reference="backend/app/android_gateway.py",
        notes="Uses tenant-scoped gateway_devices/gateway_sims and signed webhooks.",
    ),
    TransportProfile(
        key=TransportKey.JASMIN,
        display_name="Jasmin SMPP/HTTP",
        policy=TransportPolicy.PRODUCTION,
        capabilities=TransportCapabilities(mt=True, mo=True, dlr=True),
        requires_hardware=False,
        source_reference="backend/app/jasmin_client.py",
        notes="The existing outbox worker is the only submission entry point.",
    ),
    TransportProfile(
        key=TransportKey.LTE_5G_LAB,
        display_name="Open5GS/Kamailio LTE/5G laboratory",
        policy=TransportPolicy.LAB_ONLY,
        capabilities=TransportCapabilities(mt=True, mo=True, dlr=False, voice=True),
        requires_hardware=True,
        source_reference="vendor/source-intake/2026-12-31-skype/mini-mobile-7-main.zip",
        notes="Isolated test network; it is not an operator or a free SMS provider.",
    ),
    TransportProfile(
        key=TransportKey.SKYPE_COMPATIBILITY,
        display_name="Skype compatibility/reference",
        policy=TransportPolicy.REFERENCE_ONLY,
        capabilities=TransportCapabilities(mt=False, mo=False, dlr=False),
        requires_hardware=False,
        source_reference="vendor/source-intake/2026-12-31-skype/Skype4Py-master.zip",
        notes="Historical Skype material is retained for compatibility analysis only.",
    ),
)


class TransportCatalog:
    def __init__(self, profiles: Iterable[TransportProfile] = _PROFILES) -> None:
        values = tuple(profiles)
        keys = [profile.key for profile in values]
        if len(set(keys)) != len(keys):
            raise ValueError("Transport keys must be unique")
        self._profiles = {profile.key: profile for profile in values}

    def get(self, key: TransportKey | str) -> TransportProfile:
        try:
            normalized = key if isinstance(key, TransportKey) else TransportKey(str(key).upper())
            return self._profiles[normalized]
        except (KeyError, ValueError) as exc:
            raise TransportConfigurationError(f"Unknown SMS transport: {key}") from exc

    def all(self) -> tuple[TransportProfile, ...]:
        return tuple(self._profiles[key] for key in TransportKey if key in self._profiles)

    def production_sms(self) -> tuple[TransportProfile, ...]:
        return tuple(
            profile for profile in self._profiles.values()
            if profile.policy is TransportPolicy.PRODUCTION and profile.usable_for_sms
        )

    def assert_sms_allowed(self, key: TransportKey | str, *, lab_mode: bool = False) -> TransportProfile:
        profile = self.get(key)
        if profile.policy is TransportPolicy.REFERENCE_ONLY:
            raise TransportConfigurationError(
                f"{profile.key.value} is reference-only and cannot submit SMS"
            )
        if profile.policy is TransportPolicy.LAB_ONLY and not lab_mode:
            raise TransportConfigurationError(
                f"{profile.key.value} requires explicit lab_mode=true"
            )
        if not profile.usable_for_sms:
            raise TransportConfigurationError(
                f"{profile.key.value} has no SMS capability"
            )
        return profile


transport_catalog = TransportCatalog()


def normalize_sms_transport(value: str | None) -> TransportKey:
    """Map database values to one canonical key without silent fallbacks."""
    if value is None or not value.strip():
        return TransportKey.JASMIN
    return transport_catalog.get(value.strip()).key
