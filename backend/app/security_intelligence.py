"""Defensive communication-security controls derived from the supplied document.

This module never performs surveillance, exploitation, interception, credential
collection, hidden recording or evasion. It provides allowlisted detection
labels and safe response recommendations for gateway operators.
"""

from __future__ import annotations

from typing import Any

THREAT_CLASSES: tuple[dict[str, Any], ...] = (
    {"key": "stalkerware", "severity": "critical", "signals": ("accessibility_abuse", "hidden_app", "screen_capture", "keylogging"), "response": "quarantine device, revoke credentials, preserve consented audit evidence"},
    {"key": "zero_click_exploit", "severity": "critical", "signals": ("malformed_media", "unexpected_crash", "untrusted_attachment"), "response": "isolate device, update OS, collect vendor-supported diagnostics"},
    {"key": "ss7_diameter_abuse", "severity": "critical", "signals": ("unexpected_routing_change", "imsi_or_cell_lookup", "duplicate_delivery"), "response": "escalate to carrier, rotate authentication channel, require app-based MFA"},
    {"key": "sim_swap", "severity": "high", "signals": ("sim_changed", "msisdn_reroute", "sudden_loss_of_service"), "response": "freeze high-risk actions and verify subscriber ownership out of band"},
    {"key": "replay_or_rogue_callback", "severity": "high", "signals": ("bad_hmac", "stale_timestamp", "duplicate_event"), "response": "reject request, rate-limit source and record an audit event"},
    {"key": "sdr_or_radio_misuse", "severity": "high", "signals": ("unknown_radio_driver", "unlicensed_transmit", "spectrum_anomaly"), "response": "receive-only mode and require licensed operator approval"},
)


def list_threat_classes() -> list[dict[str, Any]]:
    return [
        {
            "key": item["key"],
            "severity": item["severity"],
            "signals": list(item["signals"]),
            "response": item["response"],
            "defensive_only": True,
        }
        for item in THREAT_CLASSES
    ]


def classify_signals(signals: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
    normalized = {str(signal).strip().lower() for signal in signals if str(signal).strip()}
    matches = []
    for item in THREAT_CLASSES:
        overlap = sorted(normalized.intersection(item["signals"]))
        if overlap:
            matches.append({
                "key": item["key"],
                "severity": item["severity"],
                "matched_signals": overlap,
                "recommended_response": item["response"],
                "defensive_only": True,
            })
    return sorted(matches, key=lambda row: ("critical", "high", "medium", "low").index(row["severity"]))
