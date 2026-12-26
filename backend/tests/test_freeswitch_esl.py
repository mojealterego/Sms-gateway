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
        ("+48500100200\\r\\napi originate &hangup()", "+48500100200"),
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
    monkeypatch.setattr(settings, "freeswitch_password", "secret\\napi originate &hangup()")
    with pytest.raises(FreeSwitchError, match="control characters"):
        await FreeSwitchESL().originate("+48500100200", "+48600100200")


async def _run_esl_server(monkeypatch, command_response: bytes, *, auth_response: bytes = b"Content-Type: command/reply\\nReply-Text: +OK accepted\\n\\n"):
    captured = []

    async def fake_freeswitch(reader, writer):
        writer.write(b"Content-Type: auth/request\\n\\n")
        await writer.drain()
        auth = await asyncio.wait_for(reader.readuntil(b"\\n\\n"), timeout=2)
        assert b"auth test-secret" in auth
        writer.write(auth_response)
        await writer.drain()
        if b"+OK" in auth_response:
            command = await asyncio.wait_for(reader.readuntil(b"\\n\\n"), timeout=2)
            captured.append(command.decode("ascii"))
            writer.write(command_response)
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
        return result, captured
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_esl_command_uses_verified_cli_and_reads_complete_api_response(monkeypatch):
    result, captured = await _run_esl_server(
        monkeypatch,
        b"Content-Type: api/response\\nContent-Length: 3\\n\\n+OK",
    )
    assert result.startswith("FS-CALL-")
    assert len(captured) == 1
    assert "gateway_verified_cli=true" in captured[0]
    assert "origination_caller_id_number=+48500100200" in captured[0]
    assert "sip_cid_type=pid" in captured[0]
    assert "sofia/gateway/pl_carrier/+48600100200" in captured[0]
    assert "sip_h_P-Asserted-Identity" not in captured[0]


@pytest.mark.asyncio
async def test_esl_rejects_api_error_body_even_when_headers_are_valid(monkeypatch):
    with pytest.raises(FreeSwitchError, match="rejected call originate"):
        await _run_esl_server(
            monkeypatch,
            b"Content-Type: api/response\\nContent-Length: 14\\n\\n-ERR originate",
        )


@pytest.mark.asyncio
async def test_esl_rejects_authentication_failure(monkeypatch):
    with pytest.raises(FreeSwitchError, match="authentication failed"):
        await _run_esl_server(
            monkeypatch,
            b"",
            auth_response=b"Content-Type: command/reply\\nReply-Text: -ERR invalid\\n\\n",
        )


@pytest.mark.asyncio
async def test_esl_rejects_invalid_content_length(monkeypatch):
    with pytest.raises(FreeSwitchError, match="Content-Length"):
        await _run_esl_server(
            monkeypatch,
            b"Content-Type: api/response\\nContent-Length: invalid\\n\\n",
        )


@pytest.mark.asyncio
async def test_click_to_call_simulator_uses_allowlisted_agent_and_number_trunk(monkeypatch):
    monkeypatch.setattr(settings, "freeswitch_mode", "simulator")
    monkeypatch.setattr(settings, "sip_domain", "pbx.example.test")
    monkeypatch.setattr(settings, "sip_allowed_agent_extensions", "agent1001,agent1002")
    result = await FreeSwitchESL().originate_click_to_call(
        "+48500100200", "+48600100200", "agent1001", "pl_primary_smpp"
    )
    assert re.fullmatch(r"SIM-CALL-[0-9a-f-]{36}", result)


@pytest.mark.asyncio
async def test_click_to_call_rejects_unallowlisted_or_injected_agent(monkeypatch):
    monkeypatch.setattr(settings, "freeswitch_mode", "simulator")
    monkeypatch.setattr(settings, "sip_allowed_agent_extensions", "agent1001")
    with pytest.raises(FreeSwitchError, match="not enabled"):
        await FreeSwitchESL().originate_click_to_call(
            "+48500100200", "+48600100200", "agent1002", "pl_primary_smpp"
        )
    with pytest.raises(FreeSwitchError, match="Invalid SIP agent"):
        await FreeSwitchESL().originate_click_to_call(
            "+48500100200", "+48600100200", "agent1001} &hangup()", "pl_primary_smpp"
        )


@pytest.mark.asyncio
async def test_click_to_call_rejects_unsafe_trunk_and_recording(monkeypatch):
    monkeypatch.setattr(settings, "freeswitch_mode", "simulator")
    with pytest.raises(FreeSwitchError, match="trunk"):
        await FreeSwitchESL().originate_click_to_call(
            "+48500100200", "+48600100200", "agent1001", "primary}/evil"
        )
    with pytest.raises(FreeSwitchError, match="recording is disabled"):
        await FreeSwitchESL().originate_click_to_call(
            "+48500100200", "+48600100200", "agent1001", "pl_primary_smpp", record=True
        )


@pytest.mark.asyncio
async def test_click_to_call_esl_uses_agent_and_database_trunk(monkeypatch):
    captured = []
    response_body = b"+OK call accepted"

    async def fake_freeswitch(reader, writer):
        writer.write(b"Content-Type: auth/request\n\n")
        await writer.drain()
        auth = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2)
        assert b"auth test-secret" in auth
        writer.write(b"Content-Type: command/reply\nReply-Text: +OK accepted\n\n")
        await writer.drain()
        command = await asyncio.wait_for(reader.readuntil(b"\n\n"), timeout=2)
        captured.append(command.decode("ascii"))
        response = (
            b"Content-Type: api/response\nContent-Length: "
            + str(len(response_body)).encode("ascii")
            + b"\n\n"
            + response_body
        )
        writer.write(response)
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(fake_freeswitch, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(settings, "freeswitch_mode", "esl")
    monkeypatch.setattr(settings, "freeswitch_host", "127.0.0.1")
    monkeypatch.setattr(settings, "freeswitch_port", port)
    monkeypatch.setattr(settings, "freeswitch_password", "test-secret")
    monkeypatch.setattr(settings, "sip_domain", "pbx.example.test")
    monkeypatch.setattr(settings, "sip_allowed_agent_extensions", "agent1001")
    try:
        result = await FreeSwitchESL().originate_click_to_call(
            "+48500100200", "+48600100200", "agent1001", "pl_carrier"
        )
    finally:
        server.close()
        await server.wait_closed()

    assert result.startswith("FS-CALL-")
    assert len(captured) == 1
    assert "gateway_verified_cli=true" in captured[0]
    assert "origination_caller_id_number=+48500100200" in captured[0]
    assert "effective_caller_id_number=+48500100200" in captured[0]
    assert "user/agent1001@pbx.example.test" in captured[0]
    assert "&bridge(sofia/gateway/pl_carrier/+48600100200)" in captured[0]
    assert "absolute_codec_string='PCMA,PCMU'" in captured[0]
    assert "sip_h_P-Asserted-Identity" not in captured[0]
