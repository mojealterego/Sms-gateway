import math

import pytest

from app.dtmf import detect_dtmf, mask_dtmf
from app.pqc_policy import require_hybrid_pqc
from app.smpp_codec import SmppCodecError, validate_wire_password
from app.telemetry import TelemetryRing
from app.virtual_phone import translate_alpha_vanity, vanity_evaluation


def test_vanity_translation_and_entropy_tiers():
    # The PDF example omits the final S mapping; the keypad-correct value is 11 digits.
    assert translate_alpha_vanity("1-800-RED-CROSS") == "180073327677"
    assert vanity_evaluation("1234567890")["tier"] == "PLATINUM"
    assert vanity_evaluation("505055005")["tier"] == "SILVER"


def test_smpp_wire_password_limit_is_explicit():
    assert validate_wire_password("abcd1234") == "abcd1234"
    with pytest.raises(SmppCodecError):
        validate_wire_password("abcdefgh9")


def test_dtmf_detector_and_masking():
    sample_rate = 8000
    samples = [0.5 * math.sin(2 * math.pi * 697 * index / sample_rate) + 0.5 * math.sin(2 * math.pi * 1209 * index / sample_rate) for index in range(800)]
    assert detect_dtmf(samples, sample_rate, threshold=1e4).symbol == "1"
    assert mask_dtmf("1", authorized=False) == "MASKED"


def test_telemetry_ring_accounts_overwrite():
    ring = TelemetryRing(2)
    ring.push("jitter", {"ms": 1})
    ring.push("loss", {"pct": 0})
    ring.push("rtt", {"ms": 4})
    assert ring.metrics()["overwritten"] == 1
    assert [item.kind for item in ring.drain()] == ["loss", "rtt"]


def test_pqc_does_not_fake_unavailable_algorithms():
    with pytest.raises(RuntimeError, match="PQC provider unavailable"):
        require_hybrid_pqc()
    assert require_hybrid_pqc(allow_classical_fallback=True)["mode"] == "classical-fallback"
