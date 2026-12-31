"""Tests for PID identity checks before signalling a tunnel process."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from termux_cf_adb.tunnel import (
    ProcessIdentity,
    command_signature,
    process_matches_ssh_tunnel,
    read_process_argv,
    read_process_identity,
    read_process_start_time,
    recorded_tunnel_target,
    stop_tunnel,
    tunnel_targets_match,
    verify_recorded_tunnel_process,
)

SSH_ARGV = [
    "ssh",
    "-N",
    "-o",
    "ExitOnForwardFailure=yes",
    "-o",
    "GatewayPorts=no",
    "-L",
    "127.0.0.1:5555:127.0.0.1:37000",
    "termux-phone",
]


def _write_proc(
    proc_root: Path,
    pid: int,
    argv: list[str],
    *,
    start_time: str = "12345",
) -> None:
    pid_dir = proc_root / str(pid)
    pid_dir.mkdir(parents=True)
    cmdline = b"\0".join(arg.encode("utf-8") for arg in argv) + b"\0"
    (pid_dir / "cmdline").write_bytes(cmdline)
    # Minimal /proc/<pid>/stat with starttime in field 22.
    stat = (
        f"{pid} (fake) S 1 {pid} {pid} 0 -1 0 0 0 0 0 0 0 0 0 0 0 1 0 {start_time} 0 0\n"
    )
    (pid_dir / "stat").write_text(stat, encoding="utf-8")


def test_read_process_argv_from_proc_cmdline(tmp_path: Path) -> None:
    proc_root = tmp_path / "proc"
    _write_proc(proc_root, 4242, SSH_ARGV)
    assert read_process_argv(4242, proc_root=proc_root) == SSH_ARGV
    identity = read_process_identity(4242, proc_root=proc_root)
    assert identity is not None
    assert identity.start_time == "12345"


def test_read_process_argv_falls_back_to_ps(tmp_path: Path) -> None:
    proc_root = tmp_path / "empty-proc"
    proc_root.mkdir()

    class Result:
        returncode = 0
        stdout = "ssh -N -L 127.0.0.1:5555:127.0.0.1:37000 termux-phone\n"

    def runner(args: list[str], **kwargs: object) -> Result:
        assert args[:3] == ["ps", "-p", "99"]
        return Result()

    argv = read_process_argv(99, proc_root=proc_root, runner=runner)
    assert argv is not None
    assert argv[0] == "ssh"
    assert "127.0.0.1:5555:127.0.0.1:37000" in argv


def test_process_matches_ssh_tunnel_accepts_recorded_forward() -> None:
    identity = ProcessIdentity(
        pid=7,
        argv=tuple(SSH_ARGV),
        cmdline=" ".join(SSH_ARGV),
        start_time="12345",
    )
    ok, reason = process_matches_ssh_tunnel(
        identity,
        expected_forward_spec="127.0.0.1:5555:127.0.0.1:37000",
        expected_ssh_host="termux-phone",
        expected_command=SSH_ARGV,
        expected_start_time="12345",
    )
    assert ok, reason


def test_process_matches_ssh_tunnel_rejects_unrelated_process() -> None:
    identity = ProcessIdentity(
        pid=7,
        argv=("python3", "-c", "import time; time.sleep(30)"),
        cmdline="python3 -c sleep",
        start_time="1",
    )
    ok, reason = process_matches_ssh_tunnel(
        identity,
        expected_forward_spec="127.0.0.1:5555:127.0.0.1:37000",
        expected_ssh_host="termux-phone",
    )
    assert not ok
    assert "not an ssh process" in reason


def test_tunnel_targets_match_detects_rotated_device_port() -> None:
    recorded = recorded_tunnel_target(
        {
            "pid": 11,
            "ssh_host": "termux-phone",
            "local_bind": "127.0.0.1",
            "local_port": 5555,
            "device_ip": "127.0.0.1",
            "device_port": 37000,
            "command": SSH_ARGV,
            "command_signature": command_signature(SSH_ARGV),
        }
    )
    requested = {
        "ssh_host": "termux-phone",
        "hostname": "",
        "ssh_user": "",
        "identity_file": "",
        "ssh_config": "",
        "local_bind": "127.0.0.1",
        "local_port": 5555,
        "device_ip": "127.0.0.1",
        "device_port": 37002,
    }
    assert not tunnel_targets_match(recorded, requested)
    requested["device_port"] = 37000
    assert tunnel_targets_match(recorded, requested)


def test_stop_tunnel_terminates_matching_ssh_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc_root = tmp_path / "proc"
    pid = 5151
    _write_proc(proc_root, pid, SSH_ARGV, start_time="999")
    signals: list[int] = []
    alive = {"value": True}

    monkeypatch.setattr(
        "termux_cf_adb.tunnel.pid_is_running", lambda check_pid: alive["value"] and check_pid == pid
    )

    def fake_kill(check_pid: int, sig: int) -> None:
        assert check_pid == pid
        signals.append(sig)
        if sig in {signal.SIGTERM, signal.SIGKILL}:
            alive["value"] = False

    monkeypatch.setattr("termux_cf_adb.tunnel.os.kill", fake_kill)
    result = stop_tunnel(
        pid,
        expected_command=SSH_ARGV,
        expected_forward_spec="127.0.0.1:5555:127.0.0.1:37000",
        expected_ssh_host="termux-phone",
        expected_start_time="999",
        proc_root=proc_root,
        timeout=0.2,
    )
    assert result.status == "stopped"
    assert signal.SIGTERM in signals


def test_stop_tunnel_does_not_kill_unrelated_reused_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc_root = tmp_path / "proc"
    pid = 6161
    _write_proc(proc_root, pid, ["python3", "unrelated.py"], start_time="42")
    signals: list[int] = []

    monkeypatch.setattr("termux_cf_adb.tunnel.pid_is_running", lambda check_pid: True)

    def fake_kill(check_pid: int, sig: int) -> None:
        signals.append(sig)

    monkeypatch.setattr("termux_cf_adb.tunnel.os.kill", fake_kill)
    result = stop_tunnel(
        pid,
        expected_command=SSH_ARGV,
        expected_forward_spec="127.0.0.1:5555:127.0.0.1:37000",
        expected_ssh_host="termux-phone",
        proc_root=proc_root,
    )
    assert result.status == "skipped_unverified"
    assert "not an ssh process" in result.detail
    assert signals == []


def test_stop_tunnel_handles_already_dead_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("termux_cf_adb.tunnel.pid_is_running", lambda pid: False)
    result = stop_tunnel(
        7171,
        expected_command=SSH_ARGV,
        expected_forward_spec="127.0.0.1:5555:127.0.0.1:37000",
        expected_ssh_host="termux-phone",
    )
    assert result.status == "already_dead"


def test_live_unrelated_process_is_not_killed_on_pid_reuse(tmp_path: Path) -> None:
    process = subprocess.Popen(["sleep", "30"])
    try:
        proc_root = tmp_path / "proc"
        argv = read_process_argv(process.pid) or ["sleep", "30"]
        _write_proc(proc_root, process.pid, argv)
        result = stop_tunnel(
            process.pid,
            expected_command=SSH_ARGV,
            expected_forward_spec="127.0.0.1:5555:127.0.0.1:37000",
            expected_ssh_host="termux-phone",
            proc_root=proc_root,
        )
        assert result.status == "skipped_unverified"
        time.sleep(0.1)
        assert process.poll() is None
        os.kill(process.pid, 0)
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_verify_recorded_tunnel_process_reads_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc_root = tmp_path / "proc"
    _write_proc(proc_root, 8181, SSH_ARGV, start_time="55")
    monkeypatch.setattr("termux_cf_adb.tunnel.pid_is_running", lambda pid: pid == 8181)
    state = {
        "pid": 8181,
        "ssh_host": "termux-phone",
        "local_bind": "127.0.0.1",
        "local_port": 5555,
        "device_ip": "127.0.0.1",
        "device_port": 37000,
        "forward_spec": "127.0.0.1:5555:127.0.0.1:37000",
        "command": SSH_ARGV,
        "start_time": "55",
    }
    ok, reason = verify_recorded_tunnel_process(state, proc_root=proc_root)
    assert ok, reason
    assert read_process_start_time(8181, proc_root=proc_root) == "55"
