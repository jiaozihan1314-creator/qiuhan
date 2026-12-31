"""Tests for adb version, device, and latency parsing."""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from termux_cf_adb.adb import (
    AdbError,
    benchmark_device,
    connect_device,
    disconnect_device,
    is_outdated_adb,
    looks_like_system_or_debian_adb,
    outdated_adb_warning,
    pair_device,
    parse_adb_devices,
    parse_adb_version,
    parse_latency_ms,
    parse_latency_samples,
    summarize_latencies,
)
from termux_cf_adb.errors import TunnelError

PLATFORM_TOOLS_35 = """Android Debug Bridge version 1.0.41
Version 35.0.2-12147458
Installed as /opt/platform-tools/adb
"""

DEBIAN_OLD = """Android Debug Bridge version 1.0.41
Version 28.0.2-debian
Installed as /usr/bin/adb
"""

BRIDGE_ONLY = """Android Debug Bridge version 1.0.41
"""


class FakeCompleted:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


def test_parse_modern_platform_tools_version() -> None:
    info = parse_adb_version(PLATFORM_TOOLS_35, binary_path="/opt/platform-tools/adb")
    assert info.major == 35
    assert info.minor == 0
    assert info.patch == 2
    assert info.bridge_version == "1.0.41"
    assert not is_outdated_adb(info)
    assert outdated_adb_warning(info) is None


def test_parse_debian_adb_and_warn() -> None:
    info = parse_adb_version(DEBIAN_OLD, binary_path="/usr/bin/adb")
    assert info.major == 28
    assert info.suffix == "debian"
    assert is_outdated_adb(info)
    assert looks_like_system_or_debian_adb(info)
    warning = outdated_adb_warning(info)
    assert warning is not None
    assert "platform-tools 35" in warning
    assert "Debian/system" in warning


def test_bridge_only_version_is_treated_as_outdated() -> None:
    info = parse_adb_version(BRIDGE_ONLY)
    assert info.major is None
    assert is_outdated_adb(info)


def test_parse_adb_version_rejects_empty_output() -> None:
    with pytest.raises(AdbError, match="empty"):
        parse_adb_version("  ")


def test_parse_adb_devices() -> None:
    output = """List of devices attached
127.0.0.1:5555	device
192.168.1.100:37000	unauthorized
emulator-5554	offline
"""
    devices = parse_adb_devices(output)
    assert [(d.serial, d.state) for d in devices] == [
        ("127.0.0.1:5555", "device"),
        ("192.168.1.100:37000", "unauthorized"),
        ("emulator-5554", "offline"),
    ]


def test_parse_latency_ms_and_samples() -> None:
    assert parse_latency_ms("round trip 12.5 ms") == 12.5
    assert parse_latency_ms("no timing here") is None
    samples = parse_latency_samples(["10.0 ms", "12.5ms", 11])
    stats = summarize_latencies(samples)
    assert stats.count == 3
    assert stats.min_ms == 10.0
    assert stats.max_ms == 12.5
    assert stats.median_ms == 11.0


def test_summarize_latencies_rejects_empty() -> None:
    with pytest.raises(AdbError, match="no latency"):
        summarize_latencies([])


def test_pair_device_requires_six_digit_code() -> None:
    with pytest.raises(AdbError, match="6-digit"):
        pair_device("adb", local_port=5556, code="12ab")


def test_pair_and_connect_use_localhost_serial() -> None:
    calls: list[list[str]] = []

    def runner(args: list[str], **kwargs: Any) -> FakeCompleted:
        calls.append(list(args))
        if args[1] == "pair":
            assert kwargs["input"] == "123456\n"
            return FakeCompleted(stdout="Successfully paired to 127.0.0.1:5556\n")
        if args[1] == "connect":
            return FakeCompleted(stdout="connected to 127.0.0.1:5555\n")
        if args[1] == "disconnect":
            return FakeCompleted(stdout="disconnected 127.0.0.1:5555\n")
        raise AssertionError(args)

    pair_device("adb", local_port=5556, code="123456", runner=runner)
    connect_device("adb", local_port=5555, runner=runner)
    disconnect_device("adb", local_port=5555, runner=runner)
    assert calls[0] == ["adb", "pair", "127.0.0.1:5556"]
    assert calls[1] == ["adb", "connect", "127.0.0.1:5555"]
    assert calls[2] == ["adb", "disconnect", "127.0.0.1:5555"]


def test_connect_rejects_non_localhost_bind() -> None:
    with pytest.raises(TunnelError, match="127.0.0.1 or ::1"):
        connect_device("adb", local_port=5555, bind_address="0.0.0.0")


def test_benchmark_device_uses_injected_clock() -> None:
    ticks = iter([0.0, 0.010, 0.010, 0.025, 0.025, 0.040])

    def clock() -> float:
        return next(ticks)

    def runner(args: list[str], **kwargs: Any) -> FakeCompleted:
        assert args[:4] == ["adb", "-s", "127.0.0.1:5555", "shell"]
        return FakeCompleted(stdout="termux-cf-adb\n")

    stats = benchmark_device(
        "adb",
        serial="127.0.0.1:5555",
        count=3,
        runner=runner,
        clock=clock,
    )
    assert stats.count == 3
    assert stats.min_ms == pytest.approx(10.0)
    assert stats.max_ms == pytest.approx(15.0)
    assert stats.avg_ms == pytest.approx(40.0 / 3.0)


def test_adb_runner_timeout_becomes_adberror() -> None:
    def runner(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd="adb", timeout=1)

    with pytest.raises(AdbError, match="timed out"):
        connect_device("adb", local_port=5555, runner=runner)
