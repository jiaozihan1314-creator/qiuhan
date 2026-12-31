"""Regression coverage for connection safety, lifecycle and state isolation."""
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from termux_cf_adb import adb, cli, config, ssh_config, tunnel
from termux_cf_adb.errors import AdbError, SshConfigError, TunnelError


def test_custom_ssh_config_is_passed_to_ssh(tmp_path):
    selected = tmp_path / "other ssh config"
    command = tunnel.build_ssh_tunnel_command(
        host_alias="phone", local_port=5555, device_ip="127.0.0.1",
        device_port=37000, ssh_config=selected,
    )
    assert command[command.index("-F") + 1] == str(selected)
    assert "BatchMode=yes" in command
    assert "StrictHostKeyChecking=yes" in command


def test_effective_ssh_config_mismatch_rejected(written_config, tmp_path):
    path = Path.home() / ".ssh" / "config"
    written_config.hostname = "other.example.com"
    with pytest.raises(SshConfigError, match="hostname"):
        ssh_config.verify_effective_ssh_config(path, written_config)


def test_ssh_wildcard_before_managed_block_rejected(written_config):
    path = Path.home() / ".ssh" / "config"
    path.write_text("Host *\n    User wrong\n" + path.read_text())
    with pytest.raises(SshConfigError, match="user"):
        ssh_config.verify_effective_ssh_config(path, written_config)


def test_ssh_upsert_preserves_parent_mode_and_resolves_wildcards(tmp_path, sample_config):
    parent = tmp_path / "existing"
    parent.mkdir(mode=0o755)
    path = parent / "ssh config"
    path.write_text("Host *\n    User wrong\nHost elsewhere\n    HostName elsewhere.example.com\n")
    sample_config.identity_file = str(parent / "key with space")
    block = ssh_config.render_ssh_block(ssh_config.build_ssh_host_config(
        host_alias=sample_config.host_alias, hostname=sample_config.hostname,
        user=sample_config.ssh_user, identity_file=sample_config.identity_file,
    ))
    ssh_config.upsert_ssh_config(path, block)
    ssh_config.upsert_ssh_config(path, block)
    assert parent.stat().st_mode & 0o777 == 0o755
    assert path.read_text().count(ssh_config.MARKER_BEGIN) == 1
    assert path.read_text().count("# termux-cf-adb: original defaults") == 1
    ssh_config.verify_effective_ssh_config(path, sample_config)


def test_ssh_rejects_extra_forwarding(written_config):
    path = Path.home() / ".ssh" / "config"
    path.write_text(path.read_text() + "Host *\n    LocalForward 127.0.0.1:5559 127.0.0.1:37001\n")
    with pytest.raises(SshConfigError, match="extra forwarding"):
        ssh_config.verify_effective_ssh_config(path, written_config)


def test_pair_uses_stdin_and_redacts_errors():
    def runner(args, **kwargs):
        assert len(args) == 3
        assert kwargs["input"] == "123456\n"
        return SimpleNamespace(stdout="bad code 123456", stderr="", returncode=1)

    with pytest.raises(AdbError) as error:
        adb.pair_device("adb", local_port=5556, code="123456", runner=runner)
    assert "123456" not in str(error.value)
    assert "[redacted]" in str(error.value)


def test_pair_timeout_does_not_echo_code():
    def runner(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 1)
    with pytest.raises(AdbError) as error:
        adb.pair_device("adb", local_port=5556, code="123456", runner=runner)
    assert "123456" not in str(error.value)


def test_pair_cannot_use_connection_port(written_config, capsys):
    assert cli.main(["pair", "--pairing-port", "37001", "--local-pair-port", "5555"]) == 1
    assert "must differ" in capsys.readouterr().err


def test_start_refuses_occupied_explicit_local_port(monkeypatch):
    monkeypatch.setattr(tunnel, "local_port_is_open", lambda *a, **k: True)
    command = tunnel.build_ssh_tunnel_command(
        host_alias="phone", local_port=5555, device_ip="127.0.0.1", device_port=37000)
    def never_launch(*args, **kwargs):
        pytest.fail("must not launch SSH when local port is occupied")
    with pytest.raises(TunnelError, match="already in use"):
        tunnel.start_tunnel(command, popen=never_launch)


