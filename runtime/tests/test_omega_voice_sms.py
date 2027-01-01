import math

import pytest

from runtime.omega_kannel import OmegaKannelGateway
from runtime.omega_media import MediaError, MediaState, OmegaMediaCore
from runtime.omega_postgres import OmegaPostgres
from runtime.omega_sbc import OmegaSbc, parse_sip_message


def _invite(cli="+48123456789", destination="+48500100200"):
    return (f"INVITE sip:{destination}@carrier SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1\r\n"
            f"From: <sip:{cli}@gateway>\r\n"
            "Call-ID: test-1\r\nContent-Length: 0\r\n\r\n")


def test_sbc_allows_owned_cli_and_rejects_dno():
    sbc = OmegaSbc(owned_clis={"+48123456789"}, dno_numbers={"+48987654321"})
    assert sbc.route(_invite()).status == 100
    assert sbc.route(_invite("+48987654321")).status == 403
    assert parse_sip_message(_invite()).headers["call-id"] == "test-1"


def test_media_core_negotiates_and_tracks_loss():
    core = OmegaMediaCore()
    session = core.create_session("a", "b", ["G722", "opus"])
    assert session.codec == "opus"
    core.activate(session.session_id)
    stats = core.update_rtp(session.session_id, packets=100, lost_packets=2, jitter_ms=1.5)
    assert stats["loss_pct"] == 1.9608
    assert core.end(session.session_id).state is MediaState.ENDED
    with pytest.raises(MediaError):
        core.update_rtp(session.session_id, packets=1, lost_packets=0, jitter_ms=0)


def test_kannel_submission_is_auditable(tmp_path):
    db = OmegaPostgres(tmp_path / "kannel.db")
    gateway = OmegaKannelGateway(db, credentials={"esme": "secret8"})
    assert gateway.bind("esme", "secret8")
    message = gateway.submit("+48123456789", "+48500100200", "hello")
    assert message.message_id and gateway.submissions == [message]
    db.close()
