import pytest

from app.virtual_phone import (
    CallState,
    VirtualPhoneError,
    create_proxy_session,
    generate_candidate_batch,
    generate_reverse_alias,
    issue_outbound_identity,
    resolve_proxy_callback,
    transition_call,
    vanity_score,
)


def test_vanity_scoring_and_seeded_generator_are_deterministic():
    assert vanity_score("+48111111111") == 100
    first = generate_candidate_batch("+48", 3, seed=7)
    second = generate_candidate_batch("+48", 3, seed=7)
    assert [item.e164 for item in first] == [item.e164 for item in second]
    assert all(item.status == "CANDIDATE_UNVERIFIED" for item in first)


def test_outbound_identity_requires_owned_verified_cli_and_rejects_dno():
    with pytest.raises(VirtualPhoneError):
        issue_outbound_identity(cli="+48123456789", owner_id="tenant-a", verified_owner_id=None, dno=False)
    with pytest.raises(VirtualPhoneError):
        issue_outbound_identity(cli="+48123456789", owner_id="tenant-a", verified_owner_id="tenant-a", dno=True)
    identity = issue_outbound_identity(
        cli="+48123456789", owner_id="tenant-a", verified_owner_id="tenant-a", dno=False
    )
    assert identity.attestation == "A"
    assert "+48123456789" in identity.identity_header


def test_proxy_callback_is_routed_only_while_active():
    session = create_proxy_session(
        caller_uri="sip:agent1001@example.invalid",
        callee_e164="+48123456789",
        virtual_proxy_did="+48987654321",
        owner_id="tenant-a",
        ttl_seconds=60,
    )
    result = resolve_proxy_callback(session, target_e164="+48123456789")
    assert result["routed"] is True
    with pytest.raises(VirtualPhoneError):
        resolve_proxy_callback(session, target_e164="+48123456789", now=session.expires_at + 1)


def test_reverse_alias_and_call_state_machine():
    alias = generate_reverse_alias(
        owner_id="tenant-a",
        contact_email="contact@example.com",
        secret=b"x" * 32,
    )
    assert alias.startswith("ra+") and alias.endswith("@relay.invalid")
    assert transition_call(CallState.IDLE, "dial") == CallState.DIALING
    assert transition_call(CallState.DIALING, "ring") == CallState.RINGING
    assert transition_call(CallState.RINGING, "answer") == CallState.ACTIVE
    assert transition_call(CallState.ACTIVE, "disconnect") == CallState.DISCONNECTED
