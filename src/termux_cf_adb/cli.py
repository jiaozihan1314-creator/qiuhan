"""Command-line interface for termux-cf-adb."""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from termux_cf_adb import __version__
from termux_cf_adb.adb import (
    AdbError,
    benchmark_device,
    connect_device,
    find_adb,
    get_adb_version,
    list_devices,
    localhost_serial,
    outdated_adb_warning,
    pair_device,
)
from termux_cf_adb.config import (
    DEFAULT_DEVICE_IP,
    DEFAULT_DEVICE_PORT,
    DEFAULT_HOST_ALIAS,
    DEFAULT_HOSTNAME,
    DEFAULT_LOCAL_PAIR_PORT,
    DEFAULT_LOCAL_PORT,
    DEFAULT_SSH_USER,
    AppConfig,
    ConfigError,
    default_config_path,
    default_ssh_config_path,
    load_config,
    load_state,
    save_config,
    save_state,
    validate_config,
)
from termux_cf_adb.errors import SshConfigError, TermuxCfAdbError, TunnelError
from termux_cf_adb.ssh_config import (
    build_ssh_host_config,
    render_ssh_block,
    ssh_config_has_alias,
    upsert_ssh_config,
)
from termux_cf_adb.tunnel import (
    build_ssh_tunnel_command,
    command_binds_localhost_only,
    ensure_tunnel_started,
    local_port_is_open,
    pid_is_running,
    start_tunnel,
    stop_tunnel,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="termux-cf-adb",
        description=(
            "Connect wireless ADB to a Termux device through Cloudflare Tunnel, "
            "keeping ADB bound to localhost."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config",
        type=Path,
        help="Path to config.json (default: ~/.config/termux-cf-adb/config.json)",
    )
    parser.add_argument(
        "--ssh-config",
        type=Path,
        help="Path to the SSH config file (default: ~/.ssh/config)",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    init_cmd = sub.add_parser("init-config", help="Write a starter configuration file")
    init_cmd.add_argument("--hostname", default=DEFAULT_HOSTNAME)
    init_cmd.add_argument("--user", default=DEFAULT_SSH_USER, dest="ssh_user")
    init_cmd.add_argument("--host-alias", default=DEFAULT_HOST_ALIAS)
    init_cmd.add_argument("--device-ip", default=DEFAULT_DEVICE_IP)
    init_cmd.add_argument("--device-port", type=int, default=DEFAULT_DEVICE_PORT)
    init_cmd.add_argument("--local-port", type=int, default=DEFAULT_LOCAL_PORT)
    init_cmd.add_argument("--local-pair-port", type=int, default=DEFAULT_LOCAL_PAIR_PORT)
    init_cmd.add_argument("--identity-file", default="")
    init_cmd.add_argument(
        "--write-ssh",
        action="store_true",
        help="Insert or replace the managed block in the SSH config file",
    )
    init_cmd.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing configuration file",
    )

    pair_cmd = sub.add_parser(
        "pair", help="Pair wireless debugging through a temporary localhost tunnel"
    )
    pair_cmd.add_argument(
        "--pairing-port",
        type=int,
        required=True,
        help="Wireless debugging pairing port shown on the device",
    )
    pair_cmd.add_argument("--code", help="6-digit wireless debugging pairing code")
    pair_cmd.add_argument(
        "--local-pair-port",
        type=int,
        help="Localhost port used for the temporary pairing forward",
    )

    connect_cmd = sub.add_parser(
        "connect", help="Start the localhost SSH tunnel and connect adb"
    )
    connect_cmd.add_argument("--local-port", type=int)
    connect_cmd.add_argument("--device-ip")
    connect_cmd.add_argument("--device-port", type=int)

    sub.add_parser("status", help="Show tunnel and adb connection status")

    bench_cmd = sub.add_parser(
        "benchmark", help="Measure adb shell round-trip latency over the tunnel"
    )
    bench_cmd.add_argument("--count", type=int, default=5)

    sub.add_parser("doctor", help="Check ssh, cloudflared, adb, and configuration")
    return parser


def _config_path(args: argparse.Namespace) -> Path:
    return args.config.expanduser() if args.config else default_config_path()


def _ssh_config_path(args: argparse.Namespace) -> Path:
    return args.ssh_config.expanduser() if args.ssh_config else default_ssh_config_path()


def _print(message: str) -> None:
    print(message)


def _warn(message: str) -> None:
    print(f"warning: {message}", file=sys.stderr)


def _require_adb() -> str:
    adb_bin = find_adb()
    if not adb_bin:
        raise AdbError(
            "adb was not found on PATH. Install official Google platform-tools."
        )
    info = get_adb_version(adb_bin)
    warning = outdated_adb_warning(info)
    if warning:
        _warn(warning)
    return adb_bin


def _pairing_code(explicit: str | None) -> str:
    if explicit:
        return explicit.strip()
    if sys.stdin.isatty():
        return input("Pairing code: ").strip()
    raise AdbError("pairing code is required; pass --code when stdin is not a TTY")


def cmd_init_config(args: argparse.Namespace) -> int:
    config_path = _config_path(args)
    if config_path.exists() and not args.force:
        raise ConfigError(
            f"config already exists at {config_path}; pass --force to overwrite"
        )
    config = validate_config(
        AppConfig(
            hostname=args.hostname,
            ssh_user=args.ssh_user,
            host_alias=args.host_alias,
            device_ip=args.device_ip,
            device_port=args.device_port,
            local_port=args.local_port,
            local_pair_port=args.local_pair_port,
            identity_file=args.identity_file,
        )
    )
    written = save_config(config, config_path)
    ssh_host = build_ssh_host_config(
        host_alias=config.host_alias,
        hostname=config.hostname,
        user=config.ssh_user,
        identity_file=config.identity_file,
    )
    block = render_ssh_block(ssh_host)
    _print(f"Wrote config to {written}")
    _print("SSH config block:")
    _print(block.rstrip())
    if args.write_ssh:
        ssh_path = upsert_ssh_config(_ssh_config_path(args), block)
        _print(f"Updated SSH config at {ssh_path}")
    else:
        _print("Re-run with --write-ssh to install this block into your SSH config.")
    return 0


def cmd_pair(args: argparse.Namespace) -> int:
    config = load_config(_config_path(args))
    local_pair_port = args.local_pair_port or config.local_pair_port
    command = build_ssh_tunnel_command(
        host_alias=config.host_alias,
        local_port=local_pair_port,
        device_ip=config.device_ip,
        device_port=args.pairing_port,
    )
    if not command_binds_localhost_only(command):
        raise TunnelError("pairing tunnel must bind to localhost")
    adb_bin = _require_adb()
    code = _pairing_code(args.code)
    process = start_tunnel(command)
    try:
        ensure_tunnel_started(process, local_port=local_pair_port)
        output = pair_device(adb_bin, local_port=local_pair_port, code=code)
        _print(output)
    finally:
        stop_tunnel(process.pid)
    return 0


def cmd_connect(args: argparse.Namespace) -> int:
    config = load_config(_config_path(args))
    if args.local_port is not None:
        config.local_port = args.local_port
    if args.device_ip is not None:
        config.device_ip = args.device_ip
    if args.device_port is not None:
        config.device_port = args.device_port
    config = validate_config(config)

    ssh_path = _ssh_config_path(args)
    if not ssh_config_has_alias(ssh_path, config.host_alias):
        raise SshConfigError(
            f"SSH config at {ssh_path} is missing a valid managed Host block for "
            f"{config.host_alias}. Run `termux-cf-adb init-config --write-ssh`."
        )

    command = build_ssh_tunnel_command(
        host_alias=config.host_alias,
        local_port=config.local_port,
        device_ip=config.device_ip,
        device_port=config.device_port,
    )
    adb_bin = _require_adb()
    state = load_state()
    pid = int(state.get("pid", 0) or 0)
    reused = False
    if pid and pid_is_running(pid) and local_port_is_open(config.local_port):
        reused = True
        _print(f"Reusing existing SSH tunnel pid {pid}")
    else:
        if pid:
            stop_tunnel(pid)
        process = start_tunnel(command)
        ensure_tunnel_started(process, local_port=config.local_port)
        pid = process.pid
        save_state(
            {
                "pid": pid,
                "host_alias": config.host_alias,
                "local_port": config.local_port,
                "device_ip": config.device_ip,
                "device_port": config.device_port,
                "command": command,
            }
        )
        _print(f"Started SSH tunnel pid {pid}")

    output = connect_device(adb_bin, local_port=config.local_port)
    serial = localhost_serial(config.local_port)
    _print(output)
    _print(f"ADB serial: {serial}")
    if reused:
        _print("Tunnel was already running; left it in place.")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    config_path = _config_path(args)
    try:
        config = load_config(config_path)
        _print(f"Config: {config_path}")
        _print(f"Host alias: {config.host_alias}")
        _print(f"Cloudflare hostname: {config.hostname}")
        serial = localhost_serial(config.local_port)
        _print(f"Local ADB endpoint: {serial}")
    except ConfigError as exc:
        _print(f"Config: {exc}")
        config = None
        serial = None

    state = load_state()
    pid = int(state.get("pid", 0) or 0)
    if pid and pid_is_running(pid):
        _print(f"Tunnel: running (pid {pid})")
    elif pid:
        _print(f"Tunnel: stale pid {pid}")
    else:
        _print("Tunnel: not running")

    if config is not None:
        if local_port_is_open(config.local_port):
            _print(f"Local port {config.local_port}: open on 127.0.0.1")
        else:
            _print(f"Local port {config.local_port}: closed")

    adb_bin = find_adb()
    if not adb_bin:
        _print("ADB: not found on PATH")
        return 1
    try:
        devices = list_devices(adb_bin)
    except AdbError as exc:
        _print(f"ADB: {exc}")
        return 1
    if not devices:
        _print("ADB devices: none")
    else:
        _print("ADB devices:")
        for device in devices:
            marker = ""
            if serial and device.serial == serial:
                marker = "  <-- tunnel"
            _print(f"  {device.serial}\t{device.state}{marker}")
    return 0


def cmd_benchmark(args: argparse.Namespace) -> int:
    config = load_config(_config_path(args))
    adb_bin = _require_adb()
    serial = localhost_serial(config.local_port)
    devices = list_devices(adb_bin)
    match = next((device for device in devices if device.serial == serial), None)
    if match is None or match.state != "device":
        raise AdbError(
            f"{serial} is not connected. Run `termux-cf-adb connect` first."
        )
    stats = benchmark_device(adb_bin, serial=serial, count=args.count)
    _print(f"ADB latency over {serial} ({stats.count} samples)")
    _print(f"  min    {stats.min_ms:.2f} ms")
    _print(f"  avg    {stats.avg_ms:.2f} ms")
    _print(f"  median {stats.median_ms:.2f} ms")
    _print(f"  max    {stats.max_ms:.2f} ms")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    failures = 0
    warnings = 0

    def report(ok: bool, label: str, detail: str, *, warning: bool = False) -> None:
        nonlocal failures, warnings
        if ok and not warning:
            status = "ok"
        elif warning:
            status = "warn"
            warnings += 1
        else:
            status = "fail"
            failures += 1
        _print(f"[{status}] {label}: {detail}")

    ssh_bin = shutil.which("ssh")
    report(bool(ssh_bin), "ssh", ssh_bin or "not found on PATH")

    cloudflared = shutil.which("cloudflared")
    report(
        bool(cloudflared),
        "cloudflared",
        cloudflared or "not found on PATH (needed for ProxyCommand)",
    )

    adb_bin = find_adb()
    if not adb_bin:
        report(False, "adb", "not found on PATH")
    else:
        try:
            info = get_adb_version(adb_bin)
            warning = outdated_adb_warning(info)
            if warning:
                report(True, "adb", warning, warning=True)
            else:
                report(True, "adb", f"{info.display} at {adb_bin}")
        except AdbError as exc:
            report(False, "adb", str(exc))

    config_path = _config_path(args)
    try:
        config = load_config(config_path)
        report(True, "config", str(config_path))
    except ConfigError as exc:
        report(False, "config", str(exc))
        config = None

    ssh_path = _ssh_config_path(args)
    if config is None:
        report(False, "ssh-config", f"skipped because config is missing ({ssh_path})")
    elif ssh_config_has_alias(ssh_path, config.host_alias):
        report(True, "ssh-config", f"managed Host {config.host_alias} in {ssh_path}")
    else:
        report(
            False,
            "ssh-config",
            f"missing managed Host {config.host_alias} in {ssh_path}",
        )

    if failures:
        _print(f"Doctor found {failures} problem(s) and {warnings} warning(s).")
        return 1
    _print(f"Doctor found no problems ({warnings} warning(s)).")
    return 0


def dispatch(args: argparse.Namespace) -> int:
    commands = {
        "init-config": cmd_init_config,
        "pair": cmd_pair,
        "connect": cmd_connect,
        "status": cmd_status,
        "benchmark": cmd_benchmark,
        "doctor": cmd_doctor,
    }
    handler = commands.get(args.command)
    if handler is None:
        raise TermuxCfAdbError(f"unknown command: {args.command}")
    return handler(args)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return dispatch(args)
    except TermuxCfAdbError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
