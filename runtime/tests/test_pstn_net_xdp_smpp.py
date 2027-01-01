import pytest

from runtime.omega_capabilities import CapabilityAuthority, OMEGA_CAP_NET_ADMIN
from runtime.omega_net_admin import has_linux_cap_net_admin, probe_net_admin
from runtime.omega_pstn import DeterministicPstnCarrier, PstnCallRequest, PstnState, OmegaPstnGateway
from runtime.omega_smpp import Command, bind_transceiver, decode_pdu, parse_submit_sm, submit_sm
from runtime.omega_xdp import OmegaXdpPath


def test_pstn_is_idempotent_and_dno_safe():
    carrier = DeterministicPstnCarrier()
    gateway = OmegaPstnGateway(carrier, owned_clis={"+48123456789"}, dno={"+48987654321"})
    request = PstnCallRequest("req-1", "+48 123 456 789", "+48500100200", True)
    first = gateway.originate(request)
    assert first.state is PstnState.ORIGINATING
    assert gateway.originate(request) == first
    rejected = gateway.originate(PstnCallRequest("req-2", "+48987654321", "+48500100200", True))
    assert rejected.state is PstnState.REJECTED


def test_linux_capability_parser_uses_bit_12():
    assert has_linux_cap_net_admin("CapEff:\t0000000000001000\n")
    assert not has_linux_cap_net_admin("CapEff:\t0000000000000000\n")
    assert isinstance(probe_net_admin().can_apply, bool)


def test_xdp_path_has_bounded_userspace_fallback():
    path = OmegaXdpPath(max_frame=128)
    assert path.process(b"x" * 14, lambda frame: frame[0:1] == b"x")
    assert not path.process(b"x" * 129, lambda _: True)


def test_smpp_v34_pdu_roundtrip_and_wire_password_limit():
    bind = bind_transceiver("esme", "secret8", sequence=7)
    decoded = decode_pdu(bind.encode())
    assert decoded.command is Command.BIND_TRANSCEIVER
    assert decoded.sequence == 7
    submit = submit_sm("+48123456789", "+48500100200", "hello")
    decoded_submit = decode_pdu(submit.encode())
    assert decoded_submit.command is Command.SUBMIT_SM
    assert parse_submit_sm(decoded_submit) == ("+48123456789", "+48500100200", "hello")
    with pytest.raises(Exception):
        bind_transceiver("esme", "too-long9")
