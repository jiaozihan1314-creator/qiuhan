"""Tests for localhost-only SSH tunnel command construction."""

from __future__ import annotations

import pytest

from termux_cf_adb.errors import TunnelError
from termux_cf_adb.tunnel import (
    build_forward_spec,
    build_ssh_tunnel_command,
    command_binds_localhost_only,
    start_tunnel,
    validate_bind_address,
    validate_device_ip,
    validate_local_port,
)


def test_build_ssh_tunnel_command_binds_localhost() -> None:
    command = build_ssh_tunnel_command(
        host_alias="termux-phone",
        local_port=5555,
        device_ip="192.168.1.100",
        device_port=37000,
    )
    assert command[:2] == ["ssh", "-N"]
    assert "GatewayPorts=no" in command
    assert "ExitOnForwardFailure=yes" in command
    assert command[command.index("-L") + 1] == "127.0.0.1:5555:192.168.1.100:37000"
    assert command[-1] == "termux-phone"
    assert command_binds_localhost_only(command)


def test_loopback_device_ip_is_allowed() -> None:
    spec = build_forward_spec(
        local_port=5555, device_ip="127.0.0.1", device_port=37000
    )
    assert spec == "127.0.0.1:5555:127.0.0.1:37000"


def test_ipv6_loopback_bind_is_allowed() -> None:
    command = build_ssh_tunnel_command(
        host_alias="termux-phone",
        local_port=5555,
        device_ip="127.0.0.1",
        device_port=37000,
        bind_address="::1",
    )
    assert command[command.index("-L") + 1].startswith("[::1]:5555:")
    assert command_binds_localhost_only(command)


@pytest.mark.parametrize("bind", ["0.0.0.0", "*", "", "192.168.1.100", "::"])
def test_non_localhost_bind_is_rejected(bind: str) -> None:
    with pytest.raises(TunnelError, match="127.0.0.1 or ::1"):
        validate_bind_address(bind)


def test_localhost_alias_normalizes_to_ipv4_loopback() -> None:
    assert validate_bind_address("localhost") == "127.0.0.1"


def test_public_device_ip_is_rejected() -> None:
    with pytest.raises(TunnelError, match="public"):
        validate_device_ip("1.1.1.1")


def test_hostname_device_target_is_rejected() -> None:
    with pytest.raises(TunnelError, match="literal"):
        validate_device_ip("phone.example.com")


def test_privileged_local_port_is_rejected() -> None:
    with pytest.raises(TunnelError, match="privileged"):
        validate_local_port(22)


def test_command_binds_localhost_only_detects_wildcard() -> None:
    unsafe = ["ssh", "-N", "-L", "0.0.0.0:5555:192.168.1.100:37000", "termux-phone"]
    assert not command_binds_localhost_only(unsafe)


def test_start_tunnel_refuses_non_localhost_command() -> None:
    unsafe = ["ssh", "-N", "-L", "0.0.0.0:5555:127.0.0.1:37000", "termux-phone"]
    with pytest.raises(TunnelError, match="localhost"):
        start_tunnel(unsafe)


def test_tunnel_builder_does_not_scan_or_expand_ports() -> None:
    command = build_ssh_tunnel_command(
        host_alias="termux-phone",
        local_port=5555,
        device_ip="192.168.1.100",
        device_port=37000,
    )
    joined = " ".join(command)
    assert "nmap" not in joined
    assert "37000-37010" not in joined
    assert command.count("-L") == 1
    # Destination is a single configured port, never a range or wildcard.
    spec = command[command.index("-L") + 1]
    assert spec.endswith(":37000")
    assert "*" not in spec
