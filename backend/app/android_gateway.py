"""REST adapter for capcom6/android-sms-gateway Local and Private modes."""
from __future__ import annotations

import hashlib
import ipaddress
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from .config import settings

ANDROID_WEBHOOK_EVENTS = (
    # Register exactly one alias for each logical state. Subscribing to both
    # sms:* and message:* would create duplicate deliveries for one provider event.
    "sms:received",
    "sms:sent",
    "sms:delivered",
    "sms:failed",
    "sms:cancelled",
    "app:started",
    "system:ping",
)


def android_webhook_id(device_id: str, event_type: str) -> str:
    digest = hashlib.sha256(f"{device_id}:{event_type}".encode("utf-8")).hexdigest()[:32]
    return "gw-" + digest


class AndroidGatewayError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_code: str,
        uncertain: bool,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.uncertain = uncertain
        self.http_status = http_status


@dataclass(frozen=True)
class AndroidGatewayCredentials:
    base_url: str
    api_mode: str
    username: str
    password: str
    provider_device_id: str | None = None


def validate_android_gateway_base_url(
    base_url: str,
    *,
    allowed_cidrs: str | None = None,
    allowed_private_hosts: str | None = None,
    api_mode: str = "LOCAL",
    allow_loopback: bool | None = None,
) -> str:
    """Reject arbitrary destinations while supporting the vendor's local HTTP server."""
    value = base_url.strip().rstrip("/")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"https", "http"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Android gateway URL must be an absolute HTTP(S) URL without credentials or query")
    if api_mode not in {"LOCAL", "PRIVATE"}:
        raise ValueError("Android gateway api_mode must be LOCAL or PRIVATE")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError("Android gateway port is invalid")

    try:
        address = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        address = None

    raw_cidrs = allowed_cidrs or settings.android_gateway_allowed_cidrs
    networks = [
        ipaddress.ip_network(item.strip(), strict=False)
        for item in raw_cidrs.split(",")
        if item.strip()
    ]

    if api_mode == "LOCAL":
        if address is None:
            raise ValueError("LOCAL Android gateway URLs must use a literal LAN IP address")
        if address.is_unspecified or address.is_multicast or address.is_link_local or address.is_global:
            raise ValueError("LOCAL Android gateway IP must be a private or loopback address")
        development_loopback = (
            address.is_loopback
            and settings.app_env != "production"
            and (allow_loopback is None or allow_loopback)
        )
        if parsed.scheme == "http" and address.is_loopback and not development_loopback:
            raise ValueError("Loopback HTTP is allowed only in development")
        if not development_loopback and not any(
            address.version == network.version and address in network
            for network in networks
        ):
            raise ValueError("Android gateway IP is outside ANDROID_GATEWAY_ALLOWED_CIDRS")
        # Android Local Server documents HTTP on the private LAN. Protect that path
        # with a private network/VPN; HTTPS is preferred where a trusted device CA exists.
    else:
        if parsed.scheme != "https":
            raise ValueError("PRIVATE Android gateway URLs must use HTTPS")
        if address is not None:
            if not any(
                address.version == network.version and address in network
                for network in networks
            ):
                raise ValueError("Private Android gateway IP is outside ANDROID_GATEWAY_ALLOWED_CIDRS")
        else:
            hosts = {
                item.strip().lower()
                for item in (
                    allowed_private_hosts or settings.android_gateway_private_allowed_hosts
                ).split(",")
                if item.strip()
            }
            if parsed.hostname.lower() not in hosts:
                raise ValueError("PRIVATE Android gateway hostname is not in ANDROID_GATEWAY_PRIVATE_ALLOWED_HOSTS")

    return value

