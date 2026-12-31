"""Build and manage localhost-only SSH tunnels for wireless ADB."""

from __future__ import annotations

import hashlib
import ipaddress
import os
import shlex
import signal
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
    ssh_config: Path | None = None,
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
        *(["-F", str(ssh_config.expanduser().resolve())] if ssh_config else []),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ControlMaster=no",
        "-o",
        "ControlPath=none",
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


@dataclass(frozen=True)
class TunnelStopResult:
    """Outcome of attempting to stop a recorded tunnel process."""

    status: str
    pid: int
    detail: str

    @property
    def stopped(self) -> bool:
        return self.status == "stopped"

    @property
    def skipped_unverified(self) -> bool:
        return self.status == "skipped_unverified"


@dataclass(frozen=True)
class ProcessIdentity:
    """Live process command line and optional start-time fingerprint."""

    pid: int
    argv: tuple[str, ...]
    cmdline: str
    start_time: str | None


def _decode_proc_cmdline(data: bytes) -> list[str]:
    if not data:
        return []
    parts = data.split(b"\0")
    return [part.decode("utf-8", errors="replace") for part in parts if part]


def _read_proc_cmdline(pid: int, *, proc_root: Path) -> list[str] | None:
    path = proc_root / str(pid) / "cmdline"
    try:
        data = path.read_bytes()
    except OSError:
        return None
    argv = _decode_proc_cmdline(data)
    return argv or None


def _read_proc_start_time(pid: int, *, proc_root: Path) -> str | None:
    path = proc_root / str(pid) / "stat"
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    close = text.rfind(")")
    if close == -1:
        return None
    fields = text[close + 1 :].split()
    # After comm, field 3 is state, so starttime (field 22) is index 19.
    if len(fields) < 20:
        return None
    return fields[19]


