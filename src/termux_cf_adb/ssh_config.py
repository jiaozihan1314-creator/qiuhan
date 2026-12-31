"""Generate and validate OpenSSH config blocks for Cloudflare Access SSH."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from termux_cf_adb.config import (
    validate_host_alias,
    validate_hostname,
    validate_identity_file,
    validate_ssh_user,
)
from termux_cf_adb.errors import SshConfigError

MARKER_BEGIN = "# BEGIN termux-cf-adb"
MARKER_END = "# END termux-cf-adb"
PROXY_COMMAND = "cloudflared access ssh --hostname %h"

_HOST_LINE_RE = re.compile(r"^\s*Host\s+(\S+)\s*$", re.IGNORECASE | re.MULTILINE)
_PROXY_RE = re.compile(
    r"^\s*ProxyCommand\s+cloudflared\s+access\s+ssh\s+--hostname\s+%h\s*$",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class SshHostConfig:
    """Values used to render a managed ~/.ssh/config Host block."""

    host_alias: str
    hostname: str
    user: str
    identity_file: str = ""


def build_ssh_host_config(
    *,
    host_alias: str,
    hostname: str,
    user: str,
    identity_file: str = "",
) -> SshHostConfig:
    return SshHostConfig(
        host_alias=validate_host_alias(host_alias),
        hostname=validate_hostname(hostname),
        user=validate_ssh_user(user),
        identity_file=validate_identity_file(identity_file),
    )


def render_ssh_block(config: SshHostConfig) -> str:
    """Render a managed SSH config block using Cloudflare Access as ProxyCommand."""
    lines = [
        MARKER_BEGIN,
        f"Host {config.host_alias}",
        f"    HostName {config.hostname}",
        f"    User {config.user}",
        f"    ProxyCommand {PROXY_COMMAND}",
        "    IdentitiesOnly yes",
        "    ServerAliveInterval 30",
        "    ServerAliveCountMax 3",
        "    ExitOnForwardFailure yes",
        "    GatewayPorts no",
    ]
    if config.identity_file:
        lines.insert(5, f"    IdentityFile {config.identity_file}")
    lines.append(MARKER_END)
    block = "\n".join(lines) + "\n"
    validate_ssh_block(block)
    return block


def extract_managed_block(text: str) -> str | None:
    start = text.find(MARKER_BEGIN)
    end = text.find(MARKER_END)
    if start == -1 or end == -1 or end < start:
        return None
    end += len(MARKER_END)
    block = text[start:end]
    if not block.endswith("\n"):
        block += "\n"
    return block


def validate_ssh_block(block: str) -> None:
    """Ensure a managed block keeps SSH behind Cloudflare Access and localhost forwards."""
    if MARKER_BEGIN not in block or MARKER_END not in block:
        raise SshConfigError("managed SSH block is missing begin/end markers")
    if not _HOST_LINE_RE.search(block):
        raise SshConfigError("managed SSH block is missing a Host entry")
    if "HostName " not in block:
        raise SshConfigError("managed SSH block is missing HostName")
    if not re.search(r"^\s*User\s+\S+\s*$", block, re.MULTILINE):
        raise SshConfigError("managed SSH block is missing User")
    if not _PROXY_RE.search(block):
        raise SshConfigError(
            "managed SSH block must use ProxyCommand cloudflared access ssh --hostname %h"
        )
    lowered = block.lower()
    if "gatewayports yes" in lowered:
        raise SshConfigError("GatewayPorts yes is not allowed")
    if re.search(r"^\s*LocalForward\s+\S*0\.0\.0\.0:", block, re.MULTILINE | re.IGNORECASE):
        raise SshConfigError("LocalForward must not bind to 0.0.0.0")
    if "proxycommand ssh" in lowered and "cloudflared" not in lowered:
        raise SshConfigError("direct SSH ProxyCommand is not allowed")


def upsert_ssh_config(path: Path, block: str) -> Path:
    """Insert or replace the managed block in an SSH config file."""
    validate_ssh_block(block)
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass

    existing = path.read_text(encoding="utf-8") if path.is_file() else ""
    current = extract_managed_block(existing)
    if current is None:
        prefix = existing
        if prefix and not prefix.endswith("\n"):
            prefix += "\n"
        if prefix and not prefix.endswith("\n\n"):
            prefix += "\n"
        updated = prefix + block
    else:
        updated = existing.replace(current, block, 1)
        if MARKER_BEGIN not in updated:
            raise SshConfigError("failed to replace managed SSH block")

    path.write_text(updated, encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def ssh_config_has_alias(path: Path, host_alias: str) -> bool:
    if not path.is_file():
        return False
    text = path.read_text(encoding="utf-8")
    block = extract_managed_block(text)
    if block is None:
        return False
    try:
        validate_ssh_block(block)
    except SshConfigError:
        return False
    match = _HOST_LINE_RE.search(block)
    return bool(match and match.group(1) == host_alias)
