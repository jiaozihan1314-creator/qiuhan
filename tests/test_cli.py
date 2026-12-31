"""CLI tests for termux-cf-adb subcommands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from termux_cf_adb.cli import main
from termux_cf_adb.config import load_config, save_state
from termux_cf_adb.ssh_config import ssh_config_has_alias

PLATFORM_TOOLS_35 = """Android Debug Bridge version 1.0.41
Version 35.0.2-12147458
Installed as /opt/platform-tools/adb
"""

DEBIAN_OLD = """Android Debug Bridge version 1.0.41
Version 28.0.2-debian
Installed as /usr/bin/adb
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


def test_init_config_writes_json_and_prints_ssh_block(
    isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        [
            "init-config",
            "--hostname",
            "ssh.example.com",
            "--user",
            "u0_a123",
            "--device-ip",
            "192.168.1.100",
            "--device-port",
            "37000",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0
    config = load_config()
    assert config.hostname == "ssh.example.com"
    assert config.ssh_user == "u0_a123"
    assert config.device_ip == "192.168.1.100"
    assert config.device_port == 37000
    assert "ProxyCommand cloudflared access ssh --hostname %h" in captured.out
    assert "--write-ssh" in captured.out


def test_init_config_write_ssh_installs_managed_block(isolated_home: Path) -> None:
    assert main(["init-config", "--write-ssh"]) == 0
    ssh_path = Path.home() / ".ssh" / "config"
    assert ssh_config_has_alias(ssh_path, "termux-phone")
    text = ssh_path.read_text(encoding="utf-8")
    assert "HostName ssh.example.com" in text
    assert "User u0_a123" in text


def test_init_config_refuses_overwrite_without_force(isolated_home: Path) -> None:
    assert main(["init-config"]) == 0
    assert main(["init-config"]) == 1
    assert main(["init-config", "--force", "--local-port", "5566"]) == 0
    assert load_config().local_port == 5566


def test_init_config_rejects_public_device_ip(
    isolated_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["init-config", "--device-ip", "8.8.8.8"])
    captured = capsys.readouterr()
    assert code == 1
    assert "public" in captured.err


def test_connect_requires_config(isolated_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["connect"])
    captured = capsys.readouterr()
    assert code == 1
    assert "init-config" in captured.err


def test_pair_requires_pairing_port(isolated_home: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["pair"])
    assert exc.value.code == 2


def test_connect_starts_localhost_tunnel_and_adb(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started: dict[str, Any] = {}

    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        started["command"] = list(command)
        return FakeProcess()

    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        if args[1] == "version":
            return FakeCompleted(stdout=PLATFORM_TOOLS_35)
        if args[1] == "connect":
            assert args[2] == "127.0.0.1:5555"
            return FakeCompleted(stdout="connected to 127.0.0.1:5555\n")
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr("termux_cf_adb.adb.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr("termux_cf_adb.cli.pid_is_running", lambda pid: False)
    # The fake PID does not identify a real process on Linux or macOS.
    monkeypatch.setattr("termux_cf_adb.cli.read_process_start_time", lambda pid: "1000")
    monkeypatch.setattr(
        "termux_cf_adb.cli.local_port_is_open", lambda port, host="127.0.0.1": False
    )
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)

    code = main(["connect"])
    captured = capsys.readouterr()
    assert code == 0
    command = started["command"]
    assert command[command.index("-L") + 1] == "127.0.0.1:5555:127.0.0.1:37000"
    assert "0.0.0.0" not in " ".join(command)
    assert "connected to 127.0.0.1:5555" in captured.out
    state = json.loads((Path(isolated_state_path())).read_text(encoding="utf-8"))
    assert state["pid"] == 4242
    assert state["local_port"] == 5555


def isolated_state_path() -> str:
    import os

    return str(Path(os.environ["TERMUX_CF_ADB_HOME"]) / "state.json")


def test_pair_uses_temporary_localhost_tunnel(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    started: dict[str, Any] = {}
    stopped: list[int] = []

    def fake_start(command: list[str], **kwargs: Any) -> FakeProcess:
        started["command"] = list(command)
        return FakeProcess(pid=99)

    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        if args[1] == "version":
            return FakeCompleted(stdout=PLATFORM_TOOLS_35)
        if args[1] == "pair":
            assert args[2] == "127.0.0.1:5556"
            assert len(args) == 3
            assert kwargs["input"] == "123456\n"
            return FakeCompleted(stdout="Successfully paired to 127.0.0.1:5556\n")
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr("termux_cf_adb.cli.start_tunnel", fake_start)
    monkeypatch.setattr("termux_cf_adb.cli.ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr(
        "termux_cf_adb.cli.stop_owned_process",
        lambda process: stopped.append(process.pid),
    )
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)

    code = main(["pair", "--pairing-port", "37001", "--code", "123456"])
    captured = capsys.readouterr()
    assert code == 0
    spec = started["command"][started["command"].index("-L") + 1]
    assert spec == "127.0.0.1:5556:127.0.0.1:37001"
    assert stopped == [99]
    assert "Successfully paired" in captured.out


def test_status_reports_missing_tunnel_and_devices(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        if args[1] == "devices":
            return FakeCompleted(stdout="List of devices attached\n\n")
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr(
        "termux_cf_adb.cli.local_port_is_open", lambda port, host="127.0.0.1": False
    )
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)

    code = main(["status"])
    captured = capsys.readouterr()
    assert code == 1
    assert "Tunnel: not running" in captured.out
    assert "ADB devices: none" in captured.out
    assert "127.0.0.1:5555" in captured.out


def test_benchmark_prints_latency_stats(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_state({"pid": 4242, "local_port": 5555})
    monkeypatch.setattr("termux_cf_adb.cli.verify_recorded_tunnel_process", lambda _: (True, "match"))
    ticks = iter([1.0, 1.02, 1.02, 1.05])

    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        if args[1] == "version":
            return FakeCompleted(stdout=PLATFORM_TOOLS_35)
        if args[1] == "devices":
            return FakeCompleted(
                stdout="List of devices attached\n127.0.0.1:5555\tdevice\n"
            )
        if args[1] == "-s":
            return FakeCompleted(stdout="termux-cf-adb\n")
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/opt/platform-tools/adb")
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)
    monkeypatch.setattr("termux_cf_adb.adb.time.perf_counter", lambda: next(ticks))

    code = main(["benchmark", "--count", "2"])
    captured = capsys.readouterr()
    assert code == 0
    assert "ADB latency over 127.0.0.1:5555" in captured.out
    assert "min" in captured.out
    assert "avg" in captured.out


def test_doctor_warns_about_old_debian_adb(
    written_config: object,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_which(name: str) -> str | None:
        return {
            "ssh": "/usr/bin/ssh",
            "cloudflared": "/usr/bin/cloudflared",
            "adb": "/usr/bin/adb",
        }.get(name)

    def fake_run(args: list[str], **kwargs: Any) -> FakeCompleted:
        if args[1] == "version":
            return FakeCompleted(stdout=DEBIAN_OLD)
        raise AssertionError(args)

    monkeypatch.setattr("termux_cf_adb.cli.shutil.which", fake_which)
    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: "/usr/bin/adb")
    monkeypatch.setattr("termux_cf_adb.adb.subprocess.run", fake_run)

    code = main(["doctor"])
    captured = capsys.readouterr()
    assert code == 0
    assert "[ok] ssh:" in captured.out
    assert "[ok] cloudflared:" in captured.out
    assert "[warn] adb:" in captured.out
    assert "platform-tools 35" in captured.out
    assert "[ok] ssh-config:" in captured.out


def test_doctor_fails_when_cloudflared_missing(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fake_which(name: str) -> str | None:
        if name == "ssh":
            return "/usr/bin/ssh"
        return None

    monkeypatch.setattr("termux_cf_adb.cli.shutil.which", fake_which)
    monkeypatch.setattr("termux_cf_adb.cli.find_adb", lambda: None)

    code = main(["doctor"])
    captured = capsys.readouterr()
    assert code == 1
    assert "[fail] cloudflared:" in captured.out
    assert "[fail] adb:" in captured.out
    assert "[fail] config:" in captured.out


def test_help_lists_required_subcommands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    captured = capsys.readouterr()
    assert exc.value.code == 0
    for command in (
        "init-config",
        "pair",
        "connect",
        "disconnect",
        "status",
        "benchmark",
        "doctor",
    ):
        assert command in captured.out
    assert "stop" in captured.out