def _ps_output(
    pid: int,
    fmt: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> str | None:
    execute = runner or subprocess.run
    try:
        result = execute(
            ["ps", "-p", str(pid), "-o", fmt],
            check=False,
            capture_output=True,
            text=True,
            timeout=2.0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    if not lines:
        return None
    # Some ps implementations still print a header even with trailing '='.
    value = lines[-1]
    header = fmt.rstrip("=").strip()
    if value.lower() == header.lower():
        return None
    return value


def read_process_argv(
    pid: int,
    *,
    proc_root: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> list[str] | None:
    """Return the live argv for *pid*.

    Prefers Linux ``/proc/<pid>/cmdline`` and falls back to
    ``ps -p <pid> -o args=`` on macOS/BSD or when procfs is unavailable.
    """
    if pid <= 0:
        return None
    root = proc_root if proc_root is not None else Path("/proc")
    argv = _read_proc_cmdline(pid, proc_root=root)
    if argv:
        return argv
    if _linux_proc_pid_is_absent(pid, proc_root=proc_root):
        return None
    raw = _ps_output(pid, "args=", runner=runner)
    if not raw:
        return None
    try:
        parsed = shlex.split(raw)
    except ValueError:
        parsed = raw.split()
    return parsed or None


def read_process_start_time(
    pid: int,
    *,
    proc_root: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> str | None:
    """Return a stable process start-time token when the OS exposes one."""
    if pid <= 0:
        return None
    root = proc_root if proc_root is not None else Path("/proc")
    start_time = _read_proc_start_time(pid, proc_root=root)
    if start_time:
        return start_time
    if _linux_proc_pid_is_absent(pid, proc_root=proc_root):
        return None
    return _ps_output(pid, "lstart=", runner=runner)


def _linux_proc_pid_is_absent(pid: int, *, proc_root: Path | None) -> bool:
    """On Linux, a missing /proc/<pid> means the process is gone; skip ps."""
    if proc_root is not None:
        return False
    proc = Path("/proc")
    return proc.is_dir() and not (proc / str(pid)).exists()


def read_process_identity(
    pid: int,
    *,
    proc_root: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> ProcessIdentity | None:
    argv = read_process_argv(pid, proc_root=proc_root, runner=runner)
    if not argv:
        return None
    return ProcessIdentity(
        pid=pid,
        argv=tuple(argv),
        cmdline=" ".join(argv),
        start_time=read_process_start_time(pid, proc_root=proc_root, runner=runner),
    )


def executable_is_ssh(argv0: str) -> bool:
    name = Path(argv0).name.lower()
    return name in {"ssh", "ssh.exe"}


def command_signature(command: Sequence[str]) -> str:
    payload = "\0".join(command).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def extract_forward_spec(command: Sequence[str]) -> str | None:
    args = list(command)
    for index, item in enumerate(args):
        if item == "-L" and index + 1 < len(args):
            return args[index + 1]
        if item.startswith("-L") and item != "-L":
            return item[2:]
    return None


def argv_contains_token(argv: Sequence[str], token: str) -> bool:
    return token in argv


def process_matches_ssh_tunnel(
    identity: ProcessIdentity,
    *,
    expected_forward_spec: str | None = None,
    expected_ssh_host: str | None = None,
    expected_command: Sequence[str] | None = None,
    expected_start_time: str | None = None,
) -> tuple[bool, str]:
    """Return whether *identity* is the recorded localhost SSH tunnel."""
    if not identity.argv:
        return False, "process command line is empty"
    if not executable_is_ssh(identity.argv[0]):
        return False, (
            f"pid {identity.pid} is not an ssh process "
            f"(argv[0]={identity.argv[0]!r})"
        )

    forward_spec = expected_forward_spec
    ssh_host = expected_ssh_host
    if expected_command:
        forward_spec = forward_spec or extract_forward_spec(expected_command)
        ssh_host = ssh_host or (expected_command[-1] if expected_command else None)

    if not forward_spec:
        return False, "recorded tunnel is missing the expected -L forward spec"
    if extract_forward_spec(identity.argv) != forward_spec:
        return False, (
            f"pid {identity.pid} ssh command does not contain forward spec "
            f"{forward_spec}"
        )
    if ssh_host and identity.argv[-1] != ssh_host:
        return False, (
            f"pid {identity.pid} ssh command does not target host {ssh_host}"
        )
    if expected_command:
        if tuple(identity.argv[1:]) != tuple(expected_command[1:]):
            return False, f"pid {identity.pid} ssh arguments differ from recorded command"
    if expected_start_time:
        if identity.start_time != expected_start_time:
            return False, (
                f"pid {identity.pid} start time {identity.start_time!r} does not "
                f"match recorded start time {expected_start_time!r}"
            )
    return True, "process matches recorded ssh tunnel"


def state_int(value: object) -> int:
    """Normalize state integers without accepting booleans or malformed values."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return 0
    try:
        return int(value)
    except ValueError:
        return 0


def recorded_tunnel_target(state: dict[str, object]) -> dict[str, object]:
    """Normalize tunnel target fields stored in state.json."""
    ssh_host = str(state.get("ssh_host") or state.get("host_alias") or "")
    local_bind = str(state.get("local_bind") or DEFAULT_BIND_ADDRESS)
    command = state.get("command")
    command_list = [str(item) for item in command] if isinstance(command, list) else []
    forward_spec = str(state.get("forward_spec") or "") or (
        extract_forward_spec(command_list) or ""
    )
    local_port = state_int(state.get("local_port"))
    device_port = state_int(state.get("device_port"))
    pid = state_int(state.get("pid"))
    return {
        "ssh_host": ssh_host,
        "hostname": str(state.get("hostname") or ""),
        "ssh_user": str(state.get("ssh_user") or ""),
        "identity_file": str(state.get("identity_file") or ""),
        "ssh_config": str(state.get("ssh_config") or ""),
        "local_bind": local_bind,
        "local_port": local_port,
        "device_ip": str(state.get("device_ip") or ""),
        "device_port": device_port,
        "forward_spec": forward_spec,
        "command": command_list,
        "command_signature": str(state.get("command_signature") or ""),
        "start_time": str(state.get("start_time") or "") or None,
        "pid": pid,
    }


def tunnel_targets_match(recorded: dict[str, object], requested: dict[str, object]) -> bool:
    keys = ("ssh_host", "hostname", "ssh_user", "identity_file", "ssh_config", "local_bind", "local_port", "device_ip", "device_port")
    return all(recorded.get(key) == requested.get(key) for key in keys)


def verify_recorded_tunnel_process(
    state: dict[str, object],
    *,
    proc_root: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> tuple[bool, str]:
    """Check that the PID in *state* is still the recorded SSH tunnel."""
    target = recorded_tunnel_target(state)
    pid = state_int(target["pid"])
    if pid <= 0:
        return False, "no tunnel pid is recorded"
    if not pid_is_running(pid):
        return False, f"pid {pid} is not running"
    identity = read_process_identity(pid, proc_root=proc_root, runner=runner)
    if identity is None:
        return False, f"could not inspect command line for pid {pid}"
    command = target["command"] if isinstance(target["command"], list) else None
    return process_matches_ssh_tunnel(
        identity,
        expected_forward_spec=str(target["forward_spec"] or "") or None,
        expected_ssh_host=str(target["ssh_host"] or "") or None,
        expected_command=command or None,
        expected_start_time=str(target["start_time"]) if target["start_time"] else None,
    )


def start_tunnel(
    command: Sequence[str],
    *,
    popen: Callable[..., subprocess.Popen[bytes]] | None = None,
) -> subprocess.Popen[bytes]:
    """Start the SSH tunnel in a new session with no shell expansion."""
    if not command_binds_localhost_only(command):
        raise TunnelError("refusing to start a tunnel that is not bound to localhost")
    spec = extract_forward_spec(command)
    if spec is None:
        raise TunnelError("missing local forward")
    host = _bind_host_from_forward_spec(spec)
    assert host is not None
    remainder = spec[len(host) + (3 if ":" in host else 1):]
    port = int(remainder.split(":", 1)[0])
    # Check only the explicitly requested loopback port, never scan.
    if local_port_is_open(port, host=host):
        raise TunnelError(f"local port {port} is already in use; choose another explicit port")
    launcher = popen or subprocess.Popen
    # A file avoids a long-running child's stderr pipe filling or breaking
    # when this CLI exits. Keep it private and read it on startup failure.
    stderr_file = tempfile.TemporaryFile(mode="w+b")
    try:
        process = launcher(
            list(command), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=stderr_file, start_new_session=True,
        )
    except OSError as exc:
        stderr_file.close()
        raise TunnelError(f"could not start SSH: {exc}") from exc
    except BaseException:
        stderr_file.close()
        raise
    process.stderr = stderr_file
    return process


def stop_owned_process(
    process: subprocess.Popen[bytes],
    *,
    timeout: float = 3.0,
) -> None:
    """Terminate a tunnel process that this interpreter started."""
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except OSError:
        return
    try:
        process.wait(timeout=timeout)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        process.kill()
    except OSError:
        return
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return


def stop_tunnel(
    pid: int,
    *,
    timeout: float = 3.0,
    expected_command: Sequence[str] | None = None,
    expected_forward_spec: str | None = None,
    expected_ssh_host: str | None = None,
    expected_start_time: str | None = None,
    proc_root: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> TunnelStopResult:
    """Send SIGTERM only after verifying *pid* is the expected ssh tunnel."""
    if pid <= 0 or not pid_is_running(pid):
        return TunnelStopResult(
            status="already_dead",
            pid=pid,
            detail=f"pid {pid} is not running",
        )

    identity = read_process_identity(pid, proc_root=proc_root, runner=runner)
    if identity is None:
        return TunnelStopResult(
            status="skipped_unverified",
            pid=pid,
            detail=(
                f"refusing to signal pid {pid}: could not inspect its command line"
            ),
        )

    matches, reason = process_matches_ssh_tunnel(
        identity,
        expected_forward_spec=expected_forward_spec,
        expected_ssh_host=expected_ssh_host,
        expected_command=expected_command,
        expected_start_time=expected_start_time,
    )
    if not matches:
        return TunnelStopResult(
            status="skipped_unverified",
            pid=pid,
            detail=f"refusing to signal pid {pid}: {reason}",
        )

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return TunnelStopResult(
            status="already_dead",
            pid=pid,
            detail=f"pid {pid} exited before SIGTERM",
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_is_running(pid):
            return TunnelStopResult(
                status="stopped",
                pid=pid,
                detail=f"stopped ssh tunnel pid {pid}",
            )
        time.sleep(0.05)
    # PID may have been recycled while waiting for TERM. Verify again.
    identity = read_process_identity(pid, proc_root=proc_root, runner=runner)
    if identity is None or not process_matches_ssh_tunnel(
        identity, expected_forward_spec=expected_forward_spec,
        expected_ssh_host=expected_ssh_host, expected_command=expected_command,
        expected_start_time=expected_start_time,
    )[0]:
        return TunnelStopResult("skipped_unverified", pid, "PID identity changed after SIGTERM")
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return TunnelStopResult(
            status="stopped",
            pid=pid,
            detail=f"stopped ssh tunnel pid {pid}",
        )
    return TunnelStopResult(
        status="stopped",
        pid=pid,
        detail=f"stopped ssh tunnel pid {pid}",
    )


def read_process_stderr(process: subprocess.Popen[bytes]) -> str:
    if process.stderr is None:
        return ""
    try:
        if process.stderr.seekable():
            process.stderr.seek(0)
        data = process.stderr.read(8192)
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
    deadline = time.monotonic() + wait_timeout
    try:
        while time.monotonic() < deadline:
            if process.poll() is not None:
                detail = read_process_stderr(process)
                raise TunnelError(
                    "SSH tunnel exited before the local forward became ready"
                    + (f": {detail}" if detail else "")
                )
            if local_port_is_open(local_port):
                time.sleep(startup_grace)
                if process.poll() is None:
                    return
            time.sleep(0.1)
        stop_owned_process(process)
        detail = read_process_stderr(process)
        raise TunnelError(
            f"timed out waiting for localhost:{local_port}; complete SSH/Cloudflare "
            "authentication interactively first" + (f": {detail}" if detail else "")
        )
    except BaseException:
        stop_owned_process(process)
        raise
