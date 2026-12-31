import pytest

from runtime.omega_capabilities import (
    CapabilityAuthority,
    CapabilityError,
    OMEGA_CAP_NET_ADMIN,
)


SECRET = b"capability-secret-" + b"x" * 40


def test_capability_is_scoped_and_expires():
    now = [1_700_000_000]
    authority = CapabilityAuthority(SECRET, clock=lambda: now[0])
    token = authority.issue(
        subject="executor-1",
        scopes=(OMEGA_CAP_NET_ADMIN,),
        resource="network",
        ttl_seconds=30,
    )
    claims = authority.verify(
        token,
        required_scope=OMEGA_CAP_NET_ADMIN,
        resource="network",
    )
    assert claims.subject == "executor-1"
    now[0] += 31
    with pytest.raises(CapabilityError, match="expired"):
        authority.verify(token, required_scope=OMEGA_CAP_NET_ADMIN, resource="network")


def test_capability_rejects_resource_and_scope_confusion():
    authority = CapabilityAuthority(SECRET, clock=lambda: 1_700_000_000)
    token = authority.issue(
        subject="executor-1",
        scopes=(OMEGA_CAP_NET_ADMIN,),
        resource="network",
    )
    with pytest.raises(CapabilityError, match="resource"):
        authority.verify(token, required_scope=OMEGA_CAP_NET_ADMIN, resource="cgroup")
    with pytest.raises(CapabilityError, match="insufficient"):
        authority.verify(token, required_scope="omega.cgroup.admin", resource="network")


def test_revocation_is_immediate():
    authority = CapabilityAuthority(SECRET, clock=lambda: 1_700_000_000)
    token = authority.issue(
        subject="executor-1",
        scopes=(OMEGA_CAP_NET_ADMIN,),
        resource="network",
    )
    authority.revoke(token)
    with pytest.raises(CapabilityError, match="revoked"):
        authority.verify(token, required_scope=OMEGA_CAP_NET_ADMIN, resource="network")