def test_failed_new_connect_cleans_up(written_config, monkeypatch, capsys):
    stopped = []
    process = SimpleNamespace(pid=123)
    monkeypatch.setattr(cli, "_require_adb", lambda: "adb")
    monkeypatch.setattr(cli, "start_tunnel", lambda *a, **k: process)
    monkeypatch.setattr(cli, "ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr(cli, "stop_owned_process", stopped.append)
    def fail(*args, **kwargs):
        raise AdbError("could not connect")
    monkeypatch.setattr(cli, "connect_device", fail)
    assert cli.main(["connect"]) == 1
    assert stopped == [process]
    assert config.load_state() == {}
    assert "could not connect" in capsys.readouterr().err


def test_interrupted_start_cleans_up(written_config, monkeypatch):
    stopped = []
    process = SimpleNamespace(pid=123)
    monkeypatch.setattr(cli, "_require_adb", lambda: "adb")
    monkeypatch.setattr(cli, "start_tunnel", lambda *a, **k: process)
    monkeypatch.setattr(cli, "stop_owned_process", stopped.append)
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt
    monkeypatch.setattr(cli, "ensure_tunnel_started", interrupt)
    assert cli.main(["connect"]) == 130
    assert stopped == [process]
    assert config.load_state() == {}


def test_state_isolated_by_config_and_private(isolated_home):
    one, two = isolated_home / "one.json", isolated_home / "two.json"
    config.save_state({"pid": 123}, one)
    config.save_state({"pid": 456}, two)
    assert config.load_state(one) == {"pid": 123}
    assert config.load_state(two) == {"pid": 456}
    assert config.load_state() == {}
    assert config.state_path(one).stat().st_mode & 0o777 == 0o600
    config.clear_state(one)
    assert config.load_state(two) == {"pid": 456}


def test_set_port_updates_only_requested_fields(written_config):
    before = config.load_config().to_dict()
    assert cli.main(["set-port", "37002"]) == 0
    before["device_port"] = 37002
    assert config.load_config().to_dict() == before


def test_pid_alias_must_match_exactly():
    argv = ["ssh", "-N", "-L", "127.0.0.1:5555:127.0.0.1:37000", "phone-other"]
    identity = tunnel.ProcessIdentity(123, tuple(argv), " ".join(argv), "1")
    assert not tunnel.process_matches_ssh_tunnel(
        identity, expected_forward_spec=argv[3], expected_ssh_host="phone")[0]


def test_reuse_requires_same_hostname_and_identity():
    state = {"ssh_host": "phone", "hostname": "one.example.com", "ssh_user": "user",
             "identity_file": "key", "ssh_config": "config", "local_bind": "127.0.0.1",
             "local_port": 5555, "device_ip": "127.0.0.1", "device_port": 37000}
    assert tunnel.tunnel_targets_match(state, state.copy())
    assert not tunnel.tunnel_targets_match(state, dict(state, hostname="two.example.com"))


def test_status_and_benchmark_follow_active_local_port(written_config, monkeypatch, capsys):
    config.save_state({"pid": 123, "local_port": 15557, "local_bind": "127.0.0.1"})
    monkeypatch.setattr(cli, "pid_is_running", lambda pid: True)
    monkeypatch.setattr(cli, "verify_recorded_tunnel_process", lambda s: (True, "match"))
    monkeypatch.setattr(cli, "local_port_is_open", lambda port, **k: port == 15557)
    monkeypatch.setattr(cli, "find_adb", lambda: "adb")
    monkeypatch.setattr(cli, "_require_adb", lambda: "adb")
    monkeypatch.setattr(cli, "list_devices", lambda _: [adb.AdbDevice("127.0.0.1:15557", "device")])
    monkeypatch.setattr(cli, "benchmark_device", lambda _, serial, count: adb.summarize_latencies([1]))
    assert cli.main(["status"]) == 0
    assert "127.0.0.1:15557" in capsys.readouterr().out
    assert cli.main(["benchmark"]) == 0
    assert "127.0.0.1:15557" in capsys.readouterr().out


def test_pair_and_connect_use_selected_config(written_config, tmp_path, monkeypatch):
    selected = tmp_path / "selected config"
    selected.write_text((Path.home() / ".ssh" / "config").read_text())
    commands = []
    def start(command):
        commands.append(command)
        return SimpleNamespace(pid=456)
    monkeypatch.setattr(cli, "start_tunnel", start)
    monkeypatch.setattr(cli, "ensure_tunnel_started", lambda *a, **k: None)
    monkeypatch.setattr(cli, "stop_owned_process", lambda process: None)
    monkeypatch.setattr(cli, "_require_adb", lambda: "adb")
    monkeypatch.setattr(cli, "pair_device", lambda *a, **k: "paired")
    monkeypatch.setattr(cli, "connect_device", lambda *a, **k: "connected")
    monkeypatch.setattr(cli, "read_process_start_time", lambda pid: "1")
    assert cli.main(["--ssh-config", str(selected), "pair", "--pairing-port", "37001", "--code", "123456"]) == 0
    assert cli.main(["--ssh-config", str(selected), "connect"]) == 0
    for command in commands:
        assert command[command.index("-F") + 1] == str(selected)
    assert config.load_state()["ssh_config"] == str(selected)


def test_benchmark_rejects_unverified_tunnel(written_config, monkeypatch, capsys):
    config.save_state({"pid": 123, "local_port": 15557})
    monkeypatch.setattr(cli, "verify_recorded_tunnel_process", lambda state: (False, "mismatch"))
    assert cli.main(["benchmark"]) == 1
    assert "no verified running tunnel" in capsys.readouterr().err
