import pytest

from runtime.omega_kernel_network import KernelNetworkBackend, KernelNetworkError, detect_kernel_network


def test_kernel_network_plan_is_argv_only():
    plan = KernelNetworkBackend().plan(
        bridge="omega0",
        namespace="omega-ns",
        host_veth="veth-host",
        peer_veth="veth-peer",
        address="10.240.0.2/24",
    )
    assert all(isinstance(command, tuple) for command in plan.commands)
    assert all("sh" not in command and "bash" not in command for command in plan.commands)
    assert plan.commands[0][1:4] == ("link", "add", "omega0")


def test_kernel_network_rejects_invalid_identifiers():
    with pytest.raises(KernelNetworkError):
        KernelNetworkBackend().plan(
            bridge="omega;rm",
            namespace="ns",
            host_veth="host",
            peer_veth="peer",
            address="10.0.0.2/24",
        )


def test_kernel_network_capability_is_observation_not_assumption():
    capabilities = detect_kernel_network()
    assert capabilities.can_apply == (
        capabilities.linux and capabilities.root and capabilities.iproute2 is not None
    )
