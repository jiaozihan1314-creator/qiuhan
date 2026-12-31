"""Load and persist termux-cf-adb configuration using the standard library."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from termux_cf_adb.errors import ConfigError
from termux_cf_adb.tunnel import (
    validate_device_ip,
    validate_device_port,
    validate_local_port,
)

DEFAULT_HOSTNAME = "ssh.example.com"
DEFAULT_SSH_USER = "u0_a123"
DEFAULT_HOST_ALIAS = "termux-phone"
DEFAULT_DEVICE_IP = "127.0.0.1"
DEFAULT_DEVICE_PORT = 37000
DEFAULT_LOCAL_PORT = 5555
DEFAULT_LOCAL_PAIR_PORT = 5556

_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))+$"
)
_SSH_USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9._-]{0,31}$")
_HOST_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass
class AppConfig:
    """Runtime configuration for the SSH tunnel and ADB client."""

    hostname: str = DEFAULT_HOSTNAME
    ssh_user: str = DEFAULT_SSH_USER
    host_alias: str = DEFAULT_HOST_ALIAS
    device_ip: str = DEFAULT_DEVICE_IP
    device_port: int = DEFAULT_DEVICE_PORT
    local_port: int = DEFAULT_LOCAL_PORT
    local_pair_port: int = DEFAULT_LOCAL_PAIR_PORT
    identity_file: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def app_home() -> Path:
    """Return the application config directory."""
    override = os.environ.get("TERMUX_CF_ADB_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".config" / "termux-cf-adb"


def default_config_path() -> Path:
    override = os.environ.get("TERMUX_CF_ADB_CONFIG")
    if override:
        return Path(override).expanduser()
    return app_home() / "config.json"


def default_ssh_config_path() -> Path:
    override = os.environ.get("TERMUX_CF_ADB_SSH_CONFIG")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".ssh" / "config"


def state_path(config_path: Path | None = None) -> Path:
    path = (config_path or default_config_path()).expanduser().resolve()
    if path == (app_home() / "config.json").expanduser().resolve():
        return app_home() / "state.json"
    digest = hashlib.sha256(os.fsencode(path)).hexdigest()
    return app_home() / f"state-{digest}.json"


def _atomic_json_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def validate_hostname(hostname: str) -> str:
    value = hostname.strip()
    if not value:
        raise ConfigError("hostname must not be empty")
    if any(ch.isspace() for ch in value):
        raise ConfigError("hostname must not contain whitespace")
    if value.startswith(".") or value.endswith("."):
        raise ConfigError("hostname must be a DNS name such as ssh.example.com")
    # Cloudflare Access SSH is reached by hostname, not a raw public IP.
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", value) or ":" in value:
        raise ConfigError(
            "hostname must be a Cloudflare Access DNS name, not a raw IP address"
        )
    if not _HOSTNAME_RE.fullmatch(value):
        raise ConfigError(f"invalid hostname: {value}")
    return value.lower()


def validate_ssh_user(user: str) -> str:
    value = user.strip()
    if not _SSH_USER_RE.fullmatch(value):
        raise ConfigError(
            "ssh user must look like a Termux username, for example u0_a123"
        )
    return value


def validate_host_alias(alias: str) -> str:
    value = alias.strip()
    if not _HOST_ALIAS_RE.fullmatch(value):
        raise ConfigError(
            "host alias may contain only letters, digits, dots, underscores, and hyphens"
        )
    return value


def validate_identity_file(path: str) -> str:
    value = path.strip()
    if not value:
        return ""
    if any(ch in value for ch in ("\n", "\r", "\0")):
        raise ConfigError("identity file path contains invalid characters")
    return value


def validate_config(config: AppConfig) -> AppConfig:
    """Validate and normalize all configuration fields."""
    config.hostname = validate_hostname(config.hostname)
    config.ssh_user = validate_ssh_user(config.ssh_user)
    config.host_alias = validate_host_alias(config.host_alias)
    config.device_ip = validate_device_ip(config.device_ip)
    config.device_port = validate_device_port(config.device_port)
    config.local_port = validate_local_port(config.local_port)
    config.local_pair_port = validate_local_port(config.local_pair_port)
    if config.local_port == config.local_pair_port:
        raise ConfigError("local_port and local_pair_port must be different")
    config.identity_file = validate_identity_file(config.identity_file)
    return config


def config_from_mapping(data: dict[str, Any]) -> AppConfig:
    known = {field.name for field in AppConfig.__dataclass_fields__.values()}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"unknown config keys: {', '.join(unknown)}")
    try:
        config = AppConfig(
            hostname=str(data.get("hostname", DEFAULT_HOSTNAME)),
            ssh_user=str(data.get("ssh_user", DEFAULT_SSH_USER)),
            host_alias=str(data.get("host_alias", DEFAULT_HOST_ALIAS)),
            device_ip=str(data.get("device_ip", DEFAULT_DEVICE_IP)),
            device_port=int(data.get("device_port", DEFAULT_DEVICE_PORT)),
            local_port=int(data.get("local_port", DEFAULT_LOCAL_PORT)),
            local_pair_port=int(data.get("local_pair_port", DEFAULT_LOCAL_PAIR_PORT)),
            identity_file=str(data.get("identity_file", "")),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"invalid config values: {exc}") from exc
    return validate_config(config)


def load_config(path: Path | None = None) -> AppConfig:
    config_path = path or default_config_path()
    if not config_path.is_file():
        raise ConfigError(
            f"config not found at {config_path}. Run `termux-cf-adb init-config` first."
        )
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"config file is not valid JSON: {config_path}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config file must contain a JSON object")
    return config_from_mapping(raw)


def save_config(config: AppConfig, path: Path | None = None) -> Path:
    validated = validate_config(config)
    config_path = path or default_config_path()
    _atomic_json_write(config_path, validated.to_dict())
    return config_path


def load_state(config_path: Path | None = None) -> dict[str, Any]:
    path = state_path(config_path)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return raw if isinstance(raw, dict) else {}


def save_state(state: dict[str, Any], config_path: Path | None = None) -> Path:
    path = state_path(config_path)
    _atomic_json_write(path, state)
    return path


def clear_state(config_path: Path | None = None) -> None:
    state_path(config_path).unlink(missing_ok=True)
