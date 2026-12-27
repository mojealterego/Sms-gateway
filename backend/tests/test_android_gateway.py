import json
import uuid

import httpx
import pytest

from app.android_gateway import (
    ANDROID_WEBHOOK_EVENTS,
    AndroidGatewayCredentials,
    AndroidGatewayError,
    AndroidGatewayProvider,
    android_webhook_id,
    validate_android_gateway_base_url,
)
from app.config import settings


@pytest.mark.asyncio
async def test_local_send_uses_message_endpoint_sim_and_delivery_report(monkeypatch):
    message_id = str(uuid.uuid4())
    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        captured["authorization"] = request.headers.get("Authorization", "")
        return httpx.Response(200, json={"id": message_id})

    credentials = AndroidGatewayCredentials(
        base_url="https://192.168.1.25:8080",
        api_mode="LOCAL",
        username="local-user",
        password="local-password-very-long",
    )
    provider = AndroidGatewayProvider(
        credentials,
        transport=httpx.MockTransport(handler),
    )

    result = await provider.send_sms(
        message_id=message_id,
        recipient_e164="+48500100200",
        body="Test SMS",
        sim_number=2,
    )

    assert result == message_id
    assert captured["path"] == "/messages"
    assert captured["payload"] == {
        "id": message_id,
        "textMessage": {"text": "Test SMS"},
        "phoneNumbers": ["+48500100200"],
        "simNumber": 2,
        "withDeliveryReport": True,
    }
    assert captured["authorization"].startswith("Basic ")


@pytest.mark.asyncio
async def test_private_send_uses_third_party_api_path_and_device_id(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_private_allowed_hosts", "gateway.example.test")
    message_id = str(uuid.uuid4())
    captured = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"id": message_id})

    credentials = AndroidGatewayCredentials(
        base_url="https://gateway.example.test/3rdparty/v1",
        api_mode="PRIVATE",
        username="private-user",
        password="private-password-long",
        provider_device_id="android-device-123",
    )
    provider = AndroidGatewayProvider(
        credentials,
        transport=httpx.MockTransport(handler),
    )

    await provider.send_sms(
        message_id=message_id,
        recipient_e164="+48600100200",
        body="Private API",
        sim_number=1,
    )

    assert captured["path"] == "/3rdparty/v1/messages"
    assert captured["payload"]["deviceId"] == "android-device-123"
    assert captured["payload"]["simNumber"] == 1


@pytest.mark.asyncio
async def test_local_provider_falls_back_to_legacy_message_path_only_after_404():
    message_id = str(uuid.uuid4())
    paths = []

    async def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/messages":
            return httpx.Response(404, json={"message": "not found"})
        return httpx.Response(202, json={"id": message_id})

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(handler),
    )

    result = await provider.send_sms(
        message_id=message_id,
        recipient_e164="+48500100200",
        body="Legacy route",
        sim_number=1,
    )

    assert result == message_id
    assert paths == ["/messages", "/message"]


def test_event_subscriptions_cover_current_and_legacy_android_statuses():
    assert {
        "sms:received",
        "sms:sent",
        "sms:delivered",
        "sms:failed",
        "sms:cancelled",
        "app:started",
        "system:ping",
    } == set(ANDROID_WEBHOOK_EVENTS)
    assert all(len(android_webhook_id(
        "00000000-0000-4000-8000-000000000001",
        event,
    )) <= 36 for event in ANDROID_WEBHOOK_EVENTS)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("health_value", "expected"),
    [
        ("pass", "pass"),
        ("warn", "warn"),
        ("fail", "fail"),
    ],
)
async def test_local_health_status_preserves_vendor_pass_warn_fail(
    health_value,
    expected,
):
    paths = []

    async def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, json={"status": health_value})

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(handler),
    )

    assert await provider.health_status() == expected
    assert paths == ["/health"]
    assert await provider.health() is (expected == "pass")


@pytest.mark.asyncio
async def test_private_health_uses_versioned_health_and_device_endpoints(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_private_allowed_hosts", "gateway.example.test")
    paths = []

    async def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/3rdparty/v1/health":
            return httpx.Response(200, json={"status": "pass"})
        if request.url.path == "/3rdparty/v1/devices":
            return httpx.Response(200, json=[{"id": "android-device-123"}])
        return httpx.Response(404)

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://gateway.example.test/3rdparty/v1",
            api_mode="PRIVATE",
            username="private-user",
            password="private-password-long",
            provider_device_id="android-device-123",
        ),
        transport=httpx.MockTransport(handler),
    )

    assert await provider.health_status() == "pass"
    assert await provider.list_devices() == [{"id": "android-device-123"}]
    assert paths == [
        "/3rdparty/v1/health",
        "/3rdparty/v1/health",
        "/3rdparty/v1/devices",
    ]