class AndroidGatewayProvider:
    """One HTTP client per operation; no automatic retry after uncertain POST results."""

    def __init__(
        self,
        credentials: AndroidGatewayCredentials,
        *,
        timeout_seconds: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.credentials = credentials
        if credentials.api_mode not in {"LOCAL", "PRIVATE"}:
            raise ValueError("Android gateway api_mode must be LOCAL or PRIVATE")
        self.base_url = validate_android_gateway_base_url(
            credentials.base_url,
            api_mode=credentials.api_mode,
        )
        if not credentials.username or not credentials.password:
            raise ValueError("Android gateway Basic Auth credentials are required")
        if credentials.provider_device_id is not None and not 1 <= len(credentials.provider_device_id) <= 21:
            raise ValueError("Android provider device id must contain 1-21 characters")
        self.timeout_seconds = timeout_seconds or settings.android_gateway_http_timeout_seconds
        self.transport = transport
        self.verify_tls: bool | str = settings.android_gateway_ca_bundle or True
        self._auth = httpx.BasicAuth(credentials.username, credentials.password)

    def _url(self, path: str) -> str:
        return self.base_url + "/" + path.lstrip("/")

    def _path(self, local: str, private: str) -> str:
        return local if self.credentials.api_mode == "LOCAL" else private

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        try:
            async with httpx.AsyncClient(
                auth=self._auth,
                timeout=httpx.Timeout(self.timeout_seconds),
                follow_redirects=False,
                transport=self.transport,
                trust_env=False,
                verify=self.verify_tls,
            ) as client:
                response = await client.request(
                    method,
                    self._url(path),
                    json=json_body,
                    headers={"Accept": "application/json"},
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            # A POST may already have reached the Android queue. It must not be retried blindly.
            raise AndroidGatewayError(
                "Android gateway transport result is uncertain",
                error_code="ANDROID_TRANSPORT_UNCERTAIN",
                uncertain=method.upper() in {"POST", "PUT", "PATCH"},
            ) from exc

        if response.is_redirect:
            raise AndroidGatewayError(
                "Android gateway redirects are disabled",
                error_code="ANDROID_REDIRECT_REJECTED",
                uncertain=False,
                http_status=response.status_code,
            )
        if response.status_code >= 500:
            raise AndroidGatewayError(
                "Android gateway returned a server error",
                error_code="ANDROID_SERVER_ERROR",
                uncertain=method.upper() in {"POST", "PUT", "PATCH"},
                http_status=response.status_code,
            )
        if response.status_code >= 400:
            raise AndroidGatewayError(
                "Android gateway rejected the request",
                error_code="ANDROID_REQUEST_REJECTED",
                uncertain=False,
                http_status=response.status_code,
            )
        return response

    @staticmethod
    def _response_json(response: httpx.Response) -> dict[str, Any]:
        if not response.content:
            return {}
        try:
            value = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise AndroidGatewayError(
                "Android gateway returned a malformed response",
                error_code="ANDROID_RESPONSE_INVALID",
                uncertain=True,
                http_status=response.status_code,
            ) from exc
        if not isinstance(value, dict):
            raise AndroidGatewayError(
                "Android gateway returned an unexpected response",
                error_code="ANDROID_RESPONSE_INVALID",
                uncertain=True,
                http_status=response.status_code,
            )
        return value

    async def send_sms(
        self,
        *,
        message_id: str,
        recipient_e164: str,
        body: str,
        sim_number: int,
    ) -> str:
        if not 1 <= sim_number <= 3:
            raise ValueError("Android SMS SIM number must be between 1 and 3")
        payload: dict[str, Any] = {
            "id": message_id,
            "textMessage": {"text": body},
            "phoneNumbers": [recipient_e164],
            "simNumber": sim_number,
            "withDeliveryReport": True,
        }
        if self.credentials.api_mode == "PRIVATE" and self.credentials.provider_device_id:
            payload["deviceId"] = self.credentials.provider_device_id

        # Current API uses /messages. Older Local Server releases used /message;
        # falling back on a definitive 404 is safe because no request was accepted.
        path = self._path("messages", "messages")
        try:
            response = await self._request("POST", path, json_body=payload)
        except AndroidGatewayError as exc:
            if exc.http_status != 404:
                raise
            response = await self._request(
                "POST",
                self._path("message", "message"),
                json_body=payload,
            )
        result = self._response_json(response)
        provider_id = result.get("id") or result.get("messageId") or message_id
        if not isinstance(provider_id, str) or provider_id != message_id:
            raise AndroidGatewayError(
                "Android gateway did not preserve the idempotent message identifier",
                error_code="ANDROID_MESSAGE_ID_MISMATCH",
                uncertain=True,
                http_status=response.status_code,
            )
        return provider_id

    async def list_webhooks(self) -> list[dict[str, Any]]:
        path = self._path("webhooks", "webhooks")
        response = await self._request("GET", path)
        if not response.content:
            return []
        try:
            value = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise AndroidGatewayError(
                "Android gateway returned a malformed webhook list",
                error_code="ANDROID_WEBHOOK_LIST_INVALID",
                uncertain=False,
                http_status=response.status_code,
            ) from exc
        if isinstance(value, list):
            rows = value
        elif isinstance(value, dict):
            rows = value.get("webhooks", value.get("items", []))
        else:
            rows = None
        if not isinstance(rows, list):
            raise AndroidGatewayError(
                "Android gateway returned an invalid webhook list",
                error_code="ANDROID_WEBHOOK_LIST_INVALID",
                uncertain=False,
                http_status=response.status_code,
            )
        return [row for row in rows if isinstance(row, dict)]

    async def register_webhooks(self, callback_url: str, *, device_id: str) -> list[str]:
        if not callback_url.startswith("https://"):
            raise ValueError("Android webhook callback URL must use HTTPS")
        existing = await self.list_webhooks()
        registered: list[str] = []
        path = self._path("webhooks", "webhooks")
        for event_type in ANDROID_WEBHOOK_EVENTS:
            webhook_id = android_webhook_id(device_id, event_type)
            if any(
                row.get("id") == webhook_id
                and row.get("event") == event_type
                and row.get("url") == callback_url
                and (
                    self.credentials.api_mode == "LOCAL"
                    or row.get("deviceId") == self.credentials.provider_device_id
                )
                for row in existing
            ):
                registered.append(event_type)
                continue
            payload: dict[str, Any] = {
                "id": webhook_id,
                "url": callback_url,
                "event": event_type,
            }
            if self.credentials.api_mode == "PRIVATE" and self.credentials.provider_device_id:
                payload["deviceId"] = self.credentials.provider_device_id
            await self._request("POST", path, json_body=payload)
            registered.append(event_type)
        return registered

    async def list_devices(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "devices")
        if not response.content:
            return []
        try:
            value = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise AndroidGatewayError(
                "Android gateway returned a malformed device inventory",
                error_code="ANDROID_DEVICE_LIST_INVALID",
                uncertain=False,
                http_status=response.status_code,
            ) from exc
        if isinstance(value, list):
            rows = value
        elif isinstance(value, dict):
            rows = value.get("devices", value.get("items", []))
        else:
            rows = None
        if not isinstance(rows, list) or any(not isinstance(item, dict) for item in rows):
            raise AndroidGatewayError(
                "Android gateway returned an invalid device inventory",
                error_code="ANDROID_DEVICE_LIST_INVALID",
                uncertain=False,
                http_status=response.status_code,
            )
        return rows

    async def health(self) -> bool:
        try:
            # Both Local and Private expose /health under their API base path.
            # For Private this is /3rdparty/v1/health (or /api/3rdparty/v1/health
            # on a self-hosted server without URL rewriting).
            response = await self._request("GET", "health")
            value = self._response_json(response)
            status = str(value.get("status", "")).strip().lower()
            return response.status_code in {200, 204} and (
                not status or status in {"pass", "ok", "healthy", "ready"}
            )
        except (AndroidGatewayError, httpx.HTTPError, ValueError, json.JSONDecodeError):
            return False
            parsed = urlsplit(self.base_url)
            origin = f"{parsed.scheme}://{parsed.netloc}"
            async with httpx.AsyncClient(
                auth=self._auth,
                timeout=httpx.Timeout(self.timeout_seconds),
                follow_redirects=False,
                transport=self.transport,
                trust_env=False,
                verify=self.verify_tls,
            ) as client:
                health_response = await client.get(
                    origin + "/health",
                    headers={"Accept": "application/json"},
                )
                if health_response.is_redirect or health_response.status_code >= 400:
                    return False
                health_data = health_response.json() if health_response.content else {}
                if not isinstance(health_data, dict):
                    return False
                health_status = str(health_data.get("status", "")).strip().lower()
                if health_status and health_status not in {"pass", "ok", "healthy", "ready"}:
                    return False

            devices_response = await self._request("GET", "devices")
            devices_value = devices_response.json() if devices_response.content else []
            if isinstance(devices_value, dict):
                devices = devices_value.get("devices", devices_value.get("items", []))
            else:
                devices = devices_value
            return isinstance(devices, list) and any(
                isinstance(device, dict)
                and device.get("id") == self.credentials.provider_device_id
                for device in devices
            )
        except (AndroidGatewayError, httpx.HTTPError, ValueError, json.JSONDecodeError):
            return False
