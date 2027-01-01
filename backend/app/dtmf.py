"""Pure Goertzel DTMF detector and privacy masking policy."""

from __future__ import annotations

import math
from dataclasses import dataclass


DTMF_FREQUENCIES = {
    "1": (697, 1209), "2": (697, 1336), "3": (697, 1477), "A": (697, 1633),
    "4": (770, 1209), "5": (770, 1336), "6": (770, 1477), "B": (770, 1633),
    "7": (852, 1209), "8": (852, 1336), "9": (852, 1477), "C": (852, 1633),
    "*": (941, 1209), "0": (941, 1336), "#": (941, 1477), "D": (941, 1633),
}


@dataclass(frozen=True)
class DtmfDetection:
    symbol: str
    low_power: float
    high_power: float
    confidence: float


def goertzel_power(samples: list[float] | tuple[float, ...], frequency: float, sample_rate: int) -> float:
    if not samples or sample_rate <= 0 or frequency <= 0:
        raise ValueError("samples, frequency and sample_rate must be positive")
    coefficient = 2.0 * math.cos(2.0 * math.pi * frequency / sample_rate)
    q0 = q1 = q2 = 0.0
    for sample in samples:
        q0 = coefficient * q1 - q2 + float(sample)
        q2, q1 = q1, q0
    return max(0.0, q1 * q1 + q2 * q2 - coefficient * q1 * q2)


def detect_dtmf(samples: list[float] | tuple[float, ...], sample_rate: int = 8000, threshold: float = 1e5) -> DtmfDetection | None:
    best: DtmfDetection | None = None
    for symbol, (low, high) in DTMF_FREQUENCIES.items():
        low_power = goertzel_power(samples, low, sample_rate)
        high_power = goertzel_power(samples, high, sample_rate)
        confidence = min(low_power, high_power)
        if confidence >= threshold and (best is None or confidence > best.confidence):
            best = DtmfDetection(symbol, low_power, high_power, confidence)
    return best


def mask_dtmf(symbol: str, *, authorized: bool) -> str:
    if symbol not in DTMF_FREQUENCIES:
        raise ValueError("invalid DTMF symbol")
    return symbol if authorized else "MASKED"
