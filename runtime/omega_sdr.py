"""Bounded SDR abstraction for OMEGA-X.

This is a receive-only, metadata-first adapter.  It can generate deterministic
test observations without hardware and can inspect approved Linux device nodes
without opening or transmitting on them.  Physical radio capture remains
explicitly driver-required.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Iterable


class SdrMode(StrEnum):
    SYNTHETIC = "synthetic"
    DRIVER_REQUIRED = "driver-required"
    RECEIVE_ONLY = "receive-only"


class SdrError(ValueError):
    pass


@dataclass(frozen=True)
class SdrDevice:
    identifier: str
    family: str
    node: str | None
    mode: SdrMode
    receive_only: bool
    available: bool


@dataclass(frozen=True)
class SdrCapabilities:
    mode: SdrMode
    devices: tuple[SdrDevice, ...]
    hardware_present: bool
    transmit_enabled: bool = False
    reason: str = ""


@dataclass(frozen=True)
class SdrObservation:
    device_id: str
    center_frequency_hz: int
    sample_rate_hz: int
    sample_count: int
    rms: float
    peak: float
    digest: str
    synthetic: bool

    def as_metadata(self) -> dict[str, object]:
        return {
            "source": "sdr",
            "event_type": "rf_activity",
            "device_id": self.device_id,
            "frequency_hz": self.center_frequency_hz,
            "sample_rate_hz": self.sample_rate_hz,
            "sample_count": self.sample_count,
            "rms": round(self.rms, 8),
            "peak": round(self.peak, 8),
            "observation_digest": self.digest,
            "synthetic": self.synthetic,
            "receive_only": True,
        }


_DEVICE_PATTERNS = (
    (re.compile(r"rtl|airspy|hackrf|blade|usrp|uhd", re.I), "sdr"),
    (re.compile(r"iio:device", re.I), "iio-sdr"),
)


def _safe_identifier(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise SdrError("invalid SDR identifier")
    return value


def probe_sdr(*, dev_root: str = "/dev") -> SdrCapabilities:
    """Discover likely SDR nodes without opening, claiming or transmitting."""
    devices: list[SdrDevice] = []
    try:
        names = sorted(os.listdir(dev_root))
    except OSError:
        names = []
    for name in names:
        full = f"{dev_root}/{name}"
        for pattern, family in _DEVICE_PATTERNS:
            if pattern.search(name):
                devices.append(SdrDevice(name, family, full, SdrMode.DRIVER_REQUIRED, True, os.path.exists(full)))
                break
    return SdrCapabilities(
        SdrMode.RECEIVE_ONLY if devices else SdrMode.DRIVER_REQUIRED,
        tuple(devices),
        bool(devices),
        False,
        "device nodes discovered; explicit approved driver is still required" if devices else "no SDR device node discovered",
    )


class SyntheticSdr:
    """Deterministic local source used for tests and SIL/HIL preparation."""

    def __init__(self, *, device_id: str = "synthetic-sdr", phase_step: float = 0.17) -> None:
        self.device_id = _safe_identifier(device_id)
        if not math.isfinite(phase_step) or phase_step <= 0 or phase_step > math.pi:
            raise SdrError("phase_step out of range")
        self.phase_step = phase_step

    def observe(self, *, center_frequency_hz: int, sample_rate_hz: int, sample_count: int = 1024) -> SdrObservation:
        if not 1 <= center_frequency_hz <= 1_000_000_000_000:
            raise SdrError("center frequency out of range")
        if not 1 <= sample_rate_hz <= 10_000_000_000:
            raise SdrError("sample rate out of range")
        if not 16 <= sample_count <= 65_536:
            raise SdrError("sample_count must be between 16 and 65536")
        samples = [complex(math.cos(i * self.phase_step), math.sin(i * self.phase_step)) for i in range(sample_count)]
        magnitudes = [abs(sample) for sample in samples]
        canonical = json.dumps({"device": self.device_id, "center": center_frequency_hz, "rate": sample_rate_hz, "count": sample_count, "phase": self.phase_step}, sort_keys=True).encode()
        return SdrObservation(
            self.device_id, center_frequency_hz, sample_rate_hz, sample_count,
            math.sqrt(sum(value * value for value in magnitudes) / sample_count),
            max(magnitudes), hashlib.sha256(canonical).hexdigest(), True,
        )


def sdr_capability_contract() -> dict[str, object]:
    caps = probe_sdr()
    return {
        "mode": caps.mode.value,
        "hardware_present": caps.hardware_present,
        "transmit_enabled": False,
        "receive_only": True,
        "devices": [device.__dict__ for device in caps.devices],
        "reason": caps.reason,
        "synthetic_backend": {"available": True, "deterministic": True},
    }
