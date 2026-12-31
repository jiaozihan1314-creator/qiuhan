"""Tests for configuration loading and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from termux_cf_adb.config import (
    AppConfig,
    ConfigError,
    config_from_mapping,
    load_config,
    save_config,
    validate_hostname,
    validate_ssh_user,
)
from termux_cf_adb.errors import TunnelError


def test_validate_hostname_accepts_example_domain() -> None:
    assert validate_hostname("ssh.example.com") == "ssh.example.com"


def test_validate_hostname_rejects_raw_ip() -> None:
    with pytest.raises(ConfigError, match="DNS name"):
        validate_hostname("192.168.1.100")


def test_validate_ssh_user_accepts_termux_placeholder() -> None:
    assert validate_ssh_user("u0_a123") == "u0_a123"


def test_validate_ssh_user_rejects_spaces() -> None:
    with pytest.raises(ConfigError):
        validate_ssh_user("u0 a123")


def test_save_and_load_round_trip(isolated_home: Path, sample_config: AppConfig) -> None:
    path = save_config(sample_config)
    loaded = load_config(path)
    assert loaded == sample_config
    assert path.stat().st_mode & 0o777 == 0o600


def test_load_missing_config_asks_for_init(isolated_home: Path) -> None:
    with pytest.raises(ConfigError, match="init-config"):
        load_config()


def test_unknown_keys_are_rejected() -> None:
    with pytest.raises(ConfigError, match="unknown config keys"):
        config_from_mapping({"hostname": "ssh.example.com", "token": "nope"})


def test_public_device_ip_is_rejected() -> None:
    with pytest.raises(TunnelError, match="public"):
        config_from_mapping(
            {
                "hostname": "ssh.example.com",
                "ssh_user": "u0_a123",
                "device_ip": "8.8.8.8",
            }
        )


def test_same_local_ports_are_rejected() -> None:
    with pytest.raises(ConfigError, match="must be different"):
        config_from_mapping(
            {
                "hostname": "ssh.example.com",
                "local_port": 5555,
                "local_pair_port": 5555,
            }
        )
