"""Shared fixtures for termux-cf-adb tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from termux_cf_adb.config import AppConfig, save_config
from termux_cf_adb.ssh_config import (
    build_ssh_host_config,
    render_ssh_block,
    upsert_ssh_config,
)


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    app_home = tmp_path / "app"
    ssh_config = home / ".ssh" / "config"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("TERMUX_CF_ADB_HOME", str(app_home))
    monkeypatch.setenv("TERMUX_CF_ADB_CONFIG", str(app_home / "config.json"))
    monkeypatch.setenv("TERMUX_CF_ADB_SSH_CONFIG", str(ssh_config))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return tmp_path


@pytest.fixture
def sample_config() -> AppConfig:
    return AppConfig(
        hostname="ssh.example.com",
        ssh_user="u0_a123",
        host_alias="termux-phone",
        device_ip="127.0.0.1",
        device_port=37000,
        local_port=5555,
        local_pair_port=5556,
        identity_file="",
    )


@pytest.fixture
def written_config(isolated_home: Path, sample_config: AppConfig) -> AppConfig:
    save_config(sample_config)
    ssh_host = build_ssh_host_config(
        host_alias=sample_config.host_alias,
        hostname=sample_config.hostname,
        user=sample_config.ssh_user,
    )
    upsert_ssh_config(Path.home() / ".ssh" / "config", render_ssh_block(ssh_host))
    return sample_config
