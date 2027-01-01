import pytest

from runtime.omega_kernel_driver import KernelDriverContract, probe_kernel_driver
from runtime.omega_sdr import SdrMode, SyntheticSdr, probe_sdr


def test_synthetic_sdr_is_deterministic_and_receive_only():
    source = SyntheticSdr()
    first = source.observe(center_frequency_hz=433_920_000, sample_rate_hz=2_000_000, sample_count=64)
    second = source.observe(center_frequency_hz=433_920_000, sample_rate_hz=2_000_000, sample_count=64)
    assert first == second
    assert first.as_metadata()["receive_only"] is True
    assert first.as_metadata()["synthetic"] is True


def test_sdr_bounds_are_enforced():
    with pytest.raises(ValueError):
        SyntheticSdr().observe(center_frequency_hz=1, sample_rate_hz=1, sample_count=1)


def test_sdr_probe_never_enables_transmit():
    capabilities = probe_sdr(dev_root="/path/that/does/not/exist")
    assert capabilities.transmit_enabled is False
    assert capabilities.mode is SdrMode.DRIVER_REQUIRED


def test_kernel_driver_contract_is_explicit_and_non_executing():
    status = probe_kernel_driver("lo")
    plan = KernelDriverContract("lo").plan_xdp()
    assert plan["operation"] == "attach-xdp"
    assert plan["receive_only"] is True
    assert plan["can_apply"] is status.can_attach_xdp
