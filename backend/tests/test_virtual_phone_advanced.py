import pytest

from app.virtual_phone_advanced import (
    Codec,
    RtpStats,
    VanityNumberEngine,
    VanityTier,
    evaluate_vanity_number,
    resolve_enum_route,
    session_log_payload,
)


def test_advanced_vanity_engine_scores_pdf_tiers():
    assert evaluate_vanity_number("+48123456789").tier is VanityTier.PLATINUM
    assert evaluate_vanity_number("+48501501501").tier in {VanityTier.GOLD, VanityTier.SILVER}
    assert VanityNumberEngine().generate("+48", target=VanityTier.STANDARD, count=3)[0].e164.startswith("+48")


def test_routing_policy_primitives_are_bounded():
    assert resolve_enum_route("+48500100200") == "sip:+48500100200@gowm-x.internal"
    stats = RtpStats(packets=1000, lost=5, jitter_ms=2.5, round_trip_ms=40)
    payload = session_log_payload(call_id="c-1", caller="+48123456789", callee_alias="vip", duration_seconds=10, rtp=stats)
    assert payload["rtp_stats"]["loss_ratio"] == 0.005
    assert Codec.OPUS.value == "opus"


def test_invalid_rtp_and_enum_inputs_are_rejected():
    with pytest.raises(ValueError):
        RtpStats(packets=1, lost=2, jitter_ms=1, round_trip_ms=1)
    with pytest.raises(ValueError):
        resolve_enum_route("not-a-number")
