"""Safe integration registry for material supplied with the SMS Gateway project."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class SourcePolicy(StrEnum):
    TEST_ONLY = "TEST_ONLY"
    EXTERNAL_PROVIDER = "EXTERNAL_PROVIDER"
    FRONTEND_ONLY = "FRONTEND_ONLY"
    TOOLING_ONLY = "TOOLING_ONLY"


@dataclass(frozen=True)
class SourceIntegration:
    key: str
    artifact: str
    policy: SourcePolicy
    capabilities: tuple[str, ...]
    runtime_enabled: bool
    notes: str


_SOURCES = (
    SourceIntegration(
        "TWILIO_LOCAL_EMULATOR",
        "twilio-chatgpt-installable-plugin-v1.0.1.zip",
        SourcePolicy.TEST_ONLY,
        ("messaging", "verify", "voice", "webhooks"),
        False,
        "The supplied ZIP is skill documentation, not an emulator binary. Use only a local emulator endpoint.",
    ),
    SourceIntegration(
        "ONLINE_SIM_BOT",
        "OnlineSimBot-main.zip",
        SourcePolicy.EXTERNAL_PROVIDER,
        ("virtual_numbers", "inbox_polling"),
        False,
        "External virtual-number client; no token, scraping path or public OTP number is admitted to production.",
    ),
    SourceIntegration(
        "SMS_MAN_VIRTUAL_NUMBERS",
        "sms-man-virtual-numbers-main.zip",
        SourcePolicy.EXTERNAL_PROVIDER,
        ("activation_load_test",),
        False,
        "Activation/load-test material only; external account, billing, KYC, terms and rate limits are unverified.",
    ),
    SourceIntegration(
        "ION_PHONE_INPUT",
        "ion-intl-tel-input-master.zip",
        SourcePolicy.FRONTEND_ONLY,
        ("e164_input", "country_selection"),
        False,
        "UI dependency source; backend remains authoritative for E.164 validation.",
    ),
    SourceIntegration(
        "DCACHE",
        "dcache-master.zip",
        SourcePolicy.TOOLING_ONLY,
        ("storage_reference",),
        False,
        "Storage-system reference; not copied into the SMS runtime.",
    ),
    SourceIntegration(
        "LITHO",
        "litho-master.zip",
        SourcePolicy.TOOLING_ONLY,
        ("android_ui_reference",),
        False,
        "Android UI reference; no SMS transport capability.",
    ),
    SourceIntegration(
        "NEWPIPE",
        "NewPipe-dev.zip",
        SourcePolicy.TOOLING_ONLY,
        ("android_networking_reference",),
        False,
        "Unrelated media application; not a gateway dependency.",
    ),
    SourceIntegration(
        "OPENR",
        "openr-main.zip",
        SourcePolicy.TOOLING_ONLY,
        ("networking_reference",),
        False,
        "Network-control reference; no privileged runtime code is imported automatically.",
    ),
    SourceIntegration(
        "OPEN_IOV",
        "open-iov-master.zip",
        SourcePolicy.TOOLING_ONLY,
        ("virtual_io_reference",),
        False,
        "Virtual-I/O reference; integration requires a separate kernel/driver project.",
    ),
    SourceIntegration(
        "ASTRYX",
        "astryx-main.zip",
        SourcePolicy.TOOLING_ONLY,
        ("developer_tooling_reference",),
        False,
        "Developer-tooling source; no provider credentials or runtime entry point is imported.",
    ),
)


    SourceIntegration(
        "SERVER_ULTRA_RUNTIME",
        "Server-main.zip",
        SourcePolicy.TOOLING_ONLY,
        ("oci_runtime", "storage", "scheduler", "control_plane"),
        False,
        "Server Ultra is an infrastructure reference; only compatible contracts are integrated.",
    ),
    SourceIntegration(
        "TELEGRAM_ANDROID_CLIENT",
        "Telegram-master.zip",
        SourcePolicy.FRONTEND_ONLY,
        ("android_messaging_client",),
        False,
        "Telegram client source is not an SMS carrier or a backend provider.",
    ),
    SourceIntegration(
        "WHATSUP_CLIENT",
        "whatsup-main.zip",
        SourcePolicy.FRONTEND_ONLY,
        ("phone_auth_ui", "realtime_chat", "voice_video"),
        False,
        "WhatsUp is a Flutter/Firebase client; Firebase credentials are never imported.",
    ),
    SourceIntegration(
        "AI_NETWORK_SIMULATION",
        "ai_simulation-main.zip",
        SourcePolicy.TOOLING_ONLY,
        ("packet_simulation", "fabric_benchmark"),
        False,
        "PackSim-style fabric simulation is test tooling, not production network traffic.",
    ),
    SourceIntegration(
        "WANGLE_NETWORKING",
        "wangle-main.zip",
        SourcePolicy.TOOLING_ONLY,
        ("async_cpp_protocols", "client_server_abstractions"),
        False,
        "Wangle is a C++ networking reference; it is not copied into the Python gateway.",
    ),
class SourceIntegrationError(ValueError):
    pass


class SourceIntegrationRegistry:
    def __init__(self) -> None:
        self._sources = {source.key: source for source in _SOURCES}

    def all(self) -> tuple[SourceIntegration, ...]:
        return tuple(self._sources.values())

    def get(self, key: str) -> SourceIntegration:
        try:
            return self._sources[key.upper()]
        except KeyError as exc:
            raise SourceIntegrationError(f"Unknown source integration: {key}") from exc

    def assert_runtime_allowed(self, key: str, *, test_mode: bool = False) -> SourceIntegration:
        source = self.get(key)
        if source.policy is SourcePolicy.TEST_ONLY and not test_mode:
            raise SourceIntegrationError(f"{source.key} requires test_mode=true")
        if source.policy in {SourcePolicy.EXTERNAL_PROVIDER, SourcePolicy.FRONTEND_ONLY, SourcePolicy.TOOLING_ONLY}:
            raise SourceIntegrationError(f"{source.key} is not a production SMS runtime")
        return source


source_integration_registry = SourceIntegrationRegistry()
