"""Rejestr standardów komunikacyjnych i bezpiecznych profili dla SMS Gateway.

Dokument komunikacyjny opisuje wiele warstw (radio, optyka, IP, komórkowa,
IoT, satelitarna i agentowa). Gateway nie udaje sterownika sprzętowego:
profile bez lokalnego drivera są jawnie oznaczone jako catalog-only. Każdy
profil ma status, wymagania i granice bezpieczeństwa.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class IntegrationMode(StrEnum):
    ACTIVE = "active"
    SIMULATOR = "simulator"
    CATALOG_ONLY = "catalog-only"


@dataclass(frozen=True)
class CommunicationProfile:
    key: str
    family: str
    standards: tuple[str, ...]
    mode: IntegrationMode
    purpose: str
    required_components: tuple[str, ...] = ()
    safety_boundary: str = "Transportuje wyłącznie jawnie zainicjowane dane użytkownika."


# Complete application-facing inventory of communication families from the PDF.
# Hardware and carrier access remain explicit instead of being silently faked.
PROFILES: tuple[CommunicationProfile, ...] = (
    CommunicationProfile("sms-smpp", "cellular", ("GSM", "GPRS", "EDGE", "UMTS", "LTE", "5G NR", "SMS", "SMPP"), IntegrationMode.ACTIVE, "MT/MO SMS and DLR through Jasmin/SMPP.", ("jasmin", "rabbitmq", "postgresql")),
    CommunicationProfile("android-sim", "cellular", ("MSISDN", "Android SIM Gateway", "2G/3G/4G/5G"), IntegrationMode.ACTIVE, "Explicit SMS send/receive through registered Android devices.", ("android_gateway", "device_registry")),
    CommunicationProfile("sip-voice", "ip-voice", ("SIP", "RTP", "WebRTC", "TURN", "Kamailio", "FreeSWITCH"), IntegrationMode.SIMULATOR, "Click-to-call and media signalling; carrier media requires verified deployment.", ("freeswitch", "kamailio", "coturn")),
    CommunicationProfile("webhooks", "application", ("HTTP", "HTTPS", "JSON", "HMAC"), IntegrationMode.ACTIVE, "Signed inbound/outbound delivery events.", ("hmac", "replay_window")),
    CommunicationProfile("agent-messaging", "application", ("JSON", "JSON-RPC", "MCP", "Zenoh", "MQTT", "AMQP"), IntegrationMode.ACTIVE, "Auditable service-to-service messages; no arbitrary command execution.", ("rabbitmq", "schema_validation")),
    CommunicationProfile("rss", "application", ("RSS", "XML", "HTTPS"), IntegrationMode.CATALOG_ONLY, "Feed ingestion can be added as a read-only source.", ("feed_allowlist",)),
    CommunicationProfile("bluetooth", "wpan", ("Bluetooth Classic", "BLE 4.x-5.x", "LE Audio", "ANT+"), IntegrationMode.CATALOG_ONLY, "Device discovery/data profile; no radio driver in the server.", ("native_device_driver",)),
    CommunicationProfile("near-field", "wpan", ("NFC", "RFID", "MST"), IntegrationMode.CATALOG_ONLY, "Short-range pairing or token exchange.", ("native_device_driver",)),
    CommunicationProfile("uwb", "wpan", ("UWB", "IEEE 802.15.4z"), IntegrationMode.CATALOG_ONLY, "Ranging and proximity metadata.", ("native_device_driver",)),
    CommunicationProfile("wifi", "wlan", ("802.11b/g/n/ac/ax/be", "Wi-Fi Direct", "Wi-Fi Aware", "WiGig", "Wi-Fi HaLow"), IntegrationMode.CATALOG_ONLY, "Local IP connectivity is supplied by the host network.", ("host_network",)),
    CommunicationProfile("iot-lpwan", "iot", ("NB-IoT", "LTE-M", "LoRaWAN", "Sigfox", "MIOTY", "RPMA"), IntegrationMode.CATALOG_ONLY, "Sensor uplink through a separately approved gateway.", ("iot_gateway",)),
    CommunicationProfile("mesh-home", "iot", ("Zigbee", "Z-Wave", "Thread", "Matter", "6LoWPAN", "WirelessHART", "ISA100.11a", "EnOcean"), IntegrationMode.CATALOG_ONLY, "Home/industrial mesh metadata via an approved bridge.", ("mesh_bridge",)),
    CommunicationProfile("optical", "optical", ("IrDA", "IrDA SIR/MIR/FIR/VFIR/UFIR", "IrSimple", "CIR", "RC-5", "RC-6", "NEC", "Sony SIRC", "JVC", "Samsung IR", "VLC", "Li-Fi", "OCC", "FSO", "FTTH", "GPON", "EPON"), IntegrationMode.CATALOG_ONLY, "Optical communication capability inventory.", ("optical_driver",)),
    CommunicationProfile("wired-bus", "wired", ("Ethernet", "USB", "Thunderbolt", "FireWire", "eSATA", "CAN", "LIN", "FlexRay", "EtherCAT", "BACnet", "Modbus", "PLC"), IntegrationMode.CATALOG_ONLY, "Host/device bus integration through an explicit driver.", ("device_driver",)),
    CommunicationProfile("satellite", "satellite", ("GPS", "GLONASS", "Galileo", "BeiDou", "QZSS", "NavIC", "SBAS", "LEO", "GEO", "NTN"), IntegrationMode.CATALOG_ONLY, "Position or satellite-message metadata from an authorized provider.", ("satellite_provider",)),
    CommunicationProfile("radio-sdr", "radio", ("AM/FM", "DAB", "TETRA", "CB", "PMR", "SDR"), IntegrationMode.CATALOG_ONLY, "Receive-only spectrum metadata unless a licensed transmitter is provisioned.", ("licensed_radio_driver",)),
    CommunicationProfile("legacy-irda", "legacy", ("IrDA", "IrCOMM", "IrOBEX", "IrLAN", "IrNet", "IrFM"), IntegrationMode.CATALOG_ONLY, "Historical interoperability inventory.", ("legacy_driver",)),
)


def list_profiles(*, mode: IntegrationMode | None = None, family: str | None = None) -> list[dict[str, Any]]:
    """Return a stable, JSON-safe profile inventory for the API and UI."""
    rows = []
    for profile in PROFILES:
        if mode is not None and profile.mode != mode:
            continue
        if family is not None and profile.family != family:
            continue
        rows.append({
            "key": profile.key,
            "family": profile.family,
            "standards": list(profile.standards),
            "mode": profile.mode.value,
            "purpose": profile.purpose,
            "required_components": list(profile.required_components),
            "safety_boundary": profile.safety_boundary,
        })
    return rows


def get_profile(key: str) -> dict[str, Any]:
    normalized = key.strip().lower()
    for profile in PROFILES:
        if profile.key == normalized:
            return list_profiles()[[p["key"] for p in list_profiles()].index(normalized)]
    raise KeyError(normalized)


def validate_profile_request(key: str, *, payload_kind: str) -> dict[str, Any]:
    """Validate an explicit application intent without opening a device channel."""
    profile = get_profile(key)
    allowed_payloads = {"sms", "dlr", "mo", "voice_signal", "webhook", "metadata"}
    if payload_kind not in allowed_payloads:
        raise ValueError(f"Unsupported payload kind: {payload_kind}")
    if profile["mode"] == IntegrationMode.CATALOG_ONLY.value:
        raise ValueError(f"Profile {key!r} is catalog-only and requires an approved native driver")
    return {"profile": profile["key"], "payload_kind": payload_kind, "accepted": True}
