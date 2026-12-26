import asyncio
import re

import pytest

from app.config import settings
from app.freeswitch_esl import FreeSwitchESL, FreeSwitchError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller,callee",
    [
        ("+48701234567", "+48500100200"),
        ("+48801234567", "+48500100200"),
        ("+48500100200", "+48701234567"),
        ("500100200", "+48500100200"),
        ("+48500100200", "sofia/gateway/evil"),
        ("+48500100200\r\napi originate &hangup()", "+48500100200"),
    ],
)
async def test_originate_rejects_invalid_numbers_before_simulation(monkeypatch, caller, callee):
    monkeypatch.setattr(settings, "freeswitch_mode", "simulator")
    with pytest.raises(FreeSwitchError):
        await FreeSwitchESL().originate(caller, callee)


@pytest.mark.asyncio
async def test_simulator_accepts_eligible_polish_e164(monkeypatch):
    monkeypatch.setattr(settings, "freeswitch_mode", "simulator")
    result = await FreeSwitchESL().originate("+48500100200", "+48600100200")
    assert re.fullmatch(r"SIM-CALL-[0-9a-f-]{36}", result)


@pytest.mark.asyncio
async def test_esl_rejects_password_line_break_before_opening_socket(monkeypatch):
    monkeypatch.setattr(settings, "freeswitch_mode", "esl")
    monkeypatch.setattr(settings, "freeswitch_password", "secret\napi originate &hangup()")
    with pytest.raises(FreeSwitchError, match="control characters"):
        await FreeSwitchESL().originate("+48500100200", "+48600100200")


@pytest.mark.asyncio
async def test_esl_command_uses_verified_cli_and_configured_gateway(monkeypatch):
    captured = []

    async def fake_freeswitch(reader, writer):
        writer.write(b"Content-Type: auth/request\n\n")
        await writer.drain()
        auth = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2)
        assert b"auth test-secret" in auth
        writer.write(b"Content-Type: command/reply\nReply-Text: +OK accepted\n\n")
        await writer.drain()
        command = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2)
        captured.append(command.decode("utf-8"))
        writer.write(b"Content-Type: api/response\nContent-Length: 3\n\n+OK")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(fake_freeswitch, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(settings, "freeswitch_mode", "esl")
    monkeypatch.setattr(settings, "freeswitch_host", "127.0.0.1")
    monkeypatch.setattr(settings, "freeswitch_port", port)
    monkeypatch.setattr(settings, "freeswitch_password", "test-secret")

    try:
        result = await FreeSwitchESL().originate("+48500100200", "+48600100200")
    finally:
        server.close()
        await server.wait_closed()

    assert result.startswith("FS-CALL-")
    assert len(captured) == 1
    assert "gateway_verified_cli=true" in captured[0]
    assert "origination_caller_id_number=+48500100200" in captured[0]
    assert "sip_cid_type=pid" in captured[0]
    assert "sofia/gateway/pl_carrier/+48600100200" in captured[0]
    assert "sip_h_P-Asserted-Identity" not in captured[0]
