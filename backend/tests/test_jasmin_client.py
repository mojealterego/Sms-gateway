import json
import uuid

import httpx
import pytest
from pydantic import SecretStr

from app.config import settings
from app.jasmin_client import JasminClient, JasminError


MESSAGE_UUID = "00000000-0000-4000-8000-000000000001"


def test_dlr_status_normalization():
    assert JasminClient.canonical_status("DELIVERED") == "DELIVRD"
    assert JasminClient.canonical_status("ACCEPTD") == "ENROUTE"
    assert JasminClient.canonical_status("REJECTD") == "UNDELIV"
    assert JasminClient.canonical_status("unrecognised") == "UNKNOWN"


@pytest.mark.asyncio
async def test_simulator_returns_distinct_ids_for_each_segment(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "simulator")
    client = JasminClient()

    ids = await client.send_sms(
        "+48500100200", "+48500100201", "test", 3,
        coding=0, message_uuid=MESSAGE_UUID,
    )

    assert len(ids) == 3
    assert len(set(ids)) == 3
    assert all(item.startswith("SIM-") for item in ids)


@pytest.mark.asyncio
async def test_http_submission_sends_coding_dlr_level_and_correlation_tag(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    monkeypatch.setattr(settings, "jasmin_http_url", "https://jasmin.example")
    monkeypatch.setattr(settings, "jasmin_dlr_url", "https://gateway.example/internal/jasmin/dlr")
    monkeypatch.setattr(settings, "jasmin_username", "gateway-user")
    monkeypatch.setattr(settings, "jasmin_password", SecretStr("test-password"))
    monkeypatch.setattr(settings, "app_env", "production")
    captured = {}

    def handler(request):
        captured["url"] = str(request.url)
        captured["payload"] = dict(request.content.decode().split("&"))
        return httpx.Response(200, text='Success "jasmin-message-123"')

    transport = httpx.MockTransport(handler)
    client = JasminClient(http_transport=transport)
    ids = await client.send_sms(
        "+48500100200", "+48500100201", "Zażółć", 1,
        coding=8, message_uuid=MESSAGE_UUID,
    )

    assert ids == ["jasmin-message-123"]
    assert captured["url"] == "https://jasmin.example/send"
    assert "coding=8" in request_body(captured["payload"])
    assert "dlr-level=3" in request_body(captured["payload"])
    assert f"tags={MESSAGE_UUID}" in request_body(captured["payload"])
    assert "password=test-password" in request_body(captured["payload"])


def request_body(payload):
    from urllib.parse import parse_qs, urlencode
    return urlencode({key: value for key, value in parse_qs("&".join(payload)).items()})


@pytest.mark.asyncio
async def test_http_json_response_can_return_per_segment_ids(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    monkeypatch.setattr(settings, "jasmin_http_url", "https://jasmin.example")
    monkeypatch.setattr(settings, "jasmin_dlr_url", "https://gateway.example/dlr")
    monkeypatch.setattr(settings, "jasmin_username", "gateway-user")
    monkeypatch.setattr(settings, "jasmin_password", SecretStr("test-password"))
    monkeypatch.setattr(settings, "app_env", "development")

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            json={"message_ids": ["segment-001", "segment-002"]},
        )
    )
    client = JasminClient(http_transport=transport)
    ids = await client.send_sms(
        "+48500100200", "+48500100201", "x" * 161, 2,
        coding=0, message_uuid=MESSAGE_UUID,
    )
    assert ids == ["segment-001", "segment-002"]


@pytest.mark.asyncio
async def test_http_submission_rejects_malformed_or_error_responses(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    monkeypatch.setattr(settings, "jasmin_http_url", "https://jasmin.example")
    monkeypatch.setattr(settings, "jasmin_dlr_url", "https://gateway.example/dlr")
    monkeypatch.setattr(settings, "jasmin_username", "gateway-user")
    monkeypatch.setattr(settings, "jasmin_password", SecretStr("test-password"))
    monkeypatch.setattr(settings, "app_env", "development")

    for body in ('Error "No route"', "Success", 'Success "bad id!"', "garbage"):
        transport = httpx.MockTransport(lambda request, body=body: httpx.Response(200, text=body))
        with pytest.raises(JasminError):
            await JasminClient(http_transport=transport).send_sms(
                "+48500100200", "+48500100201", "test", 1,
                coding=0, message_uuid=MESSAGE_UUID,
            )


@pytest.mark.asyncio
async def test_http_submission_rejects_non_200_without_exposing_provider_body(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    monkeypatch.setattr(settings, "jasmin_http_url", "https://jasmin.example")
    monkeypatch.setattr(settings, "jasmin_dlr_url", "https://gateway.example/dlr")
    monkeypatch.setattr(settings, "jasmin_username", "gateway-user")
    monkeypatch.setattr(settings, "jasmin_password", SecretStr("test-password"))
    monkeypatch.setattr(settings, "app_env", "development")
    transport = httpx.MockTransport(
        lambda request: httpx.Response(401, text="private provider details")
    )

    with pytest.raises(JasminError, match="status 401") as error:
        await JasminClient(http_transport=transport).send_sms(
            "+48500100200", "+48500100201", "test", 1,
            coding=0, message_uuid=MESSAGE_UUID,
        )
    assert "private provider details" not in str(error.value)


@pytest.mark.asyncio
async def test_http_submission_requires_coding_uuid_and_credentials(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    monkeypatch.setattr(settings, "jasmin_username", "gateway-user")
    monkeypatch.setattr(settings, "jasmin_password", SecretStr("test-password"))

    with pytest.raises(JasminError, match="data_coding"):
        await JasminClient().send_sms(
            "+48500100200", "+48500100201", "test", 1,
            message_uuid=MESSAGE_UUID,
        )
    with pytest.raises(JasminError, match="UUID"):
        await JasminClient().send_sms(
            "+48500100200", "+48500100201", "test", 1,
            coding=0,
        )


@pytest.mark.asyncio
async def test_http_submission_rejects_invalid_addresses_and_segment_count(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    client = JasminClient()
    with pytest.raises(JasminError):
        await client.send_sms(
            "not-a-number", "+48500100201", "test", 1,
            coding=0, message_uuid=MESSAGE_UUID,
        )
    with pytest.raises(JasminError):
        await client.send_sms(
            "+48500100200", "+48500100201", "test", 11,
            coding=0, message_uuid=MESSAGE_UUID,
        )


@pytest.mark.asyncio
async def test_http_timeout_is_reported_as_uncertain_submission(monkeypatch):
    monkeypatch.setattr(settings, "jasmin_mode", "http")
    monkeypatch.setattr(settings, "jasmin_http_url", "https://jasmin.example")
    monkeypatch.setattr(settings, "jasmin_dlr_url", "https://gateway.example/dlr")
    monkeypatch.setattr(settings, "jasmin_username", "gateway-user")
    monkeypatch.setattr(settings, "jasmin_password", SecretStr("test-password"))
    monkeypatch.setattr(settings, "app_env", "development")

    def handler(request):
        raise httpx.ReadTimeout("upstream timeout")

    with pytest.raises(JasminError, match="result may be uncertain"):
        await JasminClient(http_transport=httpx.MockTransport(handler)).send_sms(
            "+48500100200", "+48500100201", "test", 1,
            coding=0, message_uuid=MESSAGE_UUID,
        )
