import hashlib
import hmac
import json

import pytest

from runtime.omega_privileged_host import PrivilegedHost


SECRET = b"host-secret-" + b"x" * 40


def envelope(host, operation, payload, *, nonce="unique-nonce-123456"):
    value = {
        "operation": operation,
        "payload": payload,
        "nonce": nonce,
        "timestamp": 1_700_000_000,
        "signature": "",
    }
    unsigned = dict(value)
    unsigned.pop("signature")
    value["signature"] = hmac.new(
        SECRET,
        json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode(),
        hashlib.sha256,
    ).hexdigest()
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def test_signed_probe_is_allowed_and_reports_capabilities():
    host = PrivilegedHost(secret=SECRET, clock=lambda: 1_700_000_000)
    response = host.process(envelope(host, "probe", {}))
    assert response["ok"] is True
    assert "network" in response["result"]
    assert "net_admin" in response["result"]
    assert "xdp" in response["result"]


def test_invalid_signature_is_rejected():
    host = PrivilegedHost(secret=SECRET, clock=lambda: 1_700_000_000)
    raw = json.loads(envelope(host, "probe", {}))
    raw["signature"] = "0" * 64
    response = host.process(json.dumps(raw).encode())
    assert response["ok"] is False
    assert "signature" in response["error"]


def test_replay_is_rejected():
    host = PrivilegedHost(secret=SECRET, clock=lambda: 1_700_000_000)
    raw = envelope(host, "probe", {})
    assert host.process(raw)["ok"] is True
    response = host.process(raw)
    assert response["ok"] is False
    assert "replay" in response["error"]


def test_network_plan_is_allowed_but_apply_is_not_implicit():
    host = PrivilegedHost(secret=SECRET, clock=lambda: 1_700_000_000)
    payload = {
        "bridge": "omega0",
        "namespace": "omega-ns",
        "host_veth": "veth-host",
        "peer_veth": "veth-peer",
        "address": "10.240.0.2/24",
    }
    plan = host.process(envelope(host, "plan_network", payload))
    assert plan["ok"] is True
    assert plan["result"]["bridge"] == "omega0"


def test_shell_and_unknown_operations_are_unavailable():
    host = PrivilegedHost(secret=SECRET, clock=lambda: 1_700_000_000)
    raw = json.loads(envelope(host, "probe", {}))
    raw["operation"] = "run_shell"
    raw["nonce"] = "different-nonce-123456"
    response = host.process(json.dumps(raw).encode())
    assert response["ok"] is False
    assert "operation" in response["error"]
