"""Tests for SSH config generation and validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from termux_cf_adb.errors import SshConfigError
from termux_cf_adb.ssh_config import (
    MARKER_BEGIN,
    MARKER_END,
    PROXY_COMMAND,
    build_ssh_host_config,
    extract_managed_block,
    render_ssh_block,
    ssh_config_has_alias,
    upsert_ssh_config,
    validate_ssh_block,
)


def _sample_block(identity_file: str = "") -> str:
    config = build_ssh_host_config(
        host_alias="termux-phone",
        hostname="ssh.example.com",
        user="u0_a123",
        identity_file=identity_file,
    )
    return render_ssh_block(config)


def test_render_ssh_block_uses_cloudflared_proxycommand() -> None:
    block = _sample_block()
    assert MARKER_BEGIN in block
    assert MARKER_END in block
    assert "Host termux-phone" in block
    assert "HostName ssh.example.com" in block
    assert "User u0_a123" in block
    assert f"ProxyCommand {PROXY_COMMAND}" in block
    assert "GatewayPorts no" in block
    assert "ExitOnForwardFailure yes" in block


def test_render_ssh_block_includes_identity_file() -> None:
    block = _sample_block(identity_file="~/.ssh/id_ed25519")
    assert "IdentityFile ~/.ssh/id_ed25519" in block
    validate_ssh_block(block)


def test_validate_rejects_missing_proxycommand() -> None:
    block = _sample_block().replace(
        "ProxyCommand cloudflared access ssh --hostname %h",
        "ProxyCommand ssh -W %h:%p bastion.example.com",
    )
    with pytest.raises(SshConfigError, match="cloudflared access ssh"):
        validate_ssh_block(block)


def test_validate_rejects_gatewayports_yes() -> None:
    block = _sample_block().replace("GatewayPorts no", "GatewayPorts yes")
    with pytest.raises(SshConfigError, match="GatewayPorts"):
        validate_ssh_block(block)


def test_upsert_appends_and_replaces_managed_block(tmp_path: Path) -> None:
    ssh_config = tmp_path / "ssh_config"
    ssh_config.write_text("Host other\n    HostName other.example.com\n", encoding="utf-8")
    first = _sample_block()
    upsert_ssh_config(ssh_config, first)
    text = ssh_config.read_text(encoding="utf-8")
    assert "Host other" in text
    assert extract_managed_block(text) == first

    updated = _sample_block(identity_file="~/.ssh/id_ed25519")
    upsert_ssh_config(ssh_config, updated)
    text = ssh_config.read_text(encoding="utf-8")
    assert text.count(MARKER_BEGIN) == 1
    assert "IdentityFile ~/.ssh/id_ed25519" in text
    assert ssh_config_has_alias(ssh_config, "termux-phone")
    assert not ssh_config_has_alias(ssh_config, "other-alias")


def test_extract_managed_block_returns_none_when_absent() -> None:
    assert extract_managed_block("Host example\n") is None
