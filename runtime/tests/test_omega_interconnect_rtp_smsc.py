import pytest

from runtime.omega_interconnect import InterconnectRequest, OperatorEndpoint, OmegaInterconnect
from runtime.omega_kernel_bypass import FastPathMode, OmegaPacketFastPath
from runtime.omega_rtp import RtpJitterTracker, RtpPacket, RtpError, SrtpContext, decode_rtp, encode_rtp
from runtime.omega_smsc import MessageState, OmegaSmsc, SmscError


@pytest.mark.asyncio
async def test_interconnect_is_idempotent_and_signed():
    core = OmegaInterconnect(signing_key=b"k" * 32)
    core.register(OperatorEndpoint("op", "SMPP", "operator.invalid", 2775))
    request = InterconnectRequest("idem-1", "+48123456789", "+48500100200", True)
    first = await core.submit("op", request)
    second = await core.submit("op", request)
    assert first == second and first.side_effect and core.verify_receipt(first)


def test_rtp_roundtrip_srtp_replay_and_jitter():
    packet = RtpPacket(1, 800, 42, 111, b"audio")
    assert decode_rtp(encode_rtp(packet)) == packet
    crypto = SrtpContext(b"k" * 16, b"s" * 12)
    protected = crypto.protect(packet)
    assert crypto.unprotect(protected).payload == b"audio"
    with pytest.raises(RtpError):
        crypto.unprotect(protected)
    tracker = RtpJitterTracker()
    assert tracker.observe(packet, 0.1)["received"] == 1
    assert tracker.observe(RtpPacket(3, 2400, 42, 111, b"x"), 0.3)["lost"] == 1


def test_smsc_mt_mo_and_final_dlr():
    smsc = OmegaSmsc(allowed_sources={"+48123456789"}, signing_secret=b"s" * 32)
    message = smsc.submit_mt("+48123456789", "+48500100200", "hello", idempotency_key="m1")
    assert smsc.submit_mt("+48123456789", "+48500100200", "changed", idempotency_key="m1") == message
    assert smsc.mark_enroute("m1").state is MessageState.ENROUTE
    assert smsc.mark_dlr("m1", MessageState.DELIVRD).state is MessageState.DELIVRD
    with pytest.raises(SmscError):
        smsc.mark_dlr("m1", MessageState.UNDELIV)
    signature = smsc.sign_mo("+48500100200", "+48123456789", "reply")
    assert smsc.ingest_mo("+48500100200", "+48123456789", "reply", signature).body == "reply"


def test_fast_path_is_explicitly_rootless():
    path = OmegaPacketFastPath()
    assert path.capabilities.mode in {FastPathMode.USERSPACE, FastPathMode.AF_XDP}
    assert path.process(b"packet", lambda item: item == b"packet")
