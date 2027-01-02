"""Konfiguracja PL Telco Gateway.

Wartości domyślne są przeznaczone wyłącznie do lokalnego developmentu.
Środowisko produkcyjne wymaga jawnego ustawienia sekretów i URL-i usług.
"""
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def reveal_secret(value: SecretStr | str) -> str:
    """Odczytuje sekret bezpiecznie, zachowując kompatybilność testowych override'ów."""
    if isinstance(value, SecretStr):
        return value.get_secret_value()
    if isinstance(value, str):
        return value
    raise TypeError("Secret setting must be SecretStr or str")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        validate_default=True,
    )

    app_env: Literal["development", "test", "production"] = "development"

    # Core services. SQLAlchemy async engine requires the asyncpg dialect.
    database_url: str = "postgresql+asyncpg://gateway:dev-gateway-password@localhost:5432/gateway"
    redis_url: str = "redis://localhost:6379/0"
    rabbitmq_url: str = "amqp://guest:guest@localhost:5672/"

    # API and callback authentication.
    api_key: SecretStr = SecretStr("local-dev-api-key-change-before-production")
    internal_callback_secret: SecretStr = SecretStr("local-dev-callback-secret-change-before-production")
    default_tenant_id: str = "00000000-0000-4000-8000-000000000001"

    # Jasmin SMS gateway.
    jasmin_mode: Literal["simulator", "http"] = "simulator"
    jasmin_http_url: str = "http://localhost:1401"
    jasmin_username: str = "gateway"
    jasmin_password: SecretStr = SecretStr("")
    jasmin_source_addr: str = "PL-GW"
    jasmin_dlr_url: str = "http://localhost:8000/internal/jasmin/native-dlr"
    jasmin_dlr_token: SecretStr = SecretStr("local-dev-jasmin-dlr-token-change-before-production")
    jasmin_mo_token: SecretStr = SecretStr("local-dev-jasmin-mo-token-change-before-production")

    # FreeSWITCH / SIP.
    freeswitch_mode: Literal["simulator", "esl"] = "simulator"
    freeswitch_host: str = "localhost"
    freeswitch_port: int = Field(default=8021, ge=1, le=65535)
    freeswitch_password: SecretStr = SecretStr("")
    sip_jwt_secret: SecretStr = SecretStr("local-dev-sip-secret-change-before-production")
    sip_wss_url: str = "wss://localhost:7443"
    sip_domain: str = "localhost"
    sip_allowed_agent_extensions: str = "agent1001"
    sip_allowed_trunks: str = "pl_carrier"
    sip_allowed_origin: str = ""
    pl_sip_realm: str = ""
    pl_sip_proxy: str = ""
    pl_sip_username: str = ""
    pl_sip_password: SecretStr = SecretStr("")
    pl_sip_transport: Literal["udp", "tcp", "tls"] = "tls"
    pl_sip_register: bool = True
    public_ip: str = ""

    # Coturn REST credentials.
    turn_host: str = "localhost"
    turn_port: int = Field(default=3478, ge=1, le=65535)
    turn_tls_port: int = Field(default=5349, ge=1, le=65535)
    turn_shared_secret: SecretStr = SecretStr("local-dev-turn-secret-change-before-production")
    turn_ttl_seconds: int = Field(default=3600, ge=300, le=86400)
    turn_urls: str = ""

    # Android SIM gateway. Local mode talks directly to private device IPs.
    android_gateway_allowed_cidrs: str = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
    android_gateway_private_allowed_hosts: str = ""
    android_gateway_ca_bundle: str = ""
    android_gateway_webhook_base_url: str = ""
    android_gateway_credentials_encryption_key: SecretStr = SecretStr("")
    android_gateway_webhook_max_age_seconds: int = Field(default=300, ge=30, le=900)
    android_gateway_health_interval_seconds: int = Field(default=45, ge=10, le=600)
    android_gateway_http_timeout_seconds: float = Field(default=8.0, gt=0, le=30)

    # AI provider credentials and local GGUF storage. Provider keys are never
    # accepted from Vite or persisted without authenticated encryption.
    ai_credentials_encryption_key: SecretStr = SecretStr("")
    ai_model_storage_root: str = "/var/lib/sms-gateway/models"
    ai_model_max_bytes: int = Field(default=20_000_000_000, ge=1_000_000, le=100_000_000_000)

    # Optional signed privileged host adapter. Disabled by default; the backend remains unprivileged.
    omega_runtime_enabled: bool = False
    omega_privileged_socket: str = "/run/omega/sms-gateway.sock"
    omega_host_secret_file: str = "/etc/omega/sms-gateway.host.secret"
    omega_capability_token_file: str = ""
    omega_runtime_timeout_seconds: float = Field(default=5.0, gt=0, le=30)

    # SMS controls and DLR policy.
    allowed_country_prefixes: str = "+48"
    blocked_prefixes: str = "+4870,+4880"
    max_sms_per_recipient_hour: int = Field(default=5, ge=1, le=10000)
    max_sms_per_ip_minute: int = Field(default=60, ge=1, le=100000)
    daily_spend_cap_pln: float = Field(default=500.0, gt=0, le=10000000)
    estimated_sms_unit_cost_pln: float = Field(default=0.11, ge=0, le=10000)
    dlr_quarantine_threshold_pct: float = Field(default=85.0, ge=0, le=100)
    dlr_expiry_hours: int = Field(default=48, ge=1, le=720)

    # Existing backend compatibility.
    sms_monthly_budget: int = Field(default=10000, ge=1)
    sms_cost_micropln: int = Field(default=150000, ge=0)
    sms_rate_limit: int = Field(default=30, ge=1)
    sms_rate_window_seconds: int = Field(default=60, ge=1)
    log_level: str = "INFO"

    @field_validator("default_tenant_id")
    @classmethod
    def validate_tenant_id(cls, value: str) -> str:
        try:
            return str(UUID(value))
        except (ValueError, TypeError) as exc:
            raise ValueError("DEFAULT_TENANT_ID must be a valid UUID") from exc

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme != "postgresql+asyncpg":
            raise ValueError("DATABASE_URL must use the postgresql+asyncpg dialect required by the async engine")
        if not parsed.hostname or not parsed.path.strip("/"):
            raise ValueError("DATABASE_URL must include a host and database name")
        return value

    @field_validator("rabbitmq_url")
    @classmethod
    def validate_rabbitmq_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"amqp", "amqps"} or not parsed.hostname:
            raise ValueError("RABBITMQ_URL must be a valid amqp:// or amqps:// URL")
        if parsed.scheme == "amqps" and parsed.port == 5672:
            raise ValueError("RABBITMQ_URL must not use the plaintext AMQP port with TLS")
        return value

    @field_validator("redis_url")
    @classmethod
    def validate_redis_url(cls, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
            raise ValueError("REDIS_URL must be a valid redis:// or rediss:// URL")
        return value

    @field_validator("jasmin_http_url", "jasmin_dlr_url", "sip_wss_url")
    @classmethod
    def validate_service_urls(cls, value: str) -> str:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.hostname:
            raise ValueError("Service URL must be an absolute URL")
        if parsed.username or parsed.password:
            raise ValueError("Credentials must not be embedded in service URLs")
        return value

    @field_validator("sip_domain", "pl_sip_realm", "pl_sip_proxy")
    @classmethod
    def validate_sip_hostnames(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return value
        if len(value) > 253 or any(
            not label
            or len(label) > 63
            or not __import__("re").fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?", label)
            for label in value.rstrip(".").split(".")
        ):
            raise ValueError("SIP domain/realm/proxy must be a valid DNS hostname or IP literal")
        return value

    @field_validator("sip_allowed_origin")
    @classmethod
    def validate_sip_allowed_origin(cls, value: str) -> str:
        if not value:
            return value
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("SIP_ALLOWED_ORIGIN must be an HTTPS origin without path, credentials or query")
        return value.rstrip("/")

    @field_validator("public_ip")
    @classmethod
    def validate_public_ip(cls, value: str) -> str:
        value = value.strip()
        if value:
            import ipaddress
            try:
                parsed = ipaddress.ip_address(value)
            except ValueError as exc:
                raise ValueError("PUBLIC_IP must be a literal IPv4 or IPv6 address") from exc
            if not parsed.is_global:
                raise ValueError("PUBLIC_IP must be globally routable")
        return value

    @field_validator("android_gateway_private_allowed_hosts")
    @classmethod
    def validate_android_gateway_private_allowed_hosts(cls, value: str) -> str:
        import re
        hosts = [item.strip().lower() for item in value.split(",") if item.strip()]
        for host in hosts:
            if len(host) > 253 or not re.fullmatch(
                r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",
                host,
            ):
                raise ValueError("ANDROID_GATEWAY_PRIVATE_ALLOWED_HOSTS contains an invalid hostname")
        return ",".join(hosts)

    @field_validator("android_gateway_webhook_base_url")
    @classmethod
    def validate_android_webhook_base_url(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if not value:
            return value
        parsed = urlsplit(value)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("ANDROID_GATEWAY_WEBHOOK_BASE_URL must be an HTTPS URL without credentials, query or fragment")
        return value

    @field_validator("android_gateway_allowed_cidrs")
    @classmethod
    def validate_android_gateway_allowed_cidrs(cls, value: str) -> str:
        import ipaddress
        items = [item.strip() for item in value.split(",") if item.strip()]
        if not items:
            raise ValueError("ANDROID_GATEWAY_ALLOWED_CIDRS must not be empty")
        for item in items:
            try:
                network = ipaddress.ip_network(item, strict=False)
            except ValueError as exc:
                raise ValueError("ANDROID_GATEWAY_ALLOWED_CIDRS contains an invalid CIDR") from exc
            if network.is_global:
                raise ValueError("Android gateway CIDRs must be private or loopback; public ranges are forbidden")
        return ",".join(items)

    @field_validator("turn_urls")
    @classmethod
    def validate_turn_urls(cls, value: str) -> str:
        urls = [item.strip() for item in value.split(",") if item.strip()]
        for item in urls:
            parsed = urlsplit(item)
            if parsed.scheme not in {"stun", "stuns", "turn", "turns"} or not parsed.hostname:
                raise ValueError("TURN_URLS contains an invalid STUN/TURN URI")
            if parsed.username or parsed.password:
                raise ValueError("TURN credentials must be issued per session, not embedded in URLs")
        return value

    @property
    def allowed_prefixes_list(self) -> list[str]:
        return [item.strip() for item in self.allowed_country_prefixes.split(",") if item.strip()]

    @property
    def blocked_prefixes_list(self) -> list[str]:
        return [item.strip() for item in self.blocked_prefixes.split(",") if item.strip()]

    @property
    def sip_allowed_agent_extensions_list(self) -> list[str]:
        return [item.strip() for item in self.sip_allowed_agent_extensions.split(",") if item.strip()]

    @property
    def sip_allowed_trunks_list(self) -> list[str]:
        return [item.strip() for item in self.sip_allowed_trunks.split(",") if item.strip()]

    @property
    def turn_urls_list(self) -> list[str]:
        if self.turn_urls:
            return [item.strip() for item in self.turn_urls.split(",") if item.strip()]
        return [
            f"turn:{self.turn_host}:{self.turn_port}?transport=udp",
            f"turns:{self.turn_host}:{self.turn_tls_port}?transport=tcp",
        ]

    @model_validator(mode="after")
    def validate_production_configuration(self):
        if self.app_env != "production":
            return self

        required_secrets = {
            "API_KEY": self.api_key,
            "INTERNAL_CALLBACK_SECRET": self.internal_callback_secret,
            "SIP_JWT_SECRET": self.sip_jwt_secret,
            "TURN_SHARED_SECRET": self.turn_shared_secret,
            "JASMIN_DLR_TOKEN": self.jasmin_dlr_token,
            "JASMIN_MO_TOKEN": self.jasmin_mo_token,
        }
        weak_markers = ("local-dev-", "change-before-production", "change-me", "changeme")
        for name, secret in required_secrets.items():
            value = reveal_secret(secret)
            if len(value) < 32 or any(marker in value.lower() for marker in weak_markers):
                raise ValueError(f"{name} must be a unique production secret of at least 32 characters")

        rabbit = urlsplit(self.rabbitmq_url)
        rabbit_password = rabbit.password or ""
        if (
            not rabbit.username
            or rabbit.username.lower() == "guest"
            or len(rabbit_password) < 32
            or any(marker in rabbit_password.lower() for marker in weak_markers)
        ):
            raise ValueError(
                "RABBITMQ_URL must use a non-guest username and a unique password of at least 32 characters in production"
            )

        if self.jasmin_mode == "http" and len(reveal_secret(self.jasmin_password)) < 16:
            raise ValueError("JASMIN_PASSWORD must contain at least 16 characters in HTTP mode")
        if self.freeswitch_mode == "esl" and len(reveal_secret(self.freeswitch_password)) < 16:
            raise ValueError("FREESWITCH_PASSWORD must contain at least 16 characters in ESL mode")

        jasmin_http = urlsplit(self.jasmin_http_url)
        if jasmin_http.scheme != "https" and not (
            jasmin_http.scheme == "http" and jasmin_http.hostname == "jasmin" and jasmin_http.port == 1401
        ):
            raise ValueError("JASMIN_HTTP_URL must use HTTPS, or private Compose http://jasmin:1401")
        dlr_url = urlsplit(self.jasmin_dlr_url)
        if dlr_url.scheme != "https" and not (
            dlr_url.scheme == "http" and dlr_url.hostname == "backend" and dlr_url.port == 8000
            and dlr_url.path == "/internal/jasmin/native-dlr"
        ):
            raise ValueError("JASMIN_DLR_URL must use HTTPS, or private Compose http://backend:8000/internal/jasmin/native-dlr")
        wss = urlsplit(self.sip_wss_url)
        if wss.scheme != "wss" or not wss.hostname:
            raise ValueError("SIP_WSS_URL must use wss:// in production")
        if wss.hostname.lower() != self.sip_domain.lower():
            raise ValueError("SIP_WSS_URL hostname must match SIP_DOMAIN")

        if self.freeswitch_mode == "esl" and self.freeswitch_host in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("FREESWITCH_HOST must point to the configured ESL service in production")
        if self.freeswitch_mode == "esl" and self.sip_domain == "localhost":
            raise ValueError("SIP_DOMAIN must be configured for click-to-call in production")
        if self.freeswitch_mode == "esl":
            if not self.pl_sip_realm or not self.pl_sip_proxy or not self.pl_sip_username:
                raise ValueError("PL_SIP_REALM, PL_SIP_PROXY and PL_SIP_USERNAME are required for production ESL mode")
            if len(reveal_secret(self.pl_sip_password)) < 16:
                raise ValueError("PL_SIP_PASSWORD must contain at least 16 characters for production ESL mode")
            if not self.sip_allowed_origin:
                raise ValueError("SIP_ALLOWED_ORIGIN must be configured for production WSS")
            if not self.public_ip:
                raise ValueError("PUBLIC_IP must be a globally routable IP for production voice")
        if self.freeswitch_mode == "esl" and not self.sip_allowed_agent_extensions_list:
            raise ValueError("SIP_ALLOWED_AGENT_EXTENSIONS must contain at least one authorized extension")
        if self.freeswitch_mode == "esl" and not self.sip_allowed_trunks_list:
            raise ValueError("SIP_ALLOWED_TRUNKS must contain at least one authorized trunk")
        if self.turn_host in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("TURN_HOST must be a publicly reachable DNS name or IP in production")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