@pytest.mark.asyncio
async def test_device_inventory_rejects_malformed_response():
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"devices": "not-an-array"})

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AndroidGatewayError) as error:
        await provider.list_devices()
    assert error.value.error_code == "ANDROID_DEVICE_LIST_INVALID"


@pytest.mark.asyncio
async def test_android_provider_does_not_retry_uncertain_post_timeout():
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("simulated timeout")

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(AndroidGatewayError) as error:
        await provider.send_sms(
            message_id=str(uuid.uuid4()),
            recipient_e164="+48500100200",
            body="Do not duplicate",
            sim_number=1,
        )
    assert error.value.uncertain is True
    assert error.value.error_code == "ANDROID_TRANSPORT_UNCERTAIN"
    assert calls == 1


@pytest.mark.asyncio
async def test_android_provider_marks_5xx_uncertain_and_4xx_definitive():
    async def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "temporarily unavailable"})

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(server_error),
    )
    with pytest.raises(AndroidGatewayError) as error:
        await provider.send_sms(
            message_id=str(uuid.uuid4()),
            recipient_e164="+48500100200",
            body="uncertain",
            sim_number=1,
        )
    assert error.value.uncertain is True

    async def client_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid number"})

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(client_error),
    )
    with pytest.raises(AndroidGatewayError) as error:
        await provider.send_sms(
            message_id=str(uuid.uuid4()),
            recipient_e164="+48500100200",
            body="definite",
            sim_number=1,
        )
    assert error.value.uncertain is False
    assert error.value.http_status == 400


@pytest.mark.asyncio
async def test_registers_each_supported_webhook_as_a_separate_subscription():
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(201, json={"id": json.loads(request.content)["id"]})

    provider = AndroidGatewayProvider(
        AndroidGatewayCredentials(
            base_url="https://192.168.1.25:8080",
            api_mode="LOCAL",
            username="user",
            password="password-long-enough",
        ),
        transport=httpx.MockTransport(handler),
    )

    registered = await provider.register_webhooks(
        "https://gateway.example.test/internal/android/webhooks/00000000-0000-4000-8000-000000000001",
        device_id="00000000-0000-4000-8000-000000000001",
    )

    assert registered == list(ANDROID_WEBHOOK_EVENTS)
    assert requests[0] == ("GET", "/webhooks")
    assert len([item for item in requests if item[0] == "POST"]) == len(ANDROID_WEBHOOK_EVENTS)


def test_local_http_is_allowed_only_for_private_lan_and_public_ip_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "production")
    assert validate_android_gateway_base_url(
        "http://192.168.1.25:8080",
        api_mode="LOCAL",
    ) == "http://192.168.1.25:8080"
    with pytest.raises(ValueError, match="literal LAN IP"):
        validate_android_gateway_base_url(
            "https://gateway.example.test",
            api_mode="LOCAL",
        )
    with pytest.raises(ValueError, match="private, loopback or VPN"):
        validate_android_gateway_base_url(
            "https://8.8.8.8:8080",
            api_mode="LOCAL",
        )


def test_local_loopback_http_is_development_only(monkeypatch):
    monkeypatch.setattr(settings, "app_env", "development")
    assert validate_android_gateway_base_url(
        "http://127.0.0.1:8080",
        api_mode="LOCAL",
    ) == "http://127.0.0.1:8080"

    monkeypatch.setattr(settings, "app_env", "production")
    with pytest.raises(ValueError, match="HTTP is allowed"):
        validate_android_gateway_base_url(
            "http://127.0.0.1:8080",
            api_mode="LOCAL",
        )


def test_private_hostname_requires_explicit_allowlist(monkeypatch):
    monkeypatch.setattr(settings, "android_gateway_private_allowed_hosts", "")
    with pytest.raises(ValueError, match="not in ANDROID_GATEWAY_PRIVATE_ALLOWED_HOSTS"):
        validate_android_gateway_base_url(
            "https://gateway.example.test/3rdparty/v1",
            api_mode="PRIVATE",
        )

    monkeypatch.setattr(
        settings,
        "android_gateway_private_allowed_hosts",
        "gateway.example.test",
    )
    assert validate_android_gateway_base_url(
        "https://gateway.example.test/3rdparty/v1",
        api_mode="PRIVATE",
    ) == "https://gateway.example.test/3rdparty/v1"
