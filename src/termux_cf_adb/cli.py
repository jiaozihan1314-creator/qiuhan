"""Command-line interface for termux-cf-adb."""

from __future__ import annotations

import argparse
import getpass
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from termux_cf_adb import __version__
from termux_cf_adb.adb import (
    AdbError,
    benchmark_device,
    connect_device,
    disconnect_device,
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
    clear_state,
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
    upsert_ssh_config,
    verify_effective_ssh_config,
)
from termux_cf_adb.tunnel import (
    DEFAULT_BIND_ADDRESS,
    TunnelStopResult,
    build_forward_spec,
    build_ssh_tunnel_command,
    command_binds_localhost_only,
    command_signature,
    ensure_tunnel_started,
    local_port_is_open,
    pid_is_running,
    read_process_start_time,
    recorded_tunnel_target,
    start_tunnel,
    state_int,
    stop_owned_process,
    stop_tunnel,
    tunnel_targets_match,
    verify_recorded_tunnel_process,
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
    init_cmd.add_argument(
        "--device-ip",
        default=DEFAULT_DEVICE_IP,
        help=(
            "ADB address as seen from Termux (default: 127.0.0.1). "
            "Copy the exact IP from the phone's Developer options → "
            "Wireless debugging screen; some devices do not listen on loopback "
            "(for example 192.168.1.100)."
        ),
    )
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

    port_cmd = sub.add_parser("set-port", help="Save an explicitly supplied wireless debugging port")
    port_cmd.add_argument("device_port", type=int, help="Current wireless debugging connect port")
    port_cmd.add_argument("--device-ip", help="Current wireless debugging IP if it changed")

    pair_cmd = sub.add_parser(
        "pair", help="Pair wireless debugging through a temporary localhost tunnel"
    )
    pair_cmd.add_argument(
        "--pairing-port",
        type=int,
        required=True,
        help="Wireless debugging pairing port shown on the device",
    )
    pair_cmd.add_argument(
        "--code",
        help=(
            "6-digit wireless debugging pairing code. Prefer omitting this flag "
            "and typing the code at the interactive prompt so it is not stored "
            "in shell history."
        ),
    )
    pair_cmd.add_argument(
        "--local-pair-port",
        type=int,
        help="Localhost port used for the temporary pairing forward",
    )

    connect_cmd = sub.add_parser(
        "connect", help="Start the localhost SSH tunnel and connect adb"
    )
    connect_cmd.add_argument("--local-port", type=int)
    connect_cmd.add_argument(
        "--device-ip",
        help=(
            "Override device_ip for this connection. Use the IP shown on the "
            "phone's Wireless debugging screen."
        ),
    )
    connect_cmd.add_argument("--device-port", type=int)

    sub.add_parser("status", help="Show tunnel and adb connection status")
    sub.add_parser(
        "disconnect",
        aliases=["stop"],
        help="Disconnect adb and stop the background SSH tunnel",
        description=(
            "Disconnect ADB from the local endpoint, verify the recorded PID is "
            "still the expected ssh tunnel, then stop that process and clear "
            "state.json. Alias: stop."
        ),
    )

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
        return getpass.getpass("Pairing code: ").strip()
    raise AdbError(
        "pairing code is required; omit --code to be prompted interactively, "
        "or pass --code when stdin is not a TTY"
    )


def _requested_tunnel_target(config: AppConfig, ssh_path: Path) -> dict[str, object]:
    bind = DEFAULT_BIND_ADDRESS
    spec = build_forward_spec(
        local_port=config.local_port,
        device_ip=config.device_ip,
        device_port=config.device_port,
        bind_address=bind,
    )
    return {
        "ssh_host": config.host_alias,
        "hostname": config.hostname,
        "ssh_user": config.ssh_user,
        "identity_file": config.identity_file,
        "ssh_config": str(ssh_path.expanduser().resolve()),
        "local_bind": bind,
        "local_port": config.local_port,
        "device_ip": config.device_ip,
        "device_port": config.device_port,
        "forward_spec": spec,
    }


def _tunnel_state_payload(
    *,
    pid: int,
    config: AppConfig,
    command: Sequence[str],
    ssh_path: Path,
) -> dict[str, object]:
    target = _requested_tunnel_target(config, ssh_path)
    start_time = read_process_start_time(pid)
    payload: dict[str, object] = {
        "pid": pid,
        "ssh_host": target["ssh_host"],
        "hostname": target["hostname"],
        "ssh_user": target["ssh_user"],
        "identity_file": target["identity_file"],
        "ssh_config": target["ssh_config"],
        "host_alias": config.host_alias,
        "local_bind": target["local_bind"],
        "local_port": target["local_port"],
        "device_ip": target["device_ip"],
        "device_port": target["device_port"],
        "forward_spec": target["forward_spec"],
        "command": list(command),
        "command_signature": command_signature(command),
    }
    if start_time:
        payload["start_time"] = start_time
    return payload


def _adb_disconnect_endpoint(local_port: int, local_bind: str) -> None:
    adb_bin = find_adb()
    if not adb_bin:
        _print("ADB: not found on PATH; skipped adb disconnect")
        return
    try:
        output = disconnect_device(
            adb_bin, local_port=local_port, bind_address=local_bind
        )
        _print(output)
    except (AdbError, TunnelError) as exc:
        _warn(f"adb disconnect failed: {exc}")


def _stop_recorded_tunnel(state: dict[str, object]) -> TunnelStopResult:
    target = recorded_tunnel_target(state)
    pid = state_int(target.get("pid"))
    command = target.get("command")
    command_list = command if isinstance(command, list) else None
    return stop_tunnel(
        pid,
        expected_command=command_list,
        expected_forward_spec=str(target.get("forward_spec") or "") or None,
        expected_ssh_host=str(target.get("ssh_host") or "") or None,
        expected_start_time=str(target["start_time"]) if target.get("start_time") else None,
    )


def _describe_stop_result(result: TunnelStopResult) -> None:
    if result.status == "stopped":
        _print(f"Tunnel stopped (pid {result.pid}).")
    elif result.status == "already_dead":
        _print(f"Tunnel already dead (pid {result.pid}).")
    elif result.status == "skipped_unverified":
        _warn(result.detail)
        _print(
            f"Tunnel pid {result.pid} was not terminated because it could not be "
            "verified as the recorded ssh tunnel."
        )
    else:
        _print(result.detail)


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
    _print(
        "device_ip is "
        f"{config.device_ip}. Confirm this matches the IP:port on the phone's "
        "Developer options → Wireless debugging screen. The default 127.0.0.1 "
        "works only when wireless debugging listens on loopback; some devices "
        "bind solely to the LAN address shown on that screen "
        "(for example 192.168.1.100)."
    )
    _print("SSH config block:")
    _print(block.rstrip())
    if args.write_ssh:
        ssh_path = upsert_ssh_config(_ssh_config_path(args), block)
        _print(f"Updated SSH config at {ssh_path}")
    else:
        _print("Re-run with --write-ssh to install this block into your SSH config.")
    return 0


def cmd_set_port(args: argparse.Namespace) -> int:
    path = _config_path(args)
    config = load_config(path)
    config.device_port = args.device_port
    if args.device_ip is not None:
        config.device_ip = args.device_ip
    save_config(config, path)
    _print("Updated wireless debugging target. Run connect to use the new target.")
    return 0


def cmd_pair(args: argparse.Namespace) -> int:
    config_path = _config_path(args)
    config = load_config(config_path)
    local_pair_port = args.local_pair_port if args.local_pair_port is not None else config.local_pair_port
    recorded = recorded_tunnel_target(load_state(config_path))
    if local_pair_port in (config.local_port, recorded.get("local_port")):
        raise TunnelError("pairing local port must differ from the connection local port")
    ssh_path = _ssh_config_path(args)
    verify_effective_ssh_config(ssh_path, config)
    command = build_ssh_tunnel_command(
        host_alias=config.host_alias,
        local_port=local_pair_port,
        device_ip=config.device_ip,
        device_port=args.pairing_port,
        ssh_config=ssh_path,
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
        stop_owned_process(process)
    return 0


def cmd_connect(args: argparse.Namespace) -> int:
    config_path = _config_path(args)
    config = load_config(config_path)
    if args.local_port is not None:
        config.local_port = args.local_port
    if args.device_ip is not None:
        config.device_ip = args.device_ip
    if args.device_port is not None:
        config.device_port = args.device_port
    config = validate_config(config)

    ssh_path = _ssh_config_path(args)
    verify_effective_ssh_config(ssh_path, config)

    command = build_ssh_tunnel_command(
        host_alias=config.host_alias,
        local_port=config.local_port,
        device_ip=config.device_ip,
        device_port=config.device_port,
        ssh_config=ssh_path,
    )
    adb_bin = _require_adb()
    requested = _requested_tunnel_target(config, ssh_path)
    state = load_state(config_path)
    recorded = recorded_tunnel_target(state) if state else {}
    pid = state_int(recorded.get("pid")) if recorded else 0
    reused = False
    if pid and pid_is_running(pid):
        identity_ok, identity_reason = verify_recorded_tunnel_process(state)
        recorded_bind = str(recorded.get("local_bind") or DEFAULT_BIND_ADDRESS)
        recorded_port = state_int(recorded.get("local_port"))
        port_open = False
        if recorded_port:
            try:
                port_open = local_port_is_open(recorded_port, host=recorded_bind)
            except TunnelError:
                port_open = False
        target_ok = tunnel_targets_match(recorded, requested)
        if identity_ok and target_ok and port_open:
            reused = True
            _print(f"Reusing existing SSH tunnel pid {pid}")
        else:
            if not identity_ok:
                _warn(
                    f"existing tunnel pid {pid} was not reused: {identity_reason}"
                )
            elif not target_ok:
                _print(
                    "Existing tunnel target does not match the requested "
                    "SSH identity or forwarding endpoint; "
                    "restarting the tunnel."
                )
            if recorded_port and identity_ok:
                _adb_disconnect_endpoint(recorded_port, recorded_bind)
            stop_result = _stop_recorded_tunnel(state)
            _describe_stop_result(stop_result)
            if stop_result.skipped_unverified:
                _warn(
                    "stale tunnel state was cleared without signalling the unverified pid"
                )
            clear_state(config_path)
    elif pid:
        _print(f"Recorded tunnel pid {pid} is already dead; starting a new tunnel.")
        clear_state(config_path)

    if not reused:
        process = start_tunnel(command)
        try:
            ensure_tunnel_started(process, local_port=config.local_port)
            pid = process.pid
            output = connect_device(adb_bin, local_port=config.local_port)
            save_state(_tunnel_state_payload(
                pid=pid, config=config, command=command, ssh_path=ssh_path
            ), config_path)
        except BaseException:
            stop_owned_process(process)
            raise
        _print(f"Started SSH tunnel pid {pid}")
    else:
        try:
            output = connect_device(adb_bin, local_port=config.local_port)
        except (AdbError, KeyboardInterrupt):
            _warn("Existing tunnel was left running; use disconnect to stop it.")
            raise
    serial = localhost_serial(config.local_port)
    _print(output)
    _print(f"ADB serial: {serial}")
    if reused:
        _print("Tunnel was already running; left it in place.")
    return 0


def cmd_disconnect(args: argparse.Namespace) -> int:
    config_path = _config_path(args)
    state = load_state(config_path)
    if not state:
        _print("No recorded SSH tunnel to disconnect.")
        return 0

    recorded = recorded_tunnel_target(state)
    pid = state_int(recorded.get("pid"))
    local_port = state_int(recorded.get("local_port"))
    local_bind = str(recorded.get("local_bind") or DEFAULT_BIND_ADDRESS)

    if not pid:
        clear_state(config_path)
        _print("Cleared tunnel state; no pid was recorded.")
        return 0

    result = _stop_recorded_tunnel(state)
    _describe_stop_result(result)
    if result.status == "stopped" and local_port:
        _adb_disconnect_endpoint(local_port, local_bind)
    clear_state(config_path)
    _print("Cleared tunnel state.")
    if result.skipped_unverified:
        return 1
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

    state = load_state(config_path)
    recorded = recorded_tunnel_target(state) if state else {}
    pid = state_int(recorded.get("pid")) if recorded else 0
    tunnel_ok = False
    if pid and pid_is_running(pid):
        identity_ok, identity_reason = verify_recorded_tunnel_process(state)
        if identity_ok:
            tunnel_ok = True
            _print(f"Tunnel: running (pid {pid})")
        else:
            _print(f"Tunnel: pid {pid} is running but identity check failed")
            _warn(identity_reason)
        if recorded.get("device_ip") and recorded.get("device_port"):
            _print(
                "Recorded tunnel target: "
                f"{recorded.get('ssh_host')} "
                f"{recorded.get('local_bind')}:{recorded.get('local_port')} -> "
                f"{recorded.get('device_ip')}:{recorded.get('device_port')}"
            )
    elif pid:
        _print(f"Tunnel: stale pid {pid}")
    else:
        _print("Tunnel: not running")

    local_bind = str(recorded.get("local_bind") or DEFAULT_BIND_ADDRESS)
    local_port = state_int(recorded.get("local_port")) or (config.local_port if config else 0)
    port_open = False
    if local_port:
        serial = localhost_serial(local_port, bind_address=local_bind)
        _print(f"Active ADB endpoint: {serial}")
        port_open = local_port_is_open(local_port, host=local_bind)
        _print(f"Local port {local_port}: {'open' if port_open else 'closed'} on {local_bind}")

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
    return 0 if tunnel_ok and port_open and any(d.serial == serial and d.state == "device" for d in devices) else 1


def cmd_benchmark(args: argparse.Namespace) -> int:
    config_path = _config_path(args)
    config = load_config(config_path)
    state = load_state(config_path)
    recorded = recorded_tunnel_target(state)
    if not state or not verify_recorded_tunnel_process(state)[0]:
        raise TunnelError("no verified running tunnel; run connect first")
    adb_bin = _require_adb()
    serial = localhost_serial(
        state_int(recorded.get("local_port")) or config.local_port,
        bind_address=str(recorded.get("local_bind") or DEFAULT_BIND_ADDRESS),
    )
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
    else:
        try:
            verify_effective_ssh_config(ssh_path, config)
            report(True, "ssh-config", f"managed Host {config.host_alias} in {ssh_path}")
        except SshConfigError as exc:
            report(False, "ssh-config", str(exc))

    if config is not None and (
        config.hostname == DEFAULT_HOSTNAME or config.ssh_user == DEFAULT_SSH_USER
    ):
        report(True, "placeholders", "replace example hostname and username with your own values", warning=True)

    if config is not None:
        wireless_hint = (
            "confirm this IP:port matches Developer options → Wireless debugging; "
            "some devices do not listen on 127.0.0.1 and only bind the LAN "
            "address shown on that screen (for example 192.168.1.100)"
        )
        if config.device_ip in {"127.0.0.1", "::1"}:
            report(
                True,
                "device-ip",
                f"{config.device_ip}:{config.device_port} — {wireless_hint}",
                warning=True,
            )
        else:
            report(
                True,
                "device-ip",
                f"{config.device_ip}:{config.device_port} — {wireless_hint}",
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
        "set-port": cmd_set_port,
        "connect": cmd_connect,
        "disconnect": cmd_disconnect,
        "stop": cmd_disconnect,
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
