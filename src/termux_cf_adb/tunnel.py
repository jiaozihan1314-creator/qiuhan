"""Build and manage localhost-only SSH tunnels for wireless ADB."""

from __future__ import annotations

import ipaddress
import os
import signal
import socket
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from termux_cf_adb.errors import TunnelError

ALLOWED_BIND_ADDRESSES = frozenset({"127.0.0.1", "::1"})
DEFAULT_BIND_ADDRESS = "127.0.0.1"
MIN_UNPRIVILEGED_PORT = 1024
MAX_PORT = 65535


def validate_bind_address(bind_address: str) -> str:
    """Accept only loopback bind addresses so ADB is never published remotely."""
    value = bind_address.strip()
    if value == "localhost":
        value = DEFAULT_BIND_ADDRESS
    if value not in ALLOWED_BIND_ADDRESSES:
        raise TunnelError(
            "local forward must bind to 127.0.0.1 or ::1; "
            f"refusing bind address {bind_address!r}"
        )
    return value


def validate_port(port: int, *, name: str = "port") -> int:
    if isinstance(port, bool) or not isinstance(port, int):
        raise TunnelError(f"{name} must be an integer")
    if port < 1 or port > MAX_PORT:
        raise TunnelError(f"{name} must be between 1 and {MAX_PORT}")
    return port


def validate_local_port(port: int) -> int:
    validate_port(port, name="local port")
    if port < MIN_UNPRIVILEGED_PORT:
        raise TunnelError(
            f"local port must be >= {MIN_UNPRIVILEGED_PORT} to avoid privileged binds"
        )
    return port


def validate_device_port(port: int) -> int:
    return validate_port(port, name="device port")


def validate_device_ip(device_ip: str) -> str:
    """Require a literal loopback, private, or link-local address. No DNS, no scanning."""
    value = device_ip.strip()
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise TunnelError(
            "device IP must be a literal address such as 127.0.0.1 or 192.168.1.100"
        ) from exc
    if not (address.is_loopback or address.is_private or address.is_link_local):
        raise TunnelError(
            "device IP must be loopback or private; refusing public addresses"
        )
    return str(address)


def validate_host_alias(host_alias: str) -> str:
    value = host_alias.strip()
    if not value or any(ch.isspace() for ch in value):
        raise TunnelError("SSH host alias must be a single token")
    if value.startswith("-"):
        raise TunnelError("SSH host alias must not start with '-'")
    return value


def build_forward_spec(
    *,
    local_port: int,
    device_ip: str,
    device_port: int,
    bind_address: str = DEFAULT_BIND_ADDRESS,
) -> str:
    bind = validate_bind_address(bind_address)
    local = validate_local_port(local_port)
    remote_ip = validate_device_ip(device_ip)
    remote_port = validate_device_port(device_port)
    bind_host = f"[{bind}]" if ":" in bind else bind
    remote_host = f"[{remote_ip}]" if ":" in remote_ip else remote_ip
    return f"{bind_host}:{local}:{remote_host}:{remote_port}"


def build_ssh_tunnel_command(
    *,
    host_alias: str,
    local_port: int,
    device_ip: str,
    device_port: int,
    bind_address: str = DEFAULT_BIND_ADDRESS,
    ssh_bin: str = "ssh",
) -> list[str]:
    """Return an argv list for a localhost-only SSH local forward.

    The command never uses a shell, never binds a public interface, and never
    scans ports. Destination host and ports come only from validated config.
    """
    alias = validate_host_alias(host_alias)
    spec = build_forward_spec(
        local_port=local_port,
        device_ip=device_ip,
        device_port=device_port,
        bind_address=bind_address,
    )
    if not ssh_bin or ssh_bin.strip() != ssh_bin or any(ch.isspace() for ch in ssh_bin):
        raise TunnelError("ssh binary path is invalid")
    return [
        ssh_bin,
        "-N",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "GatewayPorts=no",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=3",
        "-L",
        spec,
        alias,
    ]


def command_binds_localhost_only(command: Sequence[str]) -> bool:
    """Return True when every -L spec in *command* is bound to loopback."""
    specs: list[str] = []
    args = list(command)
    for index, item in enumerate(args):
        if item == "-L" and index + 1 < len(args):
            specs.append(args[index + 1])
        elif item.startswith("-L") and item != "-L":
            specs.append(item[2:])
    if not specs:
        return False
    for spec in specs:
        host = _bind_host_from_forward_spec(spec)
        if host not in ALLOWED_BIND_ADDRESSES:
            return False
        if "0.0.0.0" in spec or spec.startswith("*:"):
            return False
    return True


def _bind_host_from_forward_spec(spec: str) -> str | None:
    if spec.startswith("["):
        end = spec.find("]")
        if end == -1:
            return None
        return spec[1:end]
    return spec.split(":", 1)[0]


def wait_for_local_port(
    port: int,
    *,
    host: str = DEFAULT_BIND_ADDRESS,
    timeout: float = 8.0,
    interval: float = 0.1,
) -> bool:
    """Wait until the configured local port accepts a TCP connection."""
    bind = validate_bind_address(host)
    validate_local_port(port)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((bind, port), timeout=0.3):
                return True
        except OSError:
            time.sleep(interval)
    return False


def local_port_is_open(port: int, *, host: str = DEFAULT_BIND_ADDRESS) -> bool:
    bind = validate_bind_address(host)
    validate_local_port(port)
    try:
        with socket.create_connection((bind, port), timeout=0.3):
            return True
    except OSError:
        return False


def pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def start_tunnel(
    command: Sequence[str],
    *,
    popen: Callable[..., subprocess.Popen[bytes]] | None = None,
) -> subprocess.Popen[bytes]:
    """Start the SSH tunnel in a new session with no shell expansion."""
    if not command_binds_localhost_only(command):
        raise TunnelError("refusing to start a tunnel that is not bound to localhost")
    launcher = popen or subprocess.Popen
    return launcher(
        list(command),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )


def stop_tunnel(pid: int, *, timeout: float = 3.0) -> None:
    if not pid_is_running(pid):
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_is_running(pid):
            return
        time.sleep(0.05)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return


def read_process_stderr(process: subprocess.Popen[bytes]) -> str:
    if process.stderr is None:
        return ""
    try:
        data = process.stderr.read()
    except OSError:
        return ""
    if not data:
        return ""
    return data.decode("utf-8", errors="replace").strip()


def ensure_tunnel_started(
    process: subprocess.Popen[bytes],
    *,
    local_port: int,
    wait_timeout: float = 8.0,
    startup_grace: float = 0.2,
) -> None:
    time.sleep(startup_grace)
    if process.poll() is not None:
        detail = read_process_stderr(process)
        message = "SSH tunnel exited before the local forward became ready"
        if detail:
            message = f"{message}: {detail}"
        raise TunnelError(message)
    if not wait_for_local_port(local_port, timeout=wait_timeout):
        stop_tunnel(process.pid)
        raise TunnelError(
            f"timed out waiting for localhost:{local_port} after starting the SSH tunnel"
        )
