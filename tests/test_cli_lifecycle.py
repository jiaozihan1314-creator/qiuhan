"""CLI tests for disconnect, tunnel reuse, pairing prompt, and doctor guidance."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from termux_cf_adb.cli import main
from termux_cf_adb.config import save_state
from termux_cf_adb.tunnel import TunnelStopResult, build_ssh_tunnel_command

PLATFORM_TOOLS_35 = """Android Debug Bridge version 1.0.41
Version 35.0.2-12147458
Installed as /opt/platform-tools/adb
"""


class FakeCompleted:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class FakeProcess:
    def __init__(self, pid: int = 4242) -> None:
        self.pid = pid
        self.stderr = None
        self.returncode = None

    def poll(self) -> int | None:
        return None

    def terminate(self) -> None:
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        self.returncode = 0


def _state_path() -> Path:
    import os

    return Path(os.environ["TERMUX_CF_ADB_HOME"]) / "state.json"


def _recorded_state(**overrides: Any) -> dict[str, Any]:
    command = build_ssh_tunnel_command(
        host_alias="termux-phone",
        local_port=5555,
        device_ip="127.0.0.1",
        device_port=37000,
    )
    state = {
        "pid": 4242,
        "ssh_host": "termux-phone",
        "hostname": "ssh.example.com",
        "ssh_user": "u0_a123",
        "identity_file": "",
        "ssh_config": str((Path.home() / ".ssh" / "config").resolve()),
        "host_alias": "termux-phone",
        "local_bind": "127.0.0.1",
        "local_port": 5555,
        "device_ip": "127.0.0.1",
        "device_port": 37000,
        "forward_spec": "127.0.0.1:5555:127.0.0.1:37000",
        "command": command,
    }
    state.update(overrides)
    return state


def _patch_adb(monkeypatch: pytest.MonkeyPatch, extra: Any | None = None) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        calls.append(list(args))
        if extra is not None:
            handled = extra(args)
            if handled is not None:
                return handled
        if args[1] == "version":
            return FakeCompleted(stdout=PLATFORM_TOOLS_35)
        if args[1] == "connect":
            return FakeCompleted(stdout=f"connected to {args[2]}\n")
        if args[1] == "disconnect":
            return FakeCompleted(stdout=f"disconnected {args[2]}\n")
        if args[1] == "pair":
            return FakeCompleted(stdout=f"Successfully paired to {args[2]}\n")
        if args[1] == "devices":
            return FakeCompleted(stdout="List of devices attached\n\n")
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)
    return calls


def test_pair_help_recommends_interactive_code(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["pair", "--help"])
    captured = capsys.readouterr()
    assert exc.value.code == 0
    help_text = " ".join(captured.out.split())
    assert "shell history" in help_text
    assert "interactive" in help_text.lower() or "omitting" in help_text.lower()


def test_pair_prompts_with_getpass_when_code_omitted(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started: dict[str, Any] = {}
    prompted: list[str] = []

    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        started["command"] = list(command)
        return FakeProcess(pid=77)

    def fake_getpass(prompt: str) -> str:
        prompted.append(prompt)
        return "123456"

    _patch_adb(monkeypatch)
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr("termux_cf_adb.cli.stop_owned_process", lambda process: None)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("termux_cf_adb.cli.getpass.getpass", fake_getpass)

    code = main(["pair", "--pairing-port", "37001"])
    captured = capsys.readouterr()
    assert code == 0
    assert prompted == ["Pairing code: "]
    assert "Successfully paired" in captured.out


def test_pair_requires_code_when_stdin_is_not_a_tty(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_adb(monkeypatch)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    code = main(["pair", "--pairing-port", "37001"])
    captured = capsys.readouterr()
    assert code == 1
    assert "pairing code is required" in captured.err


def test_init_config_help_and_output_explain_device_ip(
    isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["init-config", "--help"])
    help_text = capsys.readouterr().out
    assert exc.value.code == 0
    assert "Wireless debugging" in help_text
    assert "192.168.1.100" in help_text

    assert main(["init-config"]) == 0
    output = capsys.readouterr().out
    assert "Wireless debugging" in output
    assert "127.0.0.1" in output
    assert "192.168.1.100" in output


def test_doctor_explains_loopback_device_ip_caveat(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_which(name: str) -> str | None:
        return {
            "ssh": "/usr/bin/ssh",
            "cloudflared": "/usr/bin/cloudflared",
            "adb": "/opt/platform-tools/adb",
        }.get(name)

    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        if args[1] == "version":
            return FakeCompleted(stdout=PLATFORM_TOOLS_35)
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.shutil.which", fake_which)
    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)

    code = main(["doctor"])
    captured = capsys.readouterr()
    assert code == 0
    assert "[warn] device-ip:" in captured.out
    assert "Wireless debugging" in captured.out
    assert "127.0.0.1" in captured.out


def test_connect_records_full_tunnel_target(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        return FakeProcess()

    _patch_adb(monkeypatch)
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr("termux_cf_adb.cli.pid_is_running", lambda pid: False)
    monkeypatch.setattr("termux_cf_adb.cli.local_port_is_open", lambda port, host="127.0.0.1": False)
    monkeypatch.setattr("termux_cf_adb.cli.read_process_start_time", lambda pid: "1000")

    assert main(["connect"]) == 0
    state = json.loads(_state_path().read_text(encoding="utf-8"))
    assert state["pid"] == 4242
    assert state["ssh_host"] == "termux-phone"
    assert state["local_bind"] == "127.0.0.1"
    assert state["local_port"] == 5555
    assert state["device_ip"] == "127.0.0.1"
    assert state["device_port"] == 37000
    assert state["forward_spec"] == "127.0.0.1:5555:127.0.0.1:37000"
    assert state["command_signature"]
    assert state["start_time"] == "1000"


def test_connect_reuses_tunnel_only_when_target_and_process_match(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state(_recorded_state())
    started = {"count": 0}

    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        started["count"] += 1
        return FakeProcess(pid=5252)

    _patch_adb(monkeypatch)
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.pid_is_running", lambda pid: True)
    monkeypatch.setattr(
        "termux_cf_adb.cli.verify_recorded_tunnel_process",
        lambda state: (True, "match"),
    )
    monkeypatch.setattr(
        "termux_cf_adb.cli.local_port_is_open", lambda port, host="127.0.0.1": True
    )

    code = main(["connect"])
    captured = capsys.readouterr()
    assert code == 0
    assert started["count"] == 0
    assert "Reusing existing SSH tunnel pid 4242" in captured.out


def test_connect_restarts_when_device_port_changed(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state(_recorded_state())
    stopped: list[int] = []
    started: dict[str, Any] = {}

    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        started["command"] = list(command)
        return FakeProcess(pid=5252)

    def fake_stop(pid: int, **kwargs: Any) -> TunnelStopResult:
        stopped.append(pid)
        return TunnelStopResult(status="stopped", pid=pid, detail="stopped")

    calls = _patch_adb(monkeypatch)
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr("termux_cf_adb.cli.pid_is_running", lambda pid: True)
    monkeypatch.setattr(
        "termux_cf_adb.cli.verify_recorded_tunnel_process",
        lambda state: (True, "match"),
    )
    monkeypatch.setattr(
        "termux_cf_adb.cli.local_port_is_open", lambda port, host="127.0.0.1": True
    )
    monkeypatch.setattr("termux_cf_adb.cli.stop_tunnel", fake_stop)
    monkeypatch.setattr("termux_cf_adb.cli.read_process_start_time", lambda pid: None)

    code = main(["connect", "--device-port", "37002"])
    captured = capsys.readouterr()
    assert code == 0
    assert stopped == [4242]
    spec = started["command"][started["command"].index("-L") + 1]
    assert spec == "127.0.0.1:5555:127.0.0.1:37002"
    assert "does not match" in captured.out
    assert any(call[1] == "disconnect" for call in calls)
    state = json.loads(_state_path().read_text(encoding="utf-8"))
    assert state["pid"] == 5252
    assert state["device_port"] == 37002


@pytest.mark.parametrize(
    "flag,value,expected_field,expected_value",
    [
        ("--device-ip", "192.168.1.100", "device_ip", "192.168.1.100"),
        ("--local-port", "5566", "local_port", 5566),
    ],
)
def test_connect_restarts_when_other_target_fields_change(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
    value: str,
    expected_field: str,
    expected_value: object,
) -> None:
    save_state(_recorded_state())
    started: dict[str, Any] = {}

    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        started["command"] = list(command)
        return FakeProcess(pid=6000)

    _patch_adb(monkeypatch)
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr("termux_cf_adb.cli.pid_is_running", lambda pid: True)
    monkeypatch.setattr(
        "termux_cf_adb.cli.verify_recorded_tunnel_process",
        lambda state: (True, "match"),
    )
    monkeypatch.setattr(
        "termux_cf_adb.cli.local_port_is_open", lambda port, host="127.0.0.1": True
    )
    monkeypatch.setattr(
        "termux_cf_adb.cli.stop_tunnel",
        lambda pid, **kwargs: TunnelStopResult(status="stopped", pid=pid, detail="stopped"),
    )
    monkeypatch.setattr("termux_cf_adb.cli.read_process_start_time", lambda pid: None)

    assert main(["connect", flag, value]) == 0
    state = json.loads(_state_path().read_text(encoding="utf-8"))
    assert state[expected_field] == expected_value
    assert "command" in started


def test_connect_does_not_reuse_when_process_identity_fails(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state(_recorded_state())
    killed = {"called": False}

    def fake_stop(pid: int, **kwargs: Any) -> TunnelStopResult:
        killed["called"] = True
        return TunnelStopResult(
            status="skipped_unverified",
            pid=pid,
            detail=f"refusing to signal pid {pid}: not an ssh process",
        )

    _patch_adb(monkeypatch)
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", lambda command, **k: FakeProcess(pid=7000))
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr("termux_cf_adb.cli.pid_is_running", lambda pid: True)
    monkeypatch.setattr(
        "termux_cf_adb.cli.verify_recorded_tunnel_process",
        lambda state: (False, "pid 4242 is not an ssh process"),
    )
    monkeypatch.setattr("termux_cf_adb.cli.stop_tunnel", fake_stop)
    monkeypatch.setattr("termux_cf_adb.cli.read_process_start_time", lambda pid: None)

    code = main(["connect"])
    captured = capsys.readouterr()
    assert code == 0
    assert killed["called"] is True
    assert "not an ssh process" in captured.err
    assert "was not terminated" in captured.out
    state = json.loads(_state_path().read_text(encoding="utf-8"))
    assert state["pid"] == 7000


def test_disconnect_stops_verified_tunnel_and_clears_state(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state(_recorded_state())
    calls = _patch_adb(monkeypatch)
    monkeypatch.setattr(
        "termux_cf_adb.cli.stop_tunnel",
        lambda pid, **kwargs: TunnelStopResult(
            status="stopped", pid=pid, detail=f"stopped ssh tunnel pid {pid}"
        ),
    )

    code = main(["disconnect"])
    captured = capsys.readouterr()
    assert code == 0
    assert any(call[1:] == ["disconnect", "127.0.0.1:5555"] for call in calls)
    assert "Tunnel stopped (pid 4242)." in captured.out
    assert "Cleared tunnel state." in captured.out
    assert not _state_path().exists()


def test_stop_alias_disconnects(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state(_recorded_state())
    _patch_adb(monkeypatch)
    monkeypatch.setattr(
        "termux_cf_adb.cli.stop_tunnel",
        lambda pid, **kwargs: TunnelStopResult(
            status="already_dead", pid=pid, detail=f"pid {pid} is not running"
        ),
    )
    code = main(["stop"])
    captured = capsys.readouterr()
    assert code == 0
    assert "already dead" in captured.out
    assert not _state_path().exists()


def test_disconnect_skips_kill_when_pid_verification_fails(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state(_recorded_state())
    _patch_adb(monkeypatch)
    monkeypatch.setattr(
        "termux_cf_adb.cli.stop_tunnel",
        lambda pid, **kwargs: TunnelStopResult(
            status="skipped_unverified",
            pid=pid,
            detail=f"refusing to signal pid {pid}: pid {pid} is not an ssh process",
        ),
    )
    code = main(["disconnect"])
    captured = capsys.readouterr()
    assert code == 1
    assert "refusing to signal pid 4242" in captured.err
    assert "was not terminated" in captured.out
    assert not _state_path().exists()


def test_disconnect_with_no_state_is_noop(
    isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["disconnect"])
    captured = capsys.readouterr()
    assert code == 0
    assert "No recorded SSH tunnel" in captured.out


def test_disconnect_help_mentions_stop_alias(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    captured = capsys.readouterr()
    assert exc.value.code == 0
    assert "disconnect" in captured.out
